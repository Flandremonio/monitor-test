"""
Procesamiento visual: búsqueda de plantillas con OpenCV.

- matchTemplate con TM_CCOEFF_NORMED: compara formas restando el promedio y
  normalizando, así tolera cambios de brillo/contraste.
- Varias escalas por plantilla: tolera otra resolución o zoom de cámara.
- Región de interés (ROI) y reducción de la imagen para ahorrar CPU.
- Supresión de no-máximos (NMS) para no contar dos veces el mismo objeto.
- Modo "bordes" (Canny) opcional para iluminación muy variable.
"""
from __future__ import annotations

import glob
import logging
import os
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from .config import CARPETA_PLANTILLAS, DETECTORES, Config, ConfigDetector

log = logging.getLogger(__name__)

COLORES = {  # BGR para dibujar
    "spot": (0, 220, 255),
    "interaccion": (80, 255, 80),
    "agotado": (60, 60, 255),
    "okay": (255, 160, 40),
}


@dataclass
class Deteccion:
    detector: str
    plantilla: str
    x: int
    y: int
    w: int
    h: int
    score: float
    escala: float

    @property
    def centro(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2


@dataclass
class ResultadoAnalisis:
    spots: list[Deteccion] = field(default_factory=list)
    interaccion: Deteccion | None = None
    agotado: Deteccion | None = None
    okay: Deteccion | None = None
    agotado_confirmado: bool = False
    rois: dict = field(default_factory=dict)      # nombre -> (x, y, w, h) en píxeles
    ms: float = 0.0
    reutilizado: bool = False

    @property
    def hay_algo(self) -> bool:
        return bool(self.spots or self.interaccion or self.agotado_confirmado)


def roi_a_pixeles(roi: list, ancho: int, alto: int) -> tuple[int, int, int, int]:
    fx, fy, fw, fh = (float(v) for v in roi)
    fx, fy = min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0)
    fw, fh = min(max(fw, 0.0), 1.0 - fx), min(max(fh, 0.0), 1.0 - fy)
    x, y = int(round(fx * ancho)), int(round(fy * alto))
    w, h = max(1, int(round(fw * ancho))), max(1, int(round(fh * alto)))
    return x, y, min(w, ancho - x), min(h, alto - y)


def preprocesar(img: np.ndarray, modo: str) -> np.ndarray:
    gris = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if modo == "bordes":
        gris = cv2.GaussianBlur(gris, (3, 3), 0)
        gris = cv2.Canny(gris, 60, 160)
        gris = cv2.dilate(gris, np.ones((2, 2), np.uint8))
    return gris


def _iou(a: Deteccion, b: Deteccion) -> float:
    x1, y1 = max(a.x, b.x), max(a.y, b.y)
    x2, y2 = min(a.x + a.w, b.x + b.w), min(a.y + a.h, b.y + b.h)
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    union = a.w * a.h + b.w * b.h - inter
    return inter / union if union else 0.0


class Plantilla:
    def __init__(self, ruta: str):
        self.ruta = ruta
        self.nombre = os.path.basename(ruta)
        img = cv2.imread(ruta, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"No se pudo leer la plantilla {ruta}")
        self.img = img
        self._cache: dict[tuple, np.ndarray] = {}

    def preparada(self, escala: float, modo: str) -> np.ndarray:
        clave = (round(escala, 3), modo)
        t = self._cache.get(clave)
        if t is None:
            h, w = self.img.shape[:2]
            nw, nh = max(1, int(round(w * escala))), max(1, int(round(h * escala)))
            interp = cv2.INTER_AREA if escala < 1 else cv2.INTER_LINEAR
            t = preprocesar(cv2.resize(self.img, (nw, nh), interpolation=interp), modo)
            self._cache[clave] = t
        return t


