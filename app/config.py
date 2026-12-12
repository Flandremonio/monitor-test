"""
Configuración del monitor. Se guarda en config.json (al lado de main.py).

Las regiones de interés (ROI) se guardan como fracciones del área del juego
[x, y, ancho, alto] entre 0 y 1, así funcionan con cualquier resolución.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field

log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUTA_CONFIG = os.path.join(BASE_DIR, "config.json")
CARPETA_PLANTILLAS = os.path.join(BASE_DIR, "plantillas")
CARPETA_LOGS = os.path.join(BASE_DIR, "logs")

# Nombre interno del detector -> carpeta de plantillas
DETECTORES = {
    "spot": "Spot de pesca (icono en el agua)",
    "interaccion": "Indicador de interacción (tecla F)",
    "agotado": "Mensaje 'ran out of fish'",
    "okay": "Botón Okay del mensaje",
}


@dataclass
class ConfigDetector:
    habilitado: bool = True
    umbral: float = 0.75                  # sensibilidad: similitud mínima (0-1). Más bajo = más sensible
    roi: list = field(default_factory=lambda: [0.0, 0.0, 1.0, 1.0])
    escala_min: float = 0.7               # rango de escalas a probar sobre la plantilla
    escala_max: float = 1.4
    pasos_escala: int = 6
    escala_procesamiento: float = 1.0     # <1 reduce la imagen antes de analizar (menos CPU, menos precisión)
    modo: str = "gris"                    # "gris" o "bordes" (bordes tolera más cambios de iluminación)
    max_resultados: int = 10


def _detectores_por_defecto() -> dict:
    return {
        "spot": ConfigDetector(umbral=0.80, escala_procesamiento=0.5),
        "interaccion": ConfigDetector(umbral=0.80, escala_procesamiento=0.5, max_resultados=1),
        "agotado": ConfigDetector(umbral=0.75, roi=[0.1, 0.1, 0.8, 0.8], escala_procesamiento=0.5,
                                  pasos_escala=10, max_resultados=1),
        "okay": ConfigDetector(umbral=0.80, roi=[0.1, 0.1, 0.8, 0.8], escala_procesamiento=0.5,
                               max_resultados=1),
    }


@dataclass
class Config:
    titulo_ventana: str = "Eterspire"     # se busca como texto contenido en el título (sin mayúsculas)
    metodo_captura: str = "auto"          # auto | wgc | printwindow | pantalla | archivo
    ruta_archivo_prueba: str = "capturas_prueba"   # para metodo "archivo": imagen o carpeta
    intervalo_ms: int = 500               # cada cuánto se analiza (500 ms = 2 veces por segundo)
    frames_confirmacion: int = 2          # frames seguidos necesarios para cambiar de estado
    umbral_cambio_frame: float = 1.5      # si el frame casi no cambió, se reutiliza la detección anterior
    ancho_maximo_analisis: int = 1920     # si la ventana es más grande, se reduce a este ancho antes de analizar
    requerir_okay_para_agotado: bool = True
    sonido: bool = True
    notificacion_windows: bool = True
    parpadear_ventana: bool = True
    cooldown_notificacion_s: float = 10.0
    avisar_spot_nuevo: bool = True
    avisar_interaccion: bool = True
    registrar_estadisticas: bool = True   # guarda eventos en datos/eterspire.db (se lee al abrir el programa)
    guardar_capturas: bool = True         # capturas del juego para aprender (datos/capturas/)
    capturas_intervalo_min_s: float = 10.0  # mínimo de segundos entre dos capturas
    capturas_umbral_cambio: float = 5.0   # cuánto tiene que cambiar la escena (más bajo = más capturas)
    capturas_limite_gb: float = 5.0       # tope de espacio por sesión
    capturas_calidad_jpg: int = 85
    detectores: dict = field(default_factory=_detectores_por_defecto)

    # ---------- persistencia ----------
    def guardar(self, ruta: str = RUTA_CONFIG) -> None:
        datos = asdict(self)
        try:
            with open(ruta, "w", encoding="utf-8") as f:
                json.dump(datos, f, indent=2, ensure_ascii=False)
            log.debug("Configuración guardada en %s", ruta)
        except OSError:
            log.exception("No se pudo guardar la configuración")

    @classmethod
    def cargar(cls, ruta: str = RUTA_CONFIG) -> "Config":
        cfg = cls()
        if not os.path.exists(ruta):
            cfg.guardar(ruta)
            return cfg
        try:
            with open(ruta, encoding="utf-8") as f:
                datos = json.load(f)
        except (OSError, json.JSONDecodeError):
            log.exception("config.json dañado; se usan valores por defecto")
            return cfg

        for k, v in datos.items():
            if k == "detectores" or not hasattr(cfg, k):
                continue
            setattr(cfg, k, v)
        for nombre, dcfg in (datos.get("detectores") or {}).items():
            if nombre not in cfg.detectores:
                continue
            base = cfg.detectores[nombre]
            for k, v in dcfg.items():
                if hasattr(base, k):
                    setattr(base, k, v)
        return cfg

    def copia(self) -> "Config":
        """Copia independiente (el hilo de trabajo usa una copia para no pisarse con la GUI)."""
        c = Config(**{k: v for k, v in asdict(self).items() if k != "detectores"})
        c.detectores = {n: ConfigDetector(**asdict(d)) for n, d in self.detectores.items()}
        return c
