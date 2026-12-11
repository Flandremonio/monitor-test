"""
Estadísticas calculadas a partir de los eventos crudos.

Nada de esto se guarda: se calcula cada vez. Así, si cambia la definición de una
actividad (definiciones/actividades.json), todo el historial se reinterpreta con
la regla nueva sin perder ni contaminar datos.

Regla de los PERÍODOS DE ACTIVIDAD:
  - Un período empieza con la primera señal de la actividad.
  - Se corta cuando pasan `corte_inactividad_s` (por defecto 120 s) sin señales.
  - Termina en la ÚLTIMA señal: la espera del corte no se suma.
  - Todo lo "por hora" se divide por el tiempo activo (suma de períodos), no por el tiempo total.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field

from .config import BASE_DIR

log = logging.getLogger(__name__)

RUTA_DEFINICIONES = os.path.join(BASE_DIR, "definiciones", "actividades.json")
MARGEN_CARGA_S = 6 * 3600   # al filtrar por fecha, cargar eventos algo anteriores para no cortar intervalos


@dataclass
class Periodo:
    actividad: str
    inicio: float
    fin: float

    @property
    def duracion(self) -> float:
        return max(0.0, self.fin - self.inicio)


@dataclass
class Resumen:
    actividad: str
    nombre: str
    estado: str                                   # "provisoria" | "estable"
    periodos: list[Periodo] = field(default_factory=list)
    tiempo_activo_s: float = 0.0
    contadores: dict = field(default_factory=dict)   # nombre -> {"cantidad", "por_hora"}
    duraciones: dict = field(default_factory=dict)   # nombre -> {"cantidad", "promedio_s", "min_s", "max_s"}
    en_curso: bool = False                        # hay un período abierto ahora

    def como_dict(self) -> dict:
        return {
            "actividad": self.actividad, "nombre": self.nombre, "estado": self.estado,
            "tiempo_activo_s": round(self.tiempo_activo_s, 1), "en_curso": self.en_curso,
            "periodos": [{"inicio": p.inicio, "fin": p.fin, "duracion_s": round(p.duracion, 1)}
                         for p in self.periodos],
            "contadores": self.contadores, "duraciones": self.duraciones,
        }


def cargar_definiciones(ruta: str = RUTA_DEFINICIONES) -> dict:
    try:
        with open(ruta, encoding="utf-8") as f:
            datos = json.load(f)
    except (OSError, json.JSONDecodeError):
        log.exception("No se pudo leer %s", ruta)
        return {}
    return {k: v for k, v in datos.items() if not k.startswith("_") and isinstance(v, dict)}


def _fin_de_sesion(sesion: dict | None, ultimo_evento_ts: float, ahora: float, sesion_activa: int | None) -> float:
    """Hasta cuándo se puede considerar abierta una señal de esa sesión."""
    if sesion is None:
        return ultimo_evento_ts
    if sesion.get("fin"):
        return float(sesion["fin"])
    if sesion_activa is not None and sesion.get("id") == sesion_activa:
        return ahora
    # sesión que quedó abierta (cierre inesperado): hasta el último latido o evento conocido
    return max(float(sesion.get("ultimo_latido") or 0), ultimo_evento_ts)


def intervalos_de_actividad(eventos: list[dict], definicion: dict, sesiones: dict[int, dict] | None = None,
                            ahora: float | None = None, sesion_activa: int | None = None) -> list[tuple[float, float]]:
    """Convierte eventos en intervalos [inicio, fin] durante los cuales la actividad ocurría."""
    ahora = ahora if ahora is not None else time.time()
    sesiones = sesiones or {}
    pares = [tuple(p) for p in definicion.get("intervalos", [])]
    abre = {a: (a, b) for a, b in pares}
    cierra = {b: (a, b) for a, b in pares}
    puntuales = set(definicion.get("puntuales", []))

    intervalos: list[tuple[float, float]] = []
    abiertos: dict[tuple[int | None, tuple], float] = {}   # (sesion, par) -> inicio
    ultimo_por_sesion: dict[int | None, float] = {}

    for ev in eventos:
        sid, tipo, ts = ev.get("sesion_id"), ev["tipo"], float(ev["ts"])
        ultimo_por_sesion[sid] = ts
        if tipo in puntuales:
            intervalos.append((ts, ts))
        if tipo in abre:
            abiertos.setdefault((sid, abre[tipo]), ts)
        elif tipo in cierra:
            ini = abiertos.pop((sid, cierra[tipo]), None)
            if ini is not None:
                intervalos.append((ini, ts))

    for (sid, _par), ini in abiertos.items():   # señales que siguen abiertas
        fin = _fin_de_sesion(sesiones.get(sid), ultimo_por_sesion.get(sid, ini), ahora, sesion_activa)
        intervalos.append((ini, max(ini, fin)))
    return sorted(intervalos)


def unir_en_periodos(intervalos: list[tuple[float, float]], corte_s: float, actividad: str = "") -> list[Periodo]:
    periodos: list[Periodo] = []
    for ini, fin in sorted(intervalos):
        if periodos and ini - periodos[-1].fin <= corte_s:
            periodos[-1].fin = max(periodos[-1].fin, fin)
        else:
            periodos.append(Periodo(actividad, ini, fin))
    return periodos


def _recortar(periodos: list[Periodo], desde: float | None, hasta: float | None) -> list[Periodo]:
    out = []
    for p in periodos:
        ini = max(p.inicio, desde) if desde is not None else p.inicio
        fin = min(p.fin, hasta) if hasta is not None else p.fin
        if fin > ini or (fin == ini and (desde is None or ini >= desde)):
            out.append(Periodo(p.actividad, ini, fin))
    return out


def _periodo_de(ts: float, periodos: list[Periodo], tolerancia: float = 1.0) -> int | None:
    for i, p in enumerate(periodos):
        if p.inicio - tolerancia <= ts <= p.fin + tolerancia:
            return i
    return None


def calcular(eventos: list[dict], actividad: str, definicion: dict, sesiones: dict[int, dict] | None = None,
             desde: float | None = None, hasta: float | None = None, ahora: float | None = None,
             sesion_activa: int | None = None) -> Resumen:
    ahora = ahora if ahora is not None else time.time()
    corte = float(definicion.get("corte_inactividad_s", 120))
    inter = intervalos_de_actividad(eventos, definicion, sesiones, ahora, sesion_activa)
    periodos = _recortar(unir_en_periodos(inter, corte, actividad), desde, hasta)

    r = Resumen(actividad, definicion.get("nombre", actividad), definicion.get("estado", "provisoria"), periodos)
    r.tiempo_activo_s = sum(p.duracion for p in periodos)
    horas = r.tiempo_activo_s / 3600
    r.en_curso = bool(periodos) and sesion_activa is not None and ahora - periodos[-1].fin <= corte

    en_rango = [e for e in eventos if (desde is None or e["ts"] >= desde) and (hasta is None or e["ts"] <= hasta)]

    for nombre, tipo in definicion.get("contadores", {}).items():
        n = sum(1 for e in en_rango if e["tipo"] == tipo and _periodo_de(e["ts"], periodos) is not None)
        r.contadores[nombre] = {"cantidad": n, "por_hora": round(n / horas, 2) if horas > 1 / 60 else None}

    for nombre, (tipo_a, tipo_b) in definicion.get("duraciones", {}).items():
        valores = []
        inicio_a, periodo_a = None, None
        for e in en_rango:
            p = _periodo_de(e["ts"], periodos)
            if p is None:
                continue
            if e["tipo"] == tipo_a and (inicio_a is None or periodo_a != p):
                inicio_a, periodo_a = e["ts"], p
            elif e["tipo"] == tipo_b and inicio_a is not None:
                if periodo_a == p:
                    valores.append(e["ts"] - inicio_a)
                inicio_a, periodo_a = None, None
        r.duraciones[nombre] = {
            "cantidad": len(valores),
            "promedio_s": round(sum(valores) / len(valores), 1) if valores else None,
            "min_s": round(min(valores), 1) if valores else None,
            "max_s": round(max(valores), 1) if valores else None,
        }
    return r


def resumen(bd, actividad: str, desde: float | None = None, hasta: float | None = None,
            ahora: float | None = None, sesion_activa: int | None = None,
            definiciones: dict | None = None) -> Resumen | None:
    """Resumen de una actividad leyendo de la base de datos."""
    defs = definiciones if definiciones is not None else cargar_definiciones()
    definicion = defs.get(actividad)
    if not definicion:
        return None
    carga_desde = desde - MARGEN_CARGA_S if desde is not None else None
    eventos = bd.eventos(desde=carga_desde, hasta=hasta)
    sesiones = {s["id"]: s for s in bd.sesiones(desde=carga_desde)}
    return calcular(eventos, actividad, definicion, sesiones, desde, hasta, ahora, sesion_activa)


def formatear_duracion(seg: float | None) -> str:
    if seg is None:
        return "—"
    seg = int(round(seg))
    h, resto = divmod(seg, 3600)
    m, s = divmod(resto, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"
