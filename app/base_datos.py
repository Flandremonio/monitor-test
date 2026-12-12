"""
Base de datos local (SQLite) de la herramienta.

Principios (para que las estadísticas NUNCA se pierdan ni se pisen):
  1. Los datos viven en  datos/  , separados del código. Actualizar la herramienta
     no toca esa carpeta (y está fuera de git).
  2. Migraciones SOLO ADITIVAS: cada versión del esquema agrega tablas, columnas o
     índices; nunca borra ni modifica datos existentes.
  3. Respaldo automático antes de cada migración y, además, uno diario.
  4. Los eventos son INMUTABLES: triggers de SQLite impiden UPDATE y DELETE sobre
     la tabla `eventos`. Para marcar un evento como erróneo se agrega una fila en
     `correcciones`; el original queda intacto.

Modelo basado en eventos: cada cosa que pasa es una fila en `eventos` con un
`tipo` y un JSON de `datos`. Una mecánica nueva del juego = un tipo nuevo en
`tipos_evento`, sin cambiar el esquema.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime

from .config import BASE_DIR
from .version import __version__

log = logging.getLogger(__name__)

CARPETA_DATOS = os.path.join(BASE_DIR, "datos")
RUTA_BD = os.path.join(CARPETA_DATOS, "eterspire.db")
CARPETA_RESPALDOS = os.path.join(CARPETA_DATOS, "respaldos")
RESPALDOS_A_CONSERVAR = 15
HORAS_ENTRE_RESPALDOS_DIARIOS = 24

# ---------------------------------------------------------------------------
# Migraciones: lista ordenada. NUNCA editar ni borrar una migración publicada;
# siempre agregar una nueva al final. Solo se permiten operaciones aditivas.
# ---------------------------------------------------------------------------
MIGRACIONES: list[tuple[int, str, str]] = [
    (1, "Esquema inicial: sesiones, tipos de evento, eventos inmutables, correcciones", """
        CREATE TABLE IF NOT EXISTS sesiones (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            inicio          REAL NOT NULL,          -- timestamp unix (segundos)
            fin             REAL,                   -- NULL si quedó abierta (cierre inesperado)
            ultimo_latido   REAL,                   -- se actualiza cada ~30 s mientras corre
            version_app     TEXT,
            notas           TEXT
        );

        CREATE TABLE IF NOT EXISTS tipos_evento (
            tipo         TEXT PRIMARY KEY,
            categoria    TEXT NOT NULL,             -- pesca, sistema, inventario, ...
            descripcion  TEXT,
            creado       REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS eventos (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            ts          REAL NOT NULL,
            sesion_id   INTEGER REFERENCES sesiones(id),
            tipo        TEXT NOT NULL REFERENCES tipos_evento(tipo),
            datos       TEXT                        -- JSON con lo que corresponda al tipo
        );
        CREATE INDEX IF NOT EXISTS idx_eventos_ts   ON eventos(ts);
        CREATE INDEX IF NOT EXISTS idx_eventos_tipo ON eventos(tipo, ts);
        CREATE INDEX IF NOT EXISTS idx_eventos_ses  ON eventos(sesion_id);

        CREATE TRIGGER IF NOT EXISTS eventos_sin_update BEFORE UPDATE ON eventos
        BEGIN SELECT RAISE(ABORT, 'Los eventos son inmutables: usá la tabla correcciones'); END;
        CREATE TRIGGER IF NOT EXISTS eventos_sin_delete BEFORE DELETE ON eventos
        BEGIN SELECT RAISE(ABORT, 'Los eventos son inmutables: usá la tabla correcciones'); END;

        CREATE TABLE IF NOT EXISTS correcciones (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            evento_id   INTEGER NOT NULL REFERENCES eventos(id),
            ts          REAL NOT NULL,
            accion      TEXT NOT NULL,              -- 'invalidar' (falso positivo), ...
            motivo      TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_correcciones_ev ON correcciones(evento_id);
    """),
]
VERSION_ESQUEMA = MIGRACIONES[-1][0]

# Tipos de evento conocidos al día de hoy. Se registran solos al abrir la base.
# Agregar uno nuevo acá (o con registrar_tipo) no requiere migración.
TIPOS_BASE: dict[str, tuple[str, str]] = {
    "monitor_iniciado":       ("sistema", "Se inició el monitoreo"),
    "monitor_detenido":       ("sistema", "Se detuvo el monitoreo"),
    "ventana_encontrada":     ("sistema", "Se encontró la ventana del juego (datos: metodo, ancho, alto)"),
    "ventana_perdida":        ("sistema", "Se perdió la ventana del juego (minimizada o cerrada)"),
    "error_captura":          ("sistema", "Fallo al capturar la ventana (datos: mensaje)"),
    "spot_aparecio":          ("pesca", "Apareció al menos un spot en pantalla (datos: x, y relativos, score, cantidad)"),
    "spot_desaparecio":       ("pesca", "Ya no hay spots visibles"),
    "interaccion_aparecio":   ("pesca", "Apareció la tecla F junto a un spot (datos: score)"),
    "interaccion_desaparecio": ("pesca", "Desapareció la tecla F"),
    "spot_agotado":           ("pesca", "Apareció el cartel 'ran out of fish' (datos: score)"),
    "captura_guardada":       ("aprendizaje", "Se guardó una captura del juego para analizar (datos: archivo, kb)"),
}


def _ahora() -> float:
    return time.time()


class BaseDatos:
    """Acceso a la base. Una conexión por hilo (SQLite lo requiere); escrituras serializadas."""

    def __init__(self, ruta: str = RUTA_BD, respaldos: str | None = None):
        self.ruta = ruta
        self.carpeta_respaldos = respaldos or os.path.join(os.path.dirname(ruta), "respaldos")
        self._local = threading.local()
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        self._preparar()

    # ------------------------------------------------------------------ conexión
    def conexion(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.ruta, timeout=10)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("PRAGMA journal_mode = WAL")      # lectores no bloquean al escritor
            con.execute("PRAGMA synchronous = NORMAL")
            self._local.con = con
        return con

    def cerrar(self) -> None:
        con = getattr(self._local, "con", None)
        if con is not None:
            con.close()
            self._local.con = None

    # ------------------------------------------------------------------ esquema
    def version_actual(self) -> int:
        con = self.conexion()
        con.execute("CREATE TABLE IF NOT EXISTS version_esquema (version INTEGER PRIMARY KEY, "
                    "descripcion TEXT, aplicada REAL NOT NULL, version_app TEXT)")
        fila = con.execute("SELECT MAX(version) FROM version_esquema").fetchone()
        return int(fila[0] or 0)

    def _preparar(self) -> None:
        existia = os.path.exists(self.ruta) and os.path.getsize(self.ruta) > 0
        actual = self.version_actual()
        if actual > VERSION_ESQUEMA:
            raise RuntimeError(
                f"La base de datos es de una versión más nueva de la herramienta (esquema {actual} > "
                f"{VERSION_ESQUEMA}). Actualizá la herramienta; no se tocó nada.")
        pendientes = [m for m in MIGRACIONES if m[0] > actual]
        if pendientes and existia and actual > 0:
            self.respaldar(motivo=f"antes_de_migrar_v{actual}_a_v{VERSION_ESQUEMA}")
        con = self.conexion()
        for version, desc, sql in pendientes:
            with self._lock:
                try:
                    con.executescript("BEGIN;" + sql + ";COMMIT;")
                except sqlite3.Error:
                    con.rollback() if con.in_transaction else None
                    log.exception("Falló la migración %d; la base quedó como estaba", version)
                    raise
                con.execute("INSERT INTO version_esquema VALUES (?, ?, ?, ?)",
                            (version, desc, _ahora(), __version__))
                con.commit()
            log.info("Base de datos: aplicada migración %d (%s)", version, desc)

        for tipo, (cat, desc) in TIPOS_BASE.items():
            self.registrar_tipo(tipo, cat, desc)
        self._respaldo_diario_si_corresponde(existia)

    def registrar_tipo(self, tipo: str, categoria: str, descripcion: str = "") -> None:
        """Agrega un tipo de evento nuevo si no existe (no modifica los existentes)."""
        with self._lock:
            con = self.conexion()
            con.execute("INSERT OR IGNORE INTO tipos_evento (tipo, categoria, descripcion, creado) "
                        "VALUES (?, ?, ?, ?)", (tipo, categoria, descripcion, _ahora()))
            con.commit()

    # ------------------------------------------------------------------ respaldos
    def respaldar(self, motivo: str = "manual") -> str | None:
        """Copia consistente de la base (API de backup de SQLite) en datos/respaldos/."""
        try:
            os.makedirs(self.carpeta_respaldos, exist_ok=True)
            nombre = f"eterspire_{datetime.now():%Y%m%d_%H%M%S}_{motivo}.db"
            destino = os.path.join(self.carpeta_respaldos, nombre)
            with self._lock:
                dst = sqlite3.connect(destino)
                try:
                    self.conexion().backup(dst)
                finally:
                    dst.close()
            log.info("Respaldo de la base creado: %s", nombre)
            self._podar_respaldos()
            return destino
        except (sqlite3.Error, OSError):
            log.exception("No se pudo crear el respaldo de la base")
            return None

    def _podar_respaldos(self) -> None:
        """Conserva los últimos N respaldos diarios; los de migración se guardan siempre."""
        diarios = sorted(glob.glob(os.path.join(self.carpeta_respaldos, "eterspire_*_diario.db")))
        for viejo in diarios[:-RESPALDOS_A_CONSERVAR]:
            try:
                os.remove(viejo)
            except OSError:
                pass

    def _respaldo_diario_si_corresponde(self, existia: bool) -> None:
        if not existia:
            return
        diarios = sorted(glob.glob(os.path.join(self.carpeta_respaldos, "eterspire_*_diario.db")))
        ultimo = os.path.getmtime(diarios[-1]) if diarios else 0
        if _ahora() - ultimo > HORAS_ENTRE_RESPALDOS_DIARIOS * 3600:
            self.respaldar("diario")

    # ------------------------------------------------------------------ sesiones
    def abrir_sesion(self, notas: str = "") -> int:
        with self._lock:
            con = self.conexion()
            t = _ahora()
            cur = con.execute("INSERT INTO sesiones (inicio, ultimo_latido, version_app, notas) "
                              "VALUES (?, ?, ?, ?)", (t, t, __version__, notas))
            con.commit()
            return int(cur.lastrowid)

    def latido(self, sesion_id: int) -> None:
        with self._lock:
            con = self.conexion()
            con.execute("UPDATE sesiones SET ultimo_latido = ? WHERE id = ?", (_ahora(), sesion_id))
            con.commit()

    def cerrar_sesion(self, sesion_id: int) -> None:
        with self._lock:
            con = self.conexion()
            t = _ahora()
            con.execute("UPDATE sesiones SET fin = ?, ultimo_latido = ? WHERE id = ? AND fin IS NULL",
                        (t, t, sesion_id))
            con.commit()

    # ------------------------------------------------------------------ eventos
    def registrar_evento(self, tipo: str, datos: dict | None = None, sesion_id: int | None = None,
                         ts: float | None = None) -> int:
        if tipo not in TIPOS_BASE:
            # tipo nuevo: lo agrega al catálogo como "sin_categoria" para no perder el dato
            self.registrar_tipo(tipo, "sin_categoria", "Registrado automáticamente")
        with self._lock:
            con = self.conexion()
            cur = con.execute("INSERT INTO eventos (ts, sesion_id, tipo, datos) VALUES (?, ?, ?, ?)",
                              (ts if ts is not None else _ahora(), sesion_id, tipo,
                               json.dumps(datos, ensure_ascii=False) if datos else None))
            con.commit()
            return int(cur.lastrowid)

    def corregir_evento(self, evento_id: int, accion: str = "invalidar", motivo: str = "") -> None:
        """Marca un evento (ej. falso positivo) sin modificarlo."""
        with self._lock:
            con = self.conexion()
            con.execute("INSERT INTO correcciones (evento_id, ts, accion, motivo) VALUES (?, ?, ?, ?)",
                        (evento_id, _ahora(), accion, motivo))
            con.commit()

    def eventos(self, desde: float | None = None, hasta: float | None = None,
                tipos: list[str] | None = None, incluir_invalidados: bool = False) -> list[dict]:
        sql = ["SELECT e.id, e.ts, e.sesion_id, e.tipo, e.datos FROM eventos e WHERE 1=1"]
        args: list = []
        if desde is not None:
            sql.append("AND e.ts >= ?")
            args.append(desde)
        if hasta is not None:
            sql.append("AND e.ts <= ?")
            args.append(hasta)
        if tipos:
            sql.append(f"AND e.tipo IN ({','.join('?' * len(tipos))})")
            args += tipos
        if not incluir_invalidados:
            sql.append("AND NOT EXISTS (SELECT 1 FROM correcciones c WHERE c.evento_id = e.id "
                       "AND c.accion = 'invalidar')")
        sql.append("ORDER BY e.ts, e.id")
        filas = self.conexion().execute(" ".join(sql), args).fetchall()
        return [{"id": f["id"], "ts": f["ts"], "sesion_id": f["sesion_id"], "tipo": f["tipo"],
                 "datos": json.loads(f["datos"]) if f["datos"] else {}} for f in filas]

    def sesiones(self, desde: float | None = None) -> list[dict]:
        sql, args = "SELECT * FROM sesiones", []
        if desde is not None:
            sql += " WHERE COALESCE(fin, ultimo_latido, inicio) >= ?"
            args.append(desde)
        return [dict(f) for f in self.conexion().execute(sql + " ORDER BY inicio", args).fetchall()]
