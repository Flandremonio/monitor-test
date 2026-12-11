"""
Monitor visual de pesca para Eterspire.

Herramienta de SOLO LECTURA: mira la ventana del juego, detecta el estado de la
pesca y te avisa. No envía teclas, clicks ni ningún tipo de entrada al juego.

Uso:
    python main.py                    -> abre la interfaz
    python main.py --probar CARPETA   -> analiza imágenes sueltas y guarda el resultado
                                         en CARPETA/resultado_*.png (sin interfaz)
    python main.py --estadisticas [N] -> resumen de los últimos N días (por defecto 1) en la consola
"""
from __future__ import annotations

import argparse
import glob
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

import cv2

from app.config import CARPETA_LOGS, Config


def configurar_logging() -> None:
    os.makedirs(CARPETA_LOGS, exist_ok=True)
    raiz = logging.getLogger()
    raiz.setLevel(logging.DEBUG)

    archivo = RotatingFileHandler(os.path.join(CARPETA_LOGS, "monitor.log"), maxBytes=1_000_000,
                                  backupCount=3, encoding="utf-8")
    archivo.setLevel(logging.DEBUG)
    archivo.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(threadName)s %(name)s: %(message)s"))
    raiz.addHandler(archivo)

    consola = logging.StreamHandler()
    consola.setLevel(logging.INFO)
    consola.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    raiz.addHandler(consola)

    # errores no capturados también al log
    def _excepthook(tipo, valor, tb):
        logging.getLogger("main").critical("Error no controlado", exc_info=(tipo, valor, tb))
        sys.__excepthook__(tipo, valor, tb)
    sys.excepthook = _excepthook


def modo_prueba(ruta: str, cfg: Config) -> int:
    """Corre el análisis sobre imágenes de disco. Útil para calibrar umbrales."""
    from app.vision import Analizador

    analizador = Analizador()
    if os.path.isdir(ruta):
        archivos = sorted(f for e in ("*.png", "*.jpg", "*.jpeg", "*.bmp") for f in glob.glob(os.path.join(ruta, e))
                          if not os.path.basename(f).startswith("resultado_"))
    else:
        archivos = [ruta]
    if not archivos:
        print(f"No hay imágenes en {ruta}")
        return 1
    for f in archivos:
        img = cv2.imread(f)
        if img is None:
            print(f"[!] No se pudo leer {f}")
            continue
        res = analizador.analizar(img, cfg)
        print(f"\n{os.path.basename(f)}  ({img.shape[1]}x{img.shape[0]}, {res.ms:.0f} ms)")
        print(f"  spots:       {[(d.centro, round(d.score, 2)) for d in res.spots] or 'ninguno'}")
        print(f"  interacción: {(res.interaccion.centro, round(res.interaccion.score, 2)) if res.interaccion else 'no'}")
        print(f"  agotado:     {'SÍ (confirmado)' if res.agotado_confirmado else 'parecido sin confirmar' if res.agotado else 'no'}")
        salida = os.path.join(os.path.dirname(f), "resultado_" + os.path.basename(f))
        cv2.imwrite(salida, Analizador.dibujar(img, res))
    return 0


def modo_estadisticas(dias: float) -> int:
    """Imprime el resumen de cada actividad de los últimos N días."""
    import time
    from datetime import datetime
    from app import estadisticas
    from app.base_datos import BaseDatos, RUTA_BD

    if not os.path.exists(RUTA_BD):
        print("Todavía no hay datos (la base se crea al iniciar el monitoreo).")
        return 0
    bd = BaseDatos()
    ahora = time.time()
    desde = ahora - dias * 86400
    fmt = estadisticas.formatear_duracion
    print(f"Estadísticas desde {datetime.fromtimestamp(desde):%d/%m %H:%M} hasta ahora")
    for act in estadisticas.cargar_definiciones():
        r = estadisticas.resumen(bd, act, desde=desde, ahora=ahora)
        if r is None:
            continue
        print(f"\n== {r.nombre} ({r.estado}) ==")
        print(f"  tiempo activo: {fmt(r.tiempo_activo_s)} en {len(r.periodos)} período(s)")
        for p in r.periodos:
            print(f"    {datetime.fromtimestamp(p.inicio):%d/%m %H:%M:%S} → "
                  f"{datetime.fromtimestamp(p.fin):%H:%M:%S}  ({fmt(p.duracion)})")
        for nombre, v in r.contadores.items():
            ph = f"  ({v['por_hora']}/h)" if v["por_hora"] is not None else ""
            print(f"  {nombre}: {v['cantidad']}{ph}")
        for nombre, v in r.duraciones.items():
            print(f"  {nombre}: promedio {fmt(v['promedio_s'])}, mín {fmt(v['min_s'])}, "
                  f"máx {fmt(v['max_s'])} ({v['cantidad']} casos)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor visual de pesca para Eterspire (solo lectura)")
    parser.add_argument("--probar", metavar="RUTA", help="analizar una imagen o carpeta de imágenes, sin interfaz")
    parser.add_argument("--estadisticas", metavar="DIAS", nargs="?", const=1.0, type=float,
                        help="mostrar el resumen de los últimos DIAS días (por defecto 1)")
    args = parser.parse_args()

    configurar_logging()
    log = logging.getLogger("main")
    cv2.setNumThreads(2)  # limita picos de CPU de OpenCV

    from app import captura
    captura.activar_dpi_awareness()  # antes de crear ventanas

    cfg = Config.cargar()
    log.debug("Configuración cargada: %s", cfg)

    if args.probar:
        return modo_prueba(args.probar, cfg)
    if args.estadisticas is not None:
        return modo_estadisticas(args.estadisticas)

    from app.gui import App
    App(cfg).ejecutar()
    return 0


if __name__ == "__main__":
    sys.exit(main())
