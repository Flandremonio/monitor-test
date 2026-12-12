"""
Interfaz gráfica (Tkinter). Solo muestra información y permite configurar:
no envía nada al juego y no le quita el foco a ninguna ventana.
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import sys
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import cv2
from PIL import Image, ImageTk

from . import captura, estadisticas
from .base_datos import BaseDatos
from .capturas import CARPETA_CAPTURAS, GuardadorCapturas, borrar_analizadas, resumen_carpeta
from .config import CARPETA_LOGS, CARPETA_PLANTILLAS, DETECTORES, Config
from .monitor import Estado, Instantanea, Monitor
from .notificaciones import Notificador
from .registrador import Registrador

log = logging.getLogger(__name__)

METODOS = ["auto", "wgc", "printwindow", "pantalla", "archivo"]
ANCHOS_ANALISIS = ["960", "1280", "1600", "1920", "2560", "3840"]
PREVIEW_MAX = (720, 405)

COLOR_ESTADO = {
    Estado.DETENIDO: "#777777",
    Estado.SIN_VENTANA: "#b36b00",
    Estado.ERROR: "#c62828",
    Estado.BUSCANDO: "#1565c0",
    Estado.SPOT_VISIBLE: "#b8860b",
    Estado.INTERACCION: "#2e7d32",
    Estado.AGOTADO: "#c62828",
}


class ColaLogHandler(logging.Handler):
    """Manda los registros a una cola; la GUI los lee desde su propio hilo."""

    def __init__(self, cola: queue.Queue):
        super().__init__(level=logging.INFO)
        self.cola = cola
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.cola.put_nowait((record.levelno, self.format(record)))
        except Exception:
            pass


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.root = tk.Tk()
        self.root.title("Monitor de pesca (solo lectura)")  # sin la palabra del juego: si no, WGC puede capturar esta ventana
        self.root.minsize(1100, 720)

        self.notificador = Notificador()
        self.registrador = self._crear_registrador()
        self.capturas = self._crear_guardador()
        self.monitor = Monitor(cfg, self.notificador, registrador=self.registrador, capturas=self.capturas)

        self.cola_logs: queue.Queue = queue.Queue()
        self._handler = ColaLogHandler(self.cola_logs)
        logging.getLogger().addHandler(self._handler)

        self._foto_preview = None
        self._cargando_detector = False

        self._construir()
        self._refrescar_ventanas()
        self._cargar_detector()

        self.root.protocol("WM_DELETE_WINDOW", self._al_cerrar)
        self.root.after(300, self._registrar_hwnd)
        self.root.after(100, self._sondear)

        if not captura.ES_WINDOWS:
            log.warning("No estás en Windows: solo funciona el método 'archivo' (capturas guardadas).")

    def _crear_registrador(self) -> Registrador | None:
        if not self.cfg.registrar_estadisticas:
            log.info("Registro de estadísticas desactivado en la configuración")
            return None
        try:
            return Registrador(BaseDatos(), self.cfg.frames_confirmacion)
        except Exception:
            log.exception("No se pudo abrir la base de datos; el monitor funciona igual, sin estadísticas")
            return None

    def _crear_guardador(self) -> GuardadorCapturas | None:
        try:
            reg = self.registrador.evento_externo if self.registrador else None
            return GuardadorCapturas(registrar_evento=reg)
        except Exception:
            log.exception("No se pudo preparar la carpeta de capturas; el monitor funciona igual")
            return None

    # ================================================================== construcción
    def _construir(self) -> None:
        r = self.root
        r.columnconfigure(1, weight=1)
        r.rowconfigure(1, weight=1)

        # ---------- barra superior: ventana y método
        top = ttk.Frame(r, padding=6)
        top.grid(row=0, column=0, columnspan=2, sticky="ew")
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="Ventana del juego:").grid(row=0, column=0, sticky="w")
        self.var_titulo = tk.StringVar(value=self.cfg.titulo_ventana)
        self.cb_titulo = ttk.Combobox(top, textvariable=self.var_titulo)
        self.cb_titulo.grid(row=0, column=1, sticky="ew", padx=4)
        self.cb_titulo.bind("<<ComboboxSelected>>", lambda e: self._aplicar())
        self.cb_titulo.bind("<Return>", lambda e: self._aplicar())
        self.cb_titulo.bind("<FocusOut>", lambda e: self._aplicar())
        ttk.Button(top, text="↻ Buscar ventanas", command=self._refrescar_ventanas).grid(row=0, column=2, padx=2)

        ttk.Label(top, text="Método de captura:").grid(row=0, column=3, padx=(12, 2))
        self.var_metodo = tk.StringVar(value=self.cfg.metodo_captura)
        cbm = ttk.Combobox(top, textvariable=self.var_metodo, values=METODOS, state="readonly", width=12)
        cbm.grid(row=0, column=4)
        cbm.bind("<<ComboboxSelected>>", lambda e: self._aplicar())

        self.btn_iniciar = ttk.Button(top, text="▶ Iniciar", command=self._alternar, width=14)
        self.btn_iniciar.grid(row=0, column=5, padx=(12, 0))

        ttk.Label(top, text="Capturas de prueba (método 'archivo'):").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.var_ruta = tk.StringVar(value=self.cfg.ruta_archivo_prueba)
        e = ttk.Entry(top, textvariable=self.var_ruta)
        e.grid(row=1, column=1, sticky="ew", padx=4, pady=(4, 0))
        e.bind("<FocusOut>", lambda ev: self._aplicar())
        ttk.Button(top, text="Elegir carpeta…", command=self._elegir_carpeta).grid(row=1, column=2, pady=(4, 0))

        # ---------- columna izquierda: estado + configuración
        izq = ttk.Frame(r, padding=(6, 0, 6, 6))
        izq.grid(row=1, column=0, sticky="ns")
        self._construir_estado(izq)
        self._construir_detector(izq)
        self._construir_general(izq)

        # ---------- columna derecha: vista previa + registro
        der = ttk.Frame(r, padding=(0, 0, 6, 6))
        der.grid(row=1, column=1, sticky="nsew")
        der.columnconfigure(0, weight=1)
        der.rowconfigure(1, weight=1)

        marco_prev = ttk.LabelFrame(der, text="Zona analizada (recuadros = detecciones / regiones)")
        marco_prev.grid(row=0, column=0, sticky="ew")
        self.lbl_preview = tk.Label(marco_prev, text="Sin imagen todavía", width=PREVIEW_MAX[0] // 7,
                                    height=PREVIEW_MAX[1] // 16, bg="#1e1e1e", fg="#cccccc")
        self.lbl_preview.pack(fill="both", expand=True, padx=4, pady=4)

        marco_log = ttk.LabelFrame(der, text="Registro de eventos")
        marco_log.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        self.txt_log = ScrolledText(marco_log, height=10, state="disabled", font=("Consolas", 9), wrap="word")
        self.txt_log.pack(fill="both", expand=True, padx=4, pady=4)
        self.txt_log.tag_config("warn", foreground="#b36b00")
        self.txt_log.tag_config("err", foreground="#c62828")
        self.txt_log.tag_config("aviso", foreground="#2e7d32", font=("Consolas", 9, "bold"))

    def _construir_estado(self, padre) -> None:
        f = ttk.LabelFrame(padre, text="Estado", padding=6)
        f.pack(fill="x")
        self.lbl_estado = tk.Label(f, text=Estado.DETENIDO.value, font=("Segoe UI", 13, "bold"),
                                   fg=COLOR_ESTADO[Estado.DETENIDO], anchor="w")
        self.lbl_estado.grid(row=0, column=0, columnspan=2, sticky="w")
        self.valores = {}
        filas = [("captura", "Captura:"), ("spot", "Icono de pesca:"), ("interaccion", "Tecla de interacción:"),
                 ("agotado", "Mensaje de agotado:"), ("ultima", "Última detección:"),
                 ("rend", "Rendimiento:"), ("detalle", "Detalle:"), ("stats", "Pesca de hoy:"),
                 ("capturas", "Capturas del juego:")]
        for i, (k, t) in enumerate(filas, start=1):
            ttk.Label(f, text=t).grid(row=i, column=0, sticky="nw")
            v = tk.Label(f, text="—", anchor="w", justify="left", wraplength=250)
            v.grid(row=i, column=1, sticky="w")
            self.valores[k] = v
        self.lbl_avisos = tk.Label(f, text="", fg="#b36b00", anchor="w", justify="left", wraplength=340)
        self.lbl_avisos.grid(row=len(filas) + 1, column=0, columnspan=2, sticky="w")

    def _construir_detector(self, padre) -> None:
        f = ttk.LabelFrame(padre, text="Detector", padding=6)
        f.pack(fill="x", pady=(6, 0))
        f.columnconfigure(1, weight=1)

        self.var_det = tk.StringVar(value=list(DETECTORES.values())[0])
        cb = ttk.Combobox(f, textvariable=self.var_det, values=list(DETECTORES.values()), state="readonly")
        cb.grid(row=0, column=0, columnspan=3, sticky="ew")
        cb.bind("<<ComboboxSelected>>", lambda e: self._cargar_detector())

        self.var_hab = tk.BooleanVar()
        ttk.Checkbutton(f, text="Habilitado", variable=self.var_hab, command=self._aplicar_detector) \
            .grid(row=1, column=0, sticky="w")
        self.var_modo = tk.StringVar()
        ttk.Label(f, text="Modo:").grid(row=1, column=1, sticky="e")
        cbm = ttk.Combobox(f, textvariable=self.var_modo, values=["gris", "bordes"], state="readonly", width=8)
        cbm.grid(row=1, column=2, sticky="w")
        cbm.bind("<<ComboboxSelected>>", lambda e: self._aplicar_detector())

        ttk.Label(f, text="Umbral de similitud\n(más bajo = más sensible):").grid(row=2, column=0, sticky="w")
        self.var_umbral = tk.DoubleVar()
        ttk.Scale(f, from_=0.40, to=0.99, variable=self.var_umbral,
                  command=lambda v: self._aplicar_detector()).grid(row=2, column=1, sticky="ew")
        self.lbl_umbral = ttk.Label(f, width=5)
        self.lbl_umbral.grid(row=2, column=2)

        self.var_emin, self.var_emax, self.var_eproc = tk.DoubleVar(), tk.DoubleVar(), tk.DoubleVar()
        for i, (txt, var, lo, hi) in enumerate([("Escala mínima:", self.var_emin, 0.3, 3.0),
                                                 ("Escala máxima:", self.var_emax, 0.3, 3.0),
                                                 ("Reducción al analizar:", self.var_eproc, 0.25, 1.0)], start=3):
            ttk.Label(f, text=txt).grid(row=i, column=0, sticky="w")
            sp = ttk.Spinbox(f, from_=lo, to=hi, increment=0.05, textvariable=var, width=6,
                             command=self._aplicar_detector)
            sp.grid(row=i, column=1, sticky="w")
            sp.bind("<FocusOut>", lambda e: self._aplicar_detector())
            sp.bind("<Return>", lambda e: self._aplicar_detector())

        self.lbl_roi = ttk.Label(f, text="Región: —")
        self.lbl_roi.grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))
        bf = ttk.Frame(f)
        bf.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(2, 0))
        ttk.Button(bf, text="Elegir región…", command=self._elegir_roi).pack(side="left")
        ttk.Button(bf, text="Toda la ventana", command=self._roi_completa).pack(side="left", padx=2)
        ttk.Button(bf, text="Crear plantilla…", command=self._crear_plantilla).pack(side="left")

    def _construir_general(self, padre) -> None:
        f = ttk.LabelFrame(padre, text="General", padding=6)
        f.pack(fill="x", pady=(6, 0))
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Intervalo de análisis:").grid(row=0, column=0, sticky="w")
        self.var_intervalo = tk.IntVar(value=self.cfg.intervalo_ms)
        ttk.Scale(f, from_=100, to=3000, variable=self.var_intervalo,
                  command=lambda v: self._aplicar()).grid(row=0, column=1, sticky="ew")
        self.lbl_intervalo = ttk.Label(f, width=8)
        self.lbl_intervalo.grid(row=0, column=2)

        ttk.Label(f, text="Frames para confirmar:").grid(row=1, column=0, sticky="w")
        self.var_conf = tk.IntVar(value=self.cfg.frames_confirmacion)
        sp = ttk.Spinbox(f, from_=1, to=10, textvariable=self.var_conf, width=5, command=self._aplicar)
        sp.grid(row=1, column=1, sticky="w")
        sp.bind("<FocusOut>", lambda e: self._aplicar())

        ttk.Label(f, text="Ancho máx. de análisis (px):").grid(row=2, column=0, sticky="w")
        self.var_ancho = tk.StringVar(value=str(self.cfg.ancho_maximo_analisis))
        cba = ttk.Combobox(f, textvariable=self.var_ancho, values=ANCHOS_ANALISIS, width=7)
        cba.grid(row=2, column=1, sticky="w")
        cba.bind("<<ComboboxSelected>>", lambda e: self._aplicar())
        cba.bind("<FocusOut>", lambda e: self._aplicar())

        self.checks = {}
        opciones = [("sonido", "Sonido"), ("notificacion_windows", "Notificación de Windows"),
                    ("parpadear_ventana", "Parpadear en la barra de tareas"),
                    ("avisar_spot_nuevo", "Avisar cuando aparece un spot"),
                    ("avisar_interaccion", "Avisar cuando aparece la tecla F"),
                    ("requerir_okay_para_agotado", "Confirmar 'agotado' con el botón Okay"),
                    ("guardar_capturas", "Guardar capturas para aprender el juego")]
        for i, (k, t) in enumerate(opciones):
            v = tk.BooleanVar(value=getattr(self.cfg, k))
            ttk.Checkbutton(f, text=t, variable=v, command=self._aplicar) \
                .grid(row=3 + i // 2, column=(i % 2) * 1, columnspan=1 + (i % 2), sticky="w")
            self.checks[k] = v

        bf = ttk.Frame(f)
        bf.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Button(bf, text="💾 Guardar configuración", command=self._guardar).pack(side="left")
        ttk.Button(bf, text="Plantillas", command=lambda: self._abrir(CARPETA_PLANTILLAS)).pack(side="left", padx=2)
        ttk.Button(bf, text="Logs", command=lambda: self._abrir(CARPETA_LOGS)).pack(side="left")
        bf2 = ttk.Frame(f)
        bf2.grid(row=11, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        ttk.Button(bf2, text="📷 Carpeta de capturas", command=lambda: self._abrir(CARPETA_CAPTURAS)).pack(side="left")
        ttk.Button(bf2, text="Borrar analizadas", command=self._borrar_analizadas).pack(side="left", padx=2)
        self._actualizar_etiquetas()

    # ================================================================== configuración
    def _det_actual(self) -> str:
        nombre_visible = self.var_det.get()
        for k, v in DETECTORES.items():
            if v == nombre_visible:
                return k
        return "spot"

    def _cargar_detector(self) -> None:
        self._cargando_detector = True
        d = self.cfg.detectores[self._det_actual()]
        self.var_hab.set(d.habilitado)
        self.var_modo.set(d.modo)
        self.var_umbral.set(d.umbral)
        self.var_emin.set(d.escala_min)
        self.var_emax.set(d.escala_max)
        self.var_eproc.set(d.escala_procesamiento)
        self._cargando_detector = False
        self._actualizar_etiquetas()

    def _aplicar_detector(self) -> None:
        if self._cargando_detector:
            return
        d = self.cfg.detectores[self._det_actual()]
        try:
            d.habilitado = bool(self.var_hab.get())
            d.modo = self.var_modo.get() or "gris"
            d.umbral = round(float(self.var_umbral.get()), 2)
            d.escala_min = min(max(float(self.var_emin.get()), 0.2), 4.0)
            d.escala_max = min(max(float(self.var_emax.get()), 0.2), 4.0)
            d.escala_procesamiento = min(max(float(self.var_eproc.get()), 0.2), 1.0)
        except (tk.TclError, ValueError):
            return  # valor a medio escribir en un spinbox
        self._actualizar_etiquetas()
        self.monitor.actualizar_config(self.cfg)

    def _aplicar(self) -> None:
        c = self.cfg
        c.titulo_ventana = self.var_titulo.get().strip() or "Eterspire"
        c.metodo_captura = self.var_metodo.get()
        c.ruta_archivo_prueba = self.var_ruta.get().strip()
        try:
            c.intervalo_ms = int(float(self.var_intervalo.get()))
            c.frames_confirmacion = max(1, int(self.var_conf.get()))
            c.ancho_maximo_analisis = max(320, int(self.var_ancho.get()))
        except (tk.TclError, ValueError):
            pass
        for k, v in self.checks.items():
            setattr(c, k, bool(v.get()))
        self._actualizar_etiquetas()
        self.monitor.actualizar_config(c)

    def _actualizar_etiquetas(self) -> None:
        d = self.cfg.detectores[self._det_actual()]
        self.lbl_umbral.config(text=f"{d.umbral:.2f}")
        x, y, w, h = d.roi
        self.lbl_roi.config(text=f"Región: x={x:.0%} y={y:.0%} ancho={w:.0%} alto={h:.0%}")
        if hasattr(self, "lbl_intervalo"):
            self.lbl_intervalo.config(text=f"{self.cfg.intervalo_ms} ms")

    def _guardar(self) -> None:
        self._aplicar()
        self.cfg.guardar()
        log.info("Configuración guardada")

    # ================================================================== acciones
    def _refrescar_ventanas(self) -> None:
        try:
            titulos = sorted({v.titulo for v in captura.listar_ventanas()}, key=str.lower)
        except Exception:
            log.exception("No se pudieron listar las ventanas")
            titulos = []
        self.cb_titulo["values"] = titulos

    def _elegir_carpeta(self) -> None:
        ruta = filedialog.askdirectory(title="Carpeta con capturas de prueba")
        if ruta:
            self.var_ruta.set(ruta)
            self._aplicar()

    def _alternar(self) -> None:
        if self.monitor.corriendo:
            self.monitor.detener()
            self.btn_iniciar.config(text="▶ Iniciar")
        else:
            self._aplicar()
            self.monitor.iniciar()
            self.btn_iniciar.config(text="■ Detener")

    def _frame_o_aviso(self):
        frame = self.monitor.ultimo_frame()
        if frame is None:
            messagebox.showinfo("Sin captura", "Iniciá el monitoreo para tener una captura sobre la cual elegir.")
        return frame

    @staticmethod
    def _seleccionar_rectangulo(frame, titulo: str):
        """Abre una ventana de OpenCV para marcar un rectángulo. Devuelve (x, y, w, h) en el frame o None."""
        h, w = frame.shape[:2]
        s = min(1.0, 1280 / w, 760 / h)
        vista = cv2.resize(frame, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else frame
        try:
            x, y, rw, rh = cv2.selectROI(titulo, vista, showCrosshair=True, fromCenter=False)
        finally:
            cv2.destroyWindow(titulo)
            cv2.waitKey(1)
        if rw <= 0 or rh <= 0:
            return None
        return int(x / s), int(y / s), int(rw / s), int(rh / s)

    def _elegir_roi(self) -> None:
        frame = self._frame_o_aviso()
        if frame is None:
            return
        rect = self._seleccionar_rectangulo(frame, "Region de interes - marca y ENTER (C cancela)")
        if not rect:
            return
        H, W = frame.shape[:2]
        x, y, w, h = rect
        self.cfg.detectores[self._det_actual()].roi = [round(x / W, 4), round(y / H, 4),
                                                        round(w / W, 4), round(h / H, 4)]
        self._actualizar_etiquetas()
        self.monitor.actualizar_config(self.cfg)
        log.info("Región de '%s' actualizada", self.var_det.get())

    def _roi_completa(self) -> None:
        self.cfg.detectores[self._det_actual()].roi = [0.0, 0.0, 1.0, 1.0]
        self._actualizar_etiquetas()
        self.monitor.actualizar_config(self.cfg)

    def _crear_plantilla(self) -> None:
        frame = self._frame_o_aviso()
        if frame is None:
            return
        rect = self._seleccionar_rectangulo(frame, "Recorta la plantilla ajustada al objeto y ENTER")
        if not rect:
            return
        x, y, w, h = rect
        if w < 8 or h < 8:
            messagebox.showwarning("Muy chica", "La plantilla tiene que medir al menos 8x8 píxeles.")
            return
        det = self._det_actual()
        carpeta = os.path.join(CARPETA_PLANTILLAS, det)
        os.makedirs(carpeta, exist_ok=True)
        ruta = os.path.join(carpeta, f"{det}_{datetime.now():%Y%m%d_%H%M%S}.png")
        if cv2.imwrite(ruta, frame[y:y + h, x:x + w]):
            log.info("Plantilla guardada: %s", ruta)
            self.monitor.solicitar_recarga_plantillas()
        else:
            log.error("No se pudo guardar la plantilla en %s", ruta)

    @staticmethod
    def _abrir(carpeta: str) -> None:
        os.makedirs(carpeta, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(carpeta)  # type: ignore[attr-defined]
        else:
            log.info("Carpeta: %s", carpeta)

    # ================================================================== actualización periódica
    def _sondear(self) -> None:
        try:
            inst = self.monitor.cola.get_nowait()
        except queue.Empty:
            inst = None
        if inst is not None:
            try:
                self._mostrar(inst)
            except Exception:
                log.exception("Error mostrando el estado")

        lineas = 0
        while lineas < 50:
            try:
                nivel, texto = self.cola_logs.get_nowait()
            except queue.Empty:
                break
            self._agregar_log(nivel, texto)
            lineas += 1
        self.root.after(100, self._sondear)

    def _agregar_log(self, nivel: int, texto: str) -> None:
        tag = "err" if nivel >= logging.ERROR else "warn" if nivel >= logging.WARNING else \
            "aviso" if "🔔" in texto else ""
        self.txt_log.config(state="normal")
        self.txt_log.insert("end", texto + "\n", tag)
        exceso = int(self.txt_log.index("end-1c").split(".")[0]) - 500
        if exceso > 0:
            self.txt_log.delete("1.0", f"{exceso + 1}.0")
        self.txt_log.see("end")
        self.txt_log.config(state="disabled")

    def _mostrar(self, inst: Instantanea) -> None:
        self.lbl_estado.config(text=inst.estado.value, fg=COLOR_ESTADO.get(inst.estado, "#000"))
        v = self.valores
        if inst.metodo:
            v["captura"].config(text=f"{inst.metodo} · {inst.tamano[0]}x{inst.tamano[1]}")
        elif inst.detalle and inst.estado in (Estado.SIN_VENTANA, Estado.ERROR):
            v["captura"].config(text=inst.detalle)
        res = inst.resultado
        if res is not None:
            if res.spots:
                v["spot"].config(text=f"SÍ · {len(res.spots)} (mejor {max(s.score for s in res.spots):.2f})",
                                 fg="#2e7d32")
            else:
                v["spot"].config(text="no", fg="#555")
            v["interaccion"].config(text=f"SÍ ({res.interaccion.score:.2f})" if res.interaccion else "no",
                                    fg="#2e7d32" if res.interaccion else "#555")
            if res.agotado_confirmado:
                v["agotado"].config(text="SÍ — buscá otro spot", fg="#c62828")
            elif res.agotado:
                v["agotado"].config(text="parecido, sin confirmar", fg="#b36b00")
            else:
                v["agotado"].config(text="no", fg="#555")
            v["rend"].config(text=f"captura {inst.ms_captura:.0f} ms · análisis "
                                  f"{'(sin cambios)' if res.reutilizado else f'{inst.ms_analisis:.0f} ms'}")
        v["ultima"].config(text=inst.ultima_deteccion.strftime("%H:%M:%S") if inst.ultima_deteccion else "—")
        v["detalle"].config(text=inst.detalle or "—")
        self.lbl_avisos.config(text="\n".join(inst.avisos))
        self._mostrar_estadisticas(inst.estadisticas)
        if self.capturas is not None:
            if not self.cfg.guardar_capturas:
                txt = "desactivadas"
            else:
                txt = f"{inst.capturas_sesion} en esta sesión ({inst.capturas_mb:.1f} MB)"
            self.valores["capturas"].config(text=txt)

        if inst.preview is not None:
            rgb = cv2.cvtColor(inst.preview, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(rgb)
            img.thumbnail(PREVIEW_MAX, Image.BILINEAR)
            self._foto_preview = ImageTk.PhotoImage(img)
            self.lbl_preview.config(image=self._foto_preview, text="", width=img.width, height=img.height)

        if inst.estado in (Estado.DETENIDO,) and not self.monitor.corriendo:
            self.btn_iniciar.config(text="▶ Iniciar")

    def _mostrar_estadisticas(self, est: dict | None) -> None:
        if not est:
            return
        c, d = est.get("contadores", {}), est.get("duraciones", {})
        agot = c.get("spots_agotados", {})
        dur = d.get("duracion_de_un_spot", {})
        bus = d.get("busqueda_de_spot_nuevo", {})
        por_hora = agot.get("por_hora")
        lineas = [
            f"{'● pescando ahora' if est.get('en_curso') else '○ sin actividad'} · "
            f"activo {estadisticas.formatear_duracion(est.get('tiempo_activo_s'))} "
            f"en {len(est.get('periodos', []))} período(s)",
            f"spots agotados: {agot.get('cantidad', 0)}"
            + (f" ({por_hora:.1f}/h)" if por_hora is not None else ""),
            f"un spot dura: {estadisticas.formatear_duracion(dur.get('promedio_s'))} · "
            f"buscar otro: {estadisticas.formatear_duracion(bus.get('promedio_s'))}",
        ]
        if est.get("estado") == "provisoria":
            lineas.append("(datos provisorios: la definición de 'pesca' todavía se está ajustando)")
        self.valores["stats"].config(text="\n".join(lineas))

    def _borrar_analizadas(self) -> None:
        try:
            n = borrar_analizadas()
            total, bytes_ = resumen_carpeta()
            log.info("Capturas analizadas borradas: %d. Quedan %d (%.1f MB) sin analizar.",
                     n, total, bytes_ / 1024 ** 2)
        except Exception:
            log.exception("No se pudieron borrar las capturas analizadas")

    # ================================================================== otros
    def _registrar_hwnd(self) -> None:
        if sys.platform != "win32":
            return
        try:
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT
            self.notificador.hwnd_propia = hwnd or None
        except Exception:
            log.debug("No se pudo obtener el HWND de la interfaz", exc_info=True)

    def _al_cerrar(self) -> None:
        try:
            if self.monitor.corriendo:
                self.monitor.detener()
            self._aplicar()
            self.cfg.guardar()
        finally:
            logging.getLogger().removeHandler(self._handler)
            self.root.destroy()

    def ejecutar(self) -> None:
        self.root.mainloop()
