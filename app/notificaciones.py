"""
Avisos al usuario. Ninguno toca el juego ni roba el foco:
  - Sonido del sistema (winsound, viene con Python).
  - Notificación de Windows (paquete opcional `winotify`).
  - Parpadeo del botón de ESTE programa en la barra de tareas (FlashWindowEx).
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time

log = logging.getLogger("eventos")

ES_WINDOWS = sys.platform == "win32"

try:
    from winotify import Notification  # type: ignore
except ImportError:  # opcional
    Notification = None


if ES_WINDOWS:
    from ctypes import wintypes

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    FLASHW_TRAY = 0x2
    FLASHW_TIMERNOFG = 0xC


class Notificador:
    def __init__(self) -> None:
        self.hwnd_propia: int | None = None     # la GUI lo completa
        self._ultimo: dict[str, float] = {}
        self._avisado_winotify = False

    def notificar(self, clave: str, titulo: str, mensaje: str, cfg) -> None:
        ahora = time.time()
        if ahora - self._ultimo.get(clave, 0.0) < float(cfg.cooldown_notificacion_s):
            log.debug("Aviso '%s' omitido (cooldown)", clave)
            return
        self._ultimo[clave] = ahora
        log.info("🔔 %s — %s", titulo, mensaje)

        if cfg.sonido:
            self._sonido(clave)
        if cfg.notificacion_windows:
            self._toast(titulo, mensaje)
        if cfg.parpadear_ventana:
            self._parpadear()

    # ------------------------------------------------------------------
    def _sonido(self, clave: str) -> None:
        if not ES_WINDOWS:
            return
        try:
            import winsound
            alias = "SystemExclamation" if clave == "agotado" else "SystemAsterisk"
            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception as e:
            log.debug("No se pudo reproducir sonido: %s", e)

    def _toast(self, titulo: str, mensaje: str) -> None:
        if Notification is None:
            if not self._avisado_winotify:
                logging.getLogger(__name__).info(
                    "Notificaciones de Windows desactivadas: instalá 'winotify' para activarlas")
                self._avisado_winotify = True
            return

        def _mostrar():
            try:
                Notification(app_id="Monitor de pesca", title=titulo, msg=mensaje, duration="short").show()
            except Exception as e:
                logging.getLogger(__name__).debug("winotify falló: %s", e)

        threading.Thread(target=_mostrar, daemon=True).start()

    def _parpadear(self) -> None:
        if not ES_WINDOWS or not self.hwnd_propia:
            return
        try:
            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), self.hwnd_propia, FLASHW_TRAY | FLASHW_TIMERNOFG, 0, 0)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception as e:
            logging.getLogger(__name__).debug("FlashWindowEx falló: %s", e)
