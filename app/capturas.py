"""
Capturas automáticas del juego para ir APRENDIENDO cómo es (menús, NPCs, mapas,
misiones, interfaz). Solo guarda imágenes de la ventana del juego; no envía nada.

Cómo decide cuándo guardar:
  - Compara una miniatura del frame actual con la de la última captura guardada.
  - Si la escena cambió lo suficiente (se abrió un menú, el mapa, otra zona...) y
    pasaron al menos `capturas_intervalo_min_s` segundos, guarda una captura.
  - Descarta escenas casi idénticas a alguna de las últimas guardadas (evita
    guardar 20 veces el mismo menú si lo abrís y cerrás).
  - Tope de espacio por sesión (por defecto 5 GB).

Ciclo de aprendizaje:
  1. Se guardan en  datos/capturas/AAAA-MM-DD/HHMMSS.jpg
  2. Claude las analiza y escribe lo aprendido en docs/JUEGO.md
  3. Claude anota las analizadas en  datos/capturas/analizadas.txt
  4. La herramienta las borra al abrirse (o con el botón "Borrar analizadas").
"""
from __future__ import annotations

import logging
import os
import time
from collections import deque
from datetime import datetime

import cv2
import numpy as np

from .base_datos import CARPETA_DATOS

log = logging.getLogger(__name__)

CARPETA_CAPTURAS = os.path.join(CARPETA_DATOS, "capturas")
ARCHIVO_ANALIZADAS = os.path.join(CARPETA_CAPTURAS, "analizadas.txt")
TAM_MINIATURA = (64, 36)
RECIENTES_PARA_DESCARTE = 30


def _miniatura(frame: np.ndarray) -> np.ndarray:
    gris = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    mini = cv2.resize(gris, TAM_MINIATURA, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(mini, (3, 3), 0)


def _diferencia(a: np.ndarray, b: np.ndarray) -> float:
    return float(cv2.absdiff(a, b).mean())


def borrar_analizadas(carpeta: str = CARPETA_CAPTURAS) -> int:
    """Borra las capturas listadas en analizadas.txt (rutas relativas a la carpeta de capturas).
    Devuelve cuántas borró. Nunca borra nada fuera de esa carpeta."""
    lista = os.path.join(carpeta, "analizadas.txt")
    if not os.path.exists(lista):
        return 0
    base = os.path.realpath(carpeta)
    borradas, pendientes = 0, []
    with open(lista, encoding="utf-8") as f:
        nombres = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    for rel in nombres:
        ruta = os.path.realpath(os.path.join(carpeta, rel))
        if not ruta.startswith(base + os.sep) or not ruta.lower().endswith((".jpg", ".png")):
            log.warning("Se ignora una ruta inválida en analizadas.txt: %s", rel)
            continue
        try:
            if os.path.exists(ruta):
                os.remove(ruta)
                borradas += 1
        except OSError:
            pendientes.append(rel)   # p. ej. archivo abierto: se reintenta la próxima vez
    # carpetas de días que quedaron vacías
    for nombre in os.listdir(carpeta):
        sub = os.path.join(carpeta, nombre)
        if os.path.isdir(sub) and not os.listdir(sub):
            try:
                os.rmdir(sub)
            except OSError:
                pass
    with open(lista, "w", encoding="utf-8") as f:
        f.write("# Capturas ya analizadas por Claude. Se borran al abrir la herramienta.\n")
        f.writelines(p + "\n" for p in pendientes)
    if borradas:
        log.info("Se borraron %d captura(s) ya analizadas", borradas)
    return borradas


def resumen_carpeta(carpeta: str = CARPETA_CAPTURAS) -> tuple[int, int]:
    """(cantidad de capturas, bytes) guardadas actualmente."""
    n = total = 0
    if not os.path.isdir(carpeta):
        return 0, 0
    for raiz, _dirs, archivos in os.walk(carpeta):
        for a in archivos:
            if a.lower().endswith((".jpg", ".png")):
                n += 1
                try:
                    total += os.path.getsize(os.path.join(raiz, a))
                except OSError:
                    pass
    return n, total


class GuardadorCapturas:
    def __init__(self, carpeta: str = CARPETA_CAPTURAS, registrar_evento=None):
        self.carpeta = carpeta
        self.registrar_evento = registrar_evento     # callable(tipo, datos) o None
        os.makedirs(carpeta, exist_ok=True)
        try:
            borrar_analizadas(carpeta)
        except Exception:
            log.exception("No se pudieron borrar las capturas analizadas")
        self._ultima_mini: np.ndarray | None = None
        self._ultimo_guardado = 0.0
        self._recientes: deque[np.ndarray] = deque(maxlen=RECIENTES_PARA_DESCARTE)
        self.bytes_sesion = 0
        self.capturas_sesion = 0
        self._aviso_tope = False

    def nueva_sesion(self) -> None:
        self.bytes_sesion = 0
        self.capturas_sesion = 0
        self._aviso_tope = False
        self._ultima_mini = None

    def procesar(self, frame: np.ndarray, cfg) -> str | None:
        """Guarda el frame si la escena cambió. Devuelve la ruta guardada o None."""
        if not cfg.guardar_capturas or frame is None or frame.size == 0:
            return None
        ahora = time.time()
        if ahora - self._ultimo_guardado < float(cfg.capturas_intervalo_min_s):
            return None
        if int(frame.max()) < 8:      # captura negra: no sirve
            return None
        limite = float(cfg.capturas_limite_gb) * 1024 ** 3
        if self.bytes_sesion >= limite:
            if not self._aviso_tope:
                log.warning("Se alcanzó el tope de %.1f GB de capturas en esta sesión; no se guardan más",
                            cfg.capturas_limite_gb)
                self._aviso_tope = True
            return None

        mini = _miniatura(frame)
        umbral = float(cfg.capturas_umbral_cambio)
        if self._ultima_mini is not None and _diferencia(mini, self._ultima_mini) < umbral:
            return None                                   # misma escena que la última guardada
        if any(_diferencia(mini, r) < umbral * 0.5 for r in self._recientes):
            self._ultima_mini = mini                      # escena ya vista hace poco
            return None

        dia = datetime.now().strftime("%Y-%m-%d")
        carpeta_dia = os.path.join(self.carpeta, dia)
        os.makedirs(carpeta_dia, exist_ok=True)
        nombre = datetime.now().strftime("%H%M%S") + ".jpg"
        ruta = os.path.join(carpeta_dia, nombre)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(cfg.capturas_calidad_jpg)])
        if not ok:
            log.warning("No se pudo codificar la captura")
            return None
        try:
            with open(ruta, "wb") as f:
                f.write(buf.tobytes())
        except OSError:
            log.exception("No se pudo guardar la captura %s", ruta)
            return None

        self._ultima_mini = mini
        self._recientes.append(mini)
        self._ultimo_guardado = ahora
        self.bytes_sesion += len(buf)
        self.capturas_sesion += 1
        rel = f"{dia}/{nombre}"
        log.debug("Captura guardada: %s (%d KB)", rel, len(buf) // 1024)
        if self.registrar_evento:
            try:
                self.registrar_evento("captura_guardada", {"archivo": rel, "kb": len(buf) // 1024})
            except Exception:
                log.debug("No se pudo registrar el evento de captura", exc_info=True)
        return ruta
