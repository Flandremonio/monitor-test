"""
Puente entre el monitor y la base de datos.

Convierte lo que el monitor ve en cada frame en EVENTOS con flancos limpios
(aparece / desaparece), confirmados durante N frames para no registrar ruido.
Corre dentro del hilo del monitor. Si la base falla, el monitor sigue
funcionando: el error se registra en el log y no se interrumpe la detección.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

from . import estadisticas
from .base_datos import BaseDatos
from .vision import ResultadoAnalisis

log = logging.getLogger(__name__)

INTERVALO_LATIDO_S = 30.0
INTERVALO_RESUMEN_S = 15.0
REPETIR_ERROR_CADA_S = 300.0

# señal interna -> (evento al aparecer, evento al desaparecer o None)
SENALES = {
    "spot": ("spot_aparecio", "spot_desaparecio"),
    "interaccion": ("interaccion_aparecio", "interaccion_desaparecio"),
    "agotado": ("spot_agotado", None),
}


class Registrador:
    def __init__(self, bd: BaseDatos | None, frames_confirmacion: int = 2):
        self.bd = bd
        self.frames_confirmacion = max(1, frames_confirmacion)
        self.sesion_id: int | None = None
        self._estado = {s: False for s in SENALES}
        self._candidato = {s: False for s in SENALES}
        self._conteo = {s: 0 for s in SENALES}
        self._ultimo_latido = 0.0
        self._ultimo_resumen = 0.0
        self._resumen_cache: dict | None = None
        self._ultimo_error: tuple[str, float] = ("", 0.0)
        self._ventana_ok = False
        self._fallas_bd = 0

    @property
    def activo(self) -> bool:
        return self.bd is not None and self._fallas_bd < 20

    # ------------------------------------------------------------------ seguro
    def _seguro(self, fn, *a, **kw):
        if not self.activo:
            return None
        try:
            r = fn(*a, **kw)
            self._fallas_bd = 0
            return r
        except Exception:
            self._fallas_bd += 1
            log.exception("Error en la base de datos (%d seguidos)", self._fallas_bd)
            if self._fallas_bd >= 20:
                log.error("Se desactiva el registro de estadísticas por errores repetidos; "
                          "el monitor sigue funcionando. Revisá logs/monitor.log.")
            return None

    def _evento(self, tipo: str, datos: dict | None = None, ts: float | None = None) -> None:
        self._seguro(self.bd.registrar_evento, tipo, datos, self.sesion_id, ts)

    def evento_externo(self, tipo: str, datos: dict | None = None) -> None:
        """Para que otros módulos (p. ej. capturas) registren eventos en la sesión actual."""
        if self.sesion_id is not None:
            self._evento(tipo, datos)

    # ------------------------------------------------------------------ ciclo de vida
    def iniciar(self) -> None:
        if not self.activo:
            return
        self.sesion_id = self._seguro(self.bd.abrir_sesion)
        self._evento("monitor_iniciado")
        log.info("Registro de estadísticas: sesión %s abierta", self.sesion_id)

    def detener(self) -> None:
        if not self.activo or self.sesion_id is None:
            return
        self._cerrar_senales_abiertas()
        self._evento("monitor_detenido")
        self._seguro(self.bd.cerrar_sesion, self.sesion_id)
        log.info("Registro de estadísticas: sesión %s cerrada", self.sesion_id)
        self.sesion_id = None

    def _cerrar_senales_abiertas(self, ts: float | None = None) -> None:
        """Al perder la ventana o detenerse, se cierran las señales para no dejar intervalos colgados."""
        for s, (_ev_on, ev_off) in SENALES.items():
            if self._estado[s] and ev_off:
                self._evento(ev_off, {"motivo": "cierre"}, ts)
            self._estado[s] = self._candidato[s] = False
            self._conteo[s] = 0

    # ------------------------------------------------------------------ ventana / errores
    def ventana_encontrada(self, metodo: str, ancho: int, alto: int) -> None:
        if not self._ventana_ok:
            self._ventana_ok = True
            self._evento("ventana_encontrada", {"metodo": metodo, "ancho": ancho, "alto": alto})

    def ventana_perdida(self, motivo: str) -> None:
        self._cerrar_senales_abiertas()
        if self._ventana_ok:
            self._ventana_ok = False
            self._evento("ventana_perdida", {"motivo": motivo})

    def error_captura(self, mensaje: str) -> None:
        texto, cuando = self._ultimo_error
        ahora = time.time()
        if mensaje != texto or ahora - cuando > REPETIR_ERROR_CADA_S:
            self._ultimo_error = (mensaje, ahora)
            self._cerrar_senales_abiertas()
            self._ventana_ok = False
            self._evento("error_captura", {"mensaje": mensaje[:500]})

    # ------------------------------------------------------------------ frames
    def procesar(self, res: ResultadoAnalisis, ancho: int, alto: int, ts: float | None = None) -> None:
        if not self.activo or self.sesion_id is None:
            return
        ts = ts if ts is not None else time.time()
        crudo = {
            "spot": bool(res.spots),
            "interaccion": res.interaccion is not None,
            "agotado": bool(res.agotado_confirmado),
        }
        for s, valor in crudo.items():
            if valor == self._candidato[s]:
                self._conteo[s] += 1
            else:
                self._candidato[s], self._conteo[s] = valor, 1
            if self._conteo[s] >= self.frames_confirmacion and valor != self._estado[s]:
                self._estado[s] = valor
                ev_on, ev_off = SENALES[s]
                if valor:
                    self._evento(ev_on, self._datos_senal(s, res, ancho, alto), ts)
                elif ev_off:
                    self._evento(ev_off, None, ts)

        if ts - self._ultimo_latido > INTERVALO_LATIDO_S:
            self._ultimo_latido = ts
            self._seguro(self.bd.latido, self.sesion_id)

    @staticmethod
    def _datos_senal(senal: str, res: ResultadoAnalisis, ancho: int, alto: int) -> dict:
        def rel(d):
            cx, cy = d.centro
            return {"x": round(cx / max(1, ancho), 4), "y": round(cy / max(1, alto), 4),
                    "score": round(d.score, 3)}
        if senal == "spot" and res.spots:
            return {**rel(res.spots[0]), "cantidad": len(res.spots)}
        if senal == "interaccion" and res.interaccion:
            return rel(res.interaccion)
        if senal == "agotado" and res.agotado:
            return {"score": round(res.agotado.score, 3)}
        return {}

    # ------------------------------------------------------------------ resumen para la interfaz
    def resumen_hoy(self, forzar: bool = False) -> dict | None:
        """Resumen de la pesca de hoy, recalculado como mucho cada 15 s (barato)."""
        ahora = time.time()
        if not self.activo:
            return None
        if not forzar and self._resumen_cache is not None and ahora - self._ultimo_resumen < INTERVALO_RESUMEN_S:
            return self._resumen_cache
        self._ultimo_resumen = ahora
        inicio_dia = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        r = self._seguro(estadisticas.resumen, self.bd, "pesca", desde=inicio_dia, ahora=ahora,
                         sesion_activa=self.sesion_id)
        self._resumen_cache = r.como_dict() if r else None
        return self._resumen_cache
