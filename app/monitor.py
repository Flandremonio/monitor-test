"""
Hilo de trabajo: captura -> análisis -> máquina de estados -> avisos.

Nunca envía entradas al juego. Solo publica "instantáneas" para la interfaz.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

import cv2
import numpy as np

from . import captura
from .config import Config
from .notificaciones import Notificador
from .registrador import Registrador
from .capturas import GuardadorCapturas
from .vision import Analizador, ResultadoAnalisis

log = logging.getLogger(__name__)
eventos = logging.getLogger("eventos")


class Estado(str, Enum):
    DETENIDO = "Detenido"
    SIN_VENTANA = "Sin ventana del juego"
    BUSCANDO = "Buscando spot"
    SPOT_VISIBLE = "Spot de pesca visible"
    INTERACCION = "Interacción disponible (F)"
    AGOTADO = "Spot agotado: buscá otro lugar"
    ERROR = "Error de captura"


@dataclass
class Instantanea:
    estado: Estado
    detalle: str = ""
    metodo: str = ""
    tamano: tuple[int, int] = (0, 0)
    resultado: ResultadoAnalisis | None = None
    preview: np.ndarray | None = None
    ultima_deteccion: datetime | None = None
    ms_captura: float = 0.0
    ms_analisis: float = 0.0
    avisos: list[str] = field(default_factory=list)
    estadisticas: dict | None = None      # resumen de la pesca de hoy (ver estadisticas.py)
    capturas_sesion: int = 0
    capturas_mb: float = 0.0


class Monitor:
    def __init__(self, cfg: Config, notificador: Notificador, analizador: Analizador | None = None,
                 registrador: Registrador | None = None, capturas: GuardadorCapturas | None = None):
        self._cfg = cfg.copia()
        self._lock_cfg = threading.Lock()
        self.notificador = notificador
        self.analizador = analizador or Analizador()
        self.registrador = registrador
        self.capturas = capturas
        self.cola: "queue.Queue[Instantanea]" = queue.Queue(maxsize=1)

        self._hilo: threading.Thread | None = None
        self._parar = threading.Event()
        self._recargar = threading.Event()

        self._lock_frame = threading.Lock()
        self._ultimo_frame: np.ndarray | None = None

        self.estado = Estado.DETENIDO
        self._candidato: Estado | None = None
        self._conteo = 0
        self._ultima_deteccion: datetime | None = None
        self._miniatura_prev: np.ndarray | None = None
        self._resultado_prev: ResultadoAnalisis | None = None

    # ------------------------------------------------------------------ API para la GUI
    def actualizar_config(self, cfg: Config) -> None:
        with self._lock_cfg:
            self._cfg = cfg.copia()

    def solicitar_recarga_plantillas(self) -> None:
        self._recargar.set()

    def ultimo_frame(self) -> np.ndarray | None:
        with self._lock_frame:
            return None if self._ultimo_frame is None else self._ultimo_frame.copy()

    @property
    def corriendo(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    def iniciar(self) -> None:
        if self.corriendo:
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle_seguro, name="Monitor", daemon=True)
        self._hilo.start()
        eventos.info("Monitoreo iniciado")

    def detener(self) -> None:
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=5)
        self._hilo = None
        self._cambiar_estado(Estado.DETENIDO, self._cfg, avisar=False)
        self._publicar(Instantanea(Estado.DETENIDO))
        eventos.info("Monitoreo detenido")

    # ------------------------------------------------------------------ interno
    def _cfg_actual(self) -> Config:
        with self._lock_cfg:
            return self._cfg

    def _publicar(self, inst: Instantanea) -> None:
        """Cola de tamaño 1: la GUI siempre ve lo más reciente, sin acumular."""
        try:
            self.cola.get_nowait()
        except queue.Empty:
            pass
        try:
            self.cola.put_nowait(inst)
        except queue.Full:
            pass

    def _bucle_seguro(self) -> None:
        if self.registrador:
            self.registrador.iniciar()
        if self.capturas:
            self.capturas.nueva_sesion()
        try:
            self._bucle()
        except Exception:
            log.exception("Error inesperado en el hilo de monitoreo")
            self._publicar(Instantanea(Estado.ERROR, "Error inesperado (ver logs/monitor.log)"))
        finally:
            if self.registrador:
                self.registrador.detener()

    def _bucle(self) -> None:
        capturador: captura.Capturador | None = None
        clave_captura = None
        stats_t0, stats_n, stats_cap, stats_ana = time.time(), 0, 0.0, 0.0

        while not self._parar.is_set():
            cfg = self._cfg_actual()
            t_inicio = time.perf_counter()

            if self._recargar.is_set():
                self._recargar.clear()
                self.analizador.recargar()
                self._resultado_prev = None

            # (re)abrir el capturador si cambió el método o la ventana
            clave = (cfg.metodo_captura, cfg.titulo_ventana, cfg.ruta_archivo_prueba)
            if capturador is not None and clave != clave_captura:
                capturador.cerrar()
                capturador = None

            # -------- captura
            try:
                if capturador is None:
                    capturador, _ = captura.crear_capturador(cfg.metodo_captura, cfg.titulo_ventana,
                                                              cfg.ruta_archivo_prueba)
                    clave_captura = clave
                    self._miniatura_prev = None
                frame = capturador.capturar()
            except captura.VentanaNoDisponible as e:
                if self.registrador:
                    self.registrador.ventana_perdida(str(e))
                if capturador:
                    capturador.cerrar()
                capturador = None
                self._cambiar_estado(Estado.SIN_VENTANA, cfg, avisar=False, detalle=str(e))
                self._publicar(Instantanea(Estado.SIN_VENTANA, str(e)))
                self._parar.wait(2.0)
                continue
            except captura.ErrorCaptura as e:
                if self.registrador:
                    self.registrador.error_captura(str(e))
                if capturador:
                    capturador.cerrar()
                capturador = None
                log.warning("Fallo de captura: %s", e)
                self._cambiar_estado(Estado.ERROR, cfg, avisar=False, detalle=str(e))
                self._publicar(Instantanea(Estado.ERROR, str(e)))
                self._parar.wait(3.0)
                continue
            t_cap = (time.perf_counter() - t_inicio) * 1000

            # -------- normalizar tamaño para analizar (ahorra CPU en ventanas 4K)
            if frame.shape[1] > cfg.ancho_maximo_analisis > 0:
                f = cfg.ancho_maximo_analisis / frame.shape[1]
                frame = cv2.resize(frame, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
            with self._lock_frame:
                self._ultimo_frame = frame
            if self.registrador:
                self.registrador.frames_confirmacion = max(1, int(cfg.frames_confirmacion))
                self.registrador.ventana_encontrada(capturador.descripcion(), frame.shape[1], frame.shape[0])
            if self.capturas and capturador.nombre != "archivo":
                try:
                    self.capturas.procesar(frame, cfg)
                except Exception:
                    log.exception("Error guardando captura (el monitoreo sigue)")

            avisos = []
            if isinstance(capturador, captura.CapturaPantalla) and capturador.fraccion_tapada > 0.2:
                avisos.append(f"⚠ La ventana está tapada en un {capturador.fraccion_tapada:.0%}: "
                              "con el método 'pantalla' se analiza lo que la tapa. Usá WGC o PrintWindow.")
            if int(frame.max()) < 8:
                avisos.append("⚠ La captura salió negra: probá otro método o modo ventana sin bordes.")

            # -------- análisis (se saltea si el frame prácticamente no cambió)
            mini = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (96, 54), interpolation=cv2.INTER_AREA)
            sin_cambios = (self._miniatura_prev is not None and self._resultado_prev is not None
                           and mini.shape == self._miniatura_prev.shape
                           and float(cv2.absdiff(mini, self._miniatura_prev).mean()) < cfg.umbral_cambio_frame)
            if sin_cambios:
                res = self._resultado_prev
                res.reutilizado = True
            else:
                res = self.analizador.analizar(frame, cfg)
                self._miniatura_prev = mini
                self._resultado_prev = res
            if res.hay_algo:
                self._ultima_deteccion = datetime.now()

            # -------- máquina de estados con confirmación + registro en la base de datos
            self._procesar_estado(self._estado_crudo(res), cfg)
            if self.registrador:
                self.registrador.procesar(res, frame.shape[1], frame.shape[0])

            preview = Analizador.dibujar(frame, res)
            self._publicar(Instantanea(
                estado=self.estado,
                detalle=self._detalle(res),
                metodo=capturador.descripcion(),
                tamano=(frame.shape[1], frame.shape[0]),
                resultado=res,
                preview=preview,
                ultima_deteccion=self._ultima_deteccion,
                ms_captura=t_cap,
                ms_analisis=0.0 if sin_cambios else res.ms,
                avisos=avisos,
                estadisticas=self.registrador.resumen_hoy() if self.registrador else None,
                capturas_sesion=self.capturas.capturas_sesion if self.capturas else 0,
                capturas_mb=self.capturas.bytes_sesion / 1024 ** 2 if self.capturas else 0.0,
            ))

            # -------- diagnóstico cada 30 s
            stats_n += 1
            stats_cap += t_cap
            stats_ana += 0.0 if sin_cambios else res.ms
            if time.time() - stats_t0 > 30:
                log.debug("Rendimiento: %.1f ciclos/s, captura %.1f ms, análisis %.1f ms (promedios)",
                          stats_n / (time.time() - stats_t0), stats_cap / stats_n, stats_ana / stats_n)
                stats_t0, stats_n, stats_cap, stats_ana = time.time(), 0, 0.0, 0.0

            # -------- esperar el resto del intervalo (sin quemar CPU)
            transcurrido = time.perf_counter() - t_inicio
            self._parar.wait(max(0.02, cfg.intervalo_ms / 1000 - transcurrido))

        if capturador:
            capturador.cerrar()

    @staticmethod
    def _estado_crudo(res: ResultadoAnalisis) -> Estado:
        if res.agotado_confirmado:
            return Estado.AGOTADO
        if res.interaccion:
            return Estado.INTERACCION
        if res.spots:
            return Estado.SPOT_VISIBLE
        return Estado.BUSCANDO

    @staticmethod
    def _detalle(res: ResultadoAnalisis) -> str:
        partes = []
        if res.spots:
            partes.append(f"{len(res.spots)} spot(s), el más cercano en {res.spots[0].centro}")
        if res.interaccion:
            partes.append(f"tecla F ({res.interaccion.score:.2f})")
        if res.agotado:
            partes.append("mensaje de agotado" + ("" if res.agotado_confirmado else " (sin confirmar)"))
        return "; ".join(partes) or "nada detectado"

    def _procesar_estado(self, crudo: Estado, cfg: Config) -> None:
        if crudo == self._candidato:
            self._conteo += 1
        else:
            self._candidato, self._conteo = crudo, 1
        necesarios = max(1, int(cfg.frames_confirmacion))
        if crudo != self.estado and self._conteo >= necesarios:
            self._cambiar_estado(crudo, cfg)

    def _cambiar_estado(self, nuevo: Estado, cfg: Config, avisar: bool = True, detalle: str = "") -> None:
        anterior = self.estado
        if nuevo == anterior:
            return
        self.estado = nuevo
        eventos.info("Estado: %s → %s%s", anterior.value, nuevo.value, f" ({detalle})" if detalle else "")
        if not avisar:
            return
        n = self.notificador
        if nuevo == Estado.AGOTADO:
            n.notificar("agotado", "Spot agotado", "El lugar de pesca se quedó sin peces. Buscá otro spot.", cfg)
        elif nuevo == Estado.SPOT_VISIBLE and anterior in (Estado.BUSCANDO, Estado.AGOTADO) \
                and cfg.avisar_spot_nuevo:
            n.notificar("spot", "Spot de pesca visible", "Apareció un lugar de pesca en pantalla.", cfg)
        elif nuevo == Estado.INTERACCION and cfg.avisar_interaccion:
            n.notificar("interaccion", "Interacción disponible", "Estás junto a un spot: ya podés pescar.", cfg)