class DetectorPlantillas:
    def __init__(self, nombre: str, carpeta: str):
        self.nombre = nombre
        self.carpeta = carpeta
        self.plantillas: list[Plantilla] = []
        # Escala con la que se encontró por última vez: se prueba primero (mucho más barato)
        self.escala_aprendida: float | None = None
        self.fallos_seguidos = 0
        self.recargar()

    def recargar(self) -> None:
        os.makedirs(self.carpeta, exist_ok=True)
        rutas = sorted(sum((glob.glob(os.path.join(self.carpeta, e)) for e in ("*.png", "*.jpg", "*.bmp")), []))
        nuevas = []
        for r in rutas:
            try:
                nuevas.append(Plantilla(r))
            except ValueError as e:
                log.warning("%s", e)
        self.plantillas = nuevas
        self.escala_aprendida, self.fallos_seguidos = None, 0
        if not nuevas:
            log.warning("Detector '%s': no hay plantillas en %s", self.nombre, self.carpeta)
        else:
            log.info("Detector '%s': %d plantilla(s) cargada(s)", self.nombre, len(nuevas))

    @staticmethod
    def _escalas(cfg: ConfigDetector) -> list[float]:
        lo, hi = sorted((float(cfg.escala_min), float(cfg.escala_max)))
        n = max(1, int(cfg.pasos_escala))
        escalas = list(np.linspace(lo, hi, n)) if n > 1 else [lo]
        if lo <= 1.0 <= hi:  # la escala original de la plantilla siempre se prueba
            escalas = [e for e in escalas if abs(e - 1.0) > 0.02] + [1.0]
        return sorted(escalas)

    def detectar(self, frame: np.ndarray, cfg: ConfigDetector,
                 roi_px: tuple[int, int, int, int] | None = None) -> list[Deteccion]:
        if not self.plantillas or not cfg.habilitado:
            return []
        H, W = frame.shape[:2]
        rx, ry, rw, rh = roi_px or roi_a_pixeles(cfg.roi, W, H)
        recorte = frame[ry:ry + rh, rx:rx + rw]
        if recorte.size == 0:
            return []

        p = float(cfg.escala_procesamiento) or 1.0
        if abs(p - 1.0) > 1e-3:
            recorte = cv2.resize(recorte, None, fx=p, fy=p, interpolation=cv2.INTER_AREA)
        img = preprocesar(recorte, cfg.modo)
        ih, iw = img.shape[:2]
        umbral = float(cfg.umbral)

        lo, hi = sorted((float(cfg.escala_min), float(cfg.escala_max)))
        n = max(1, int(cfg.pasos_escala))
        paso_grueso = (hi - lo) / (n - 1) if n > 1 else 0.05

        mapas: dict[str, dict[float, tuple[np.ndarray, int, int]]] = {pl.nombre: {} for pl in self.plantillas}

        def evaluar(pl: Plantilla, esc: float) -> None:
            esc = round(esc, 3)
            m = mapas[pl.nombre]
            if esc in m or esc <= 0.1:
                return
            t = pl.preparada(esc * p, cfg.modo)
            th, tw = t.shape[:2]
            if th < 6 or tw < 6 or th > ih or tw > iw or (cfg.modo == "bordes" and not t.any()):
                m[esc] = (np.empty((0, 0), np.float32), tw, th)
                return
            r = cv2.matchTemplate(img, t, cv2.TM_CCOEFF_NORMED)
            np.nan_to_num(r, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
            m[esc] = (r, tw, th)

        def mejor(pl: Plantilla) -> tuple[float, float]:
            return max(((float(r.max()) if r.size else -1.0, e) for e, (r, _, _) in mapas[pl.nombre].items()),
                       default=(-1.0, 1.0))

        # 1) camino rápido: la escala con la que se encontró la última vez (y vecinas)
        ea = self.escala_aprendida
        encontrado_rapido = False
        if ea is not None and lo - 0.05 <= ea <= hi + 0.05 and self.fallos_seguidos < 5:
            for pl in self.plantillas:
                for e in (ea, ea * 0.985, ea * 1.015):
                    evaluar(pl, e)
            encontrado_rapido = any(mejor(pl)[0] >= umbral for pl in self.plantillas)

        # 2) búsqueda gruesa en todo el rango + refinamiento alrededor de la mejor escala
        if not encontrado_rapido:
            for pl in self.plantillas:
                for e in self._escalas(cfg):
                    evaluar(pl, e)
                puntaje, best = mejor(pl)
                if puntaje >= umbral - 0.3:  # sólo refinar si hay algo prometedor
                    paso = paso_grueso
                    while paso > 0.012:
                        paso /= 2
                        for e in (best - paso, best + paso):
                            if lo - paso <= e <= hi + paso:
                                evaluar(pl, e)
                        puntaje, best = mejor(pl)

        puntaje, best = max((mejor(pl) for pl in self.plantillas), default=(-1.0, 1.0))
        if puntaje >= umbral:
            if self.escala_aprendida is None or abs(best - self.escala_aprendida) > 0.005:
                log.debug("Detector '%s': escala %.3f (puntaje %.2f)", self.nombre, best, puntaje)
            self.escala_aprendida, self.fallos_seguidos = best, 0
        elif self.escala_aprendida is not None:
            self.fallos_seguidos += 1

        candidatos: list[Deteccion] = []
        for pl in self.plantillas:
            for esc, (res, tw, th) in mapas[pl.nombre].items():
                if not res.size:
                    continue
                ys, xs = np.nonzero(res >= umbral)
                if len(xs) == 0:
                    continue
                puntajes = res[ys, xs]
                if len(puntajes) > 300:  # quedarnos con los mejores para que NMS sea barato
                    idx = np.argpartition(-puntajes, 300)[:300]
                    xs, ys, puntajes = xs[idx], ys[idx], puntajes[idx]
                for x, y, s in zip(xs, ys, puntajes):
                    candidatos.append(Deteccion(
                        self.nombre, pl.nombre,
                        int(rx + x / p), int(ry + y / p), int(tw / p), int(th / p),
                        float(s), float(esc)))

        candidatos.sort(key=lambda d: d.score, reverse=True)
        elegidos: list[Deteccion] = []
        for c in candidatos:
            if all(_iou(c, e) < 0.3 for e in elegidos):
                elegidos.append(c)
                if len(elegidos) >= max(1, int(cfg.max_resultados)):
                    break
        return elegidos


class Analizador:
    """Junta los cuatro detectores y decide qué hay en pantalla."""

    def __init__(self, carpeta_plantillas: str = CARPETA_PLANTILLAS):
        self.carpeta = carpeta_plantillas
        self.detectores = {n: DetectorPlantillas(n, os.path.join(carpeta_plantillas, n)) for n in DETECTORES}

    def recargar(self) -> None:
        for d in self.detectores.values():
            d.recargar()

    def analizar(self, frame: np.ndarray, cfg: Config) -> ResultadoAnalisis:
        t0 = time.perf_counter()
        H, W = frame.shape[:2]
        res = ResultadoAnalisis()
        for n, dcfg in cfg.detectores.items():
            res.rois[n] = roi_a_pixeles(dcfg.roi, W, H)

        def correr(nombre: str) -> list[Deteccion]:
            dcfg = cfg.detectores.get(nombre)
            det = self.detectores.get(nombre)
            if dcfg is None or det is None:
                return []
            return det.detectar(frame, dcfg, res.rois[nombre])

        # 1) Mensaje de agotado (texto) + confirmación con el botón Okay debajo
        agot = correr("agotado")
        if agot:
            res.agotado = agot[0]
            if cfg.requerir_okay_para_agotado:
                for ok in correr("okay"):
                    if self._okay_corresponde(res.agotado, ok):
                        res.okay = ok
                        break
                res.agotado_confirmado = res.okay is not None
            else:
                res.agotado_confirmado = True

        # 2) Indicador de interacción (tecla F)
        inter = correr("interaccion")
        res.interaccion = inter[0] if inter else None

        # 3) Spots de pesca, ordenados del más cercano al centro (donde suele estar el personaje)
        spots = correr("spot")
        cx, cy = W / 2, H / 2
        res.spots = sorted(spots, key=lambda d: (d.centro[0] - cx) ** 2 + (d.centro[1] - cy) ** 2)

        res.ms = (time.perf_counter() - t0) * 1000
        return res

    @staticmethod
    def _okay_corresponde(texto: Deteccion, ok: Deteccion) -> bool:
        """El botón tiene que estar debajo del texto y más o menos centrado con él
        (así no se confunde con el Okay de otros carteles)."""
        tx, ty = texto.centro
        ox, oy = ok.centro
        return oy > ty and (oy - ty) < texto.h * 8 and abs(ox - tx) < max(texto.w * 1.5, ok.w)

    @staticmethod
    def dibujar(frame: np.ndarray, res: ResultadoAnalisis, mostrar_rois: bool = True) -> np.ndarray:
        img = frame.copy()
        grosor = max(1, frame.shape[1] // 640)
        if mostrar_rois:
            for n, (x, y, w, h) in res.rois.items():
                if (w, h) != (frame.shape[1], frame.shape[0]) or x or y:
                    cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), COLORES.get(n, (200, 200, 200)), 1,
                                  cv2.LINE_AA)
        dets = list(res.spots)
        dets += [d for d in (res.interaccion, res.agotado, res.okay) if d]
        for d in dets:
            c = COLORES.get(d.detector, (255, 255, 255))
            cv2.rectangle(img, (d.x, d.y), (d.x + d.w, d.y + d.h), c, grosor + 1, cv2.LINE_AA)
            cv2.putText(img, f"{d.detector} {d.score:.2f}", (d.x, max(12, d.y - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4 * grosor + 0.1, c, grosor, cv2.LINE_AA)
        if res.spots:
            cv2.drawMarker(img, res.spots[0].centro, COLORES["spot"], cv2.MARKER_CROSS, 18, grosor + 1)
        return img
