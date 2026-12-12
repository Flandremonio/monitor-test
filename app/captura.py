"""
Captura de la ventana del juego.

Métodos disponibles (todos solo LEEN píxeles: no envían teclas ni clicks,
no inyectan nada en el proceso del juego y no le cambian el foco):

  - "wgc"          Windows Graphics Capture (Win10 1903+). Captura la ventana aunque
                   esté tapada por otras. Requiere el paquete opcional `windows-capture`.
  - "printwindow"  Win32 PrintWindow con PW_RENDERFULLCONTENT (Win 8.1+). Funciona con
                   la ventana tapada en la mayoría de juegos DirectX en ventana/sin bordes.
  - "pantalla"     Copia la porción del monitor donde está la ventana (mss). Es la más
                   compatible, pero si otra ventana la tapa, captura lo que tape.
  - "archivo"      Lee imágenes de disco (para probar y calibrar sin el juego abierto).

Limitaciones comunes: si la ventana está MINIMIZADA, Windows no la dibuja y ningún
método obtiene imagen. En pantalla completa EXCLUSIVA, al cambiar de ventana el juego
suele minimizarse.
"""
from __future__ import annotations

import ctypes
import glob
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

log = logging.getLogger(__name__)

ES_WINDOWS = sys.platform == "win32"


class ErrorCaptura(Exception):
    """Fallo genérico al capturar (se reintenta)."""


class VentanaNoDisponible(ErrorCaptura):
    """La ventana no existe o está minimizada."""


# =====================================================================
#  Win32 por ctypes (sin pywin32)
# =====================================================================
if ES_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:  # pragma: no cover
        dwmapi = None

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int

    PW_CLIENTONLY = 0x1
    PW_RENDERFULLCONTENT = 0x2
    GA_ROOT = 2
    DWMWA_EXTENDED_FRAME_BOUNDS = 9


def activar_dpi_awareness() -> None:
    """Hace que Windows nos dé coordenadas en píxeles reales (sin escalado 125%/150%).
    Hay que llamarlo ANTES de crear cualquier ventana."""
    if not ES_WINDOWS:
        return
    try:  # Windows 10 1703+: Per-Monitor v2
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            log.debug("DPI awareness: per-monitor v2")
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        log.debug("DPI awareness: per-monitor")
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        log.debug("DPI awareness: system")
    except (AttributeError, OSError):
        log.warning("No se pudo activar DPI awareness; las coordenadas pueden estar escaladas")


# =====================================================================
#  Búsqueda de ventana
# =====================================================================
@dataclass
class InfoVentana:
    hwnd: int
    titulo: str


def _titulo(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def listar_ventanas() -> list[InfoVentana]:
    """Ventanas visibles con título, excluyendo las de este mismo programa."""
    if not ES_WINDOWS:
        return []
    propio_pid = os.getpid()
    ventanas: list[InfoVentana] = []

    @WNDENUMPROC
    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            t = _titulo(hwnd)
            if not t:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != propio_pid:
                ventanas.append(InfoVentana(int(hwnd), t))
        except Exception:  # nunca cortar la enumeración por una ventana rara
            pass
        return True

    user32.EnumWindows(_cb, 0)
    return ventanas


def buscar_ventana(titulo: str) -> InfoVentana | None:
    """Primero coincidencia exacta (sin mayúsculas), después 'contiene'."""
    titulo_l = titulo.strip().lower()
    if not titulo_l:
        return None
    ventanas = listar_ventanas()
    for v in ventanas:
        if v.titulo.lower() == titulo_l:
            return v
    for v in ventanas:
        if titulo_l in v.titulo.lower():
            return v
    return None


def _verificar_ventana(hwnd: int) -> None:
    if not user32.IsWindow(hwnd):
        raise VentanaNoDisponible("La ventana del juego se cerró")
    if user32.IsIconic(hwnd):
        raise VentanaNoDisponible("La ventana está minimizada (Windows no la dibuja). Restaurala.")


def rect_cliente_en_pantalla(hwnd: int) -> tuple[int, int, int, int]:
    """(x, y, ancho, alto) del área de juego (sin bordes ni barra de título) en coordenadas de pantalla."""
    r = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        raise ErrorCaptura(f"GetClientRect falló (error {ctypes.get_last_error()})")
    p = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, r.right - r.left, r.bottom - r.top


def _limites_visibles_ventana(hwnd: int) -> tuple[int, int, int, int]:
    """Rectángulo visible de la ventana (sin la sombra invisible de Win10/11)."""
    r = wintypes.RECT()
    if dwmapi is not None:
        try:
            if dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS,
                                            ctypes.byref(r), ctypes.sizeof(r)) == 0:
                return r.left, r.top, r.right, r.bottom
        except OSError:
            pass
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def porcentaje_tapado(hwnd: int) -> float:
    """Estimación de qué fracción del área de juego está tapada por otras ventanas
    (relevante sólo para el método 'pantalla'). Prueba una grilla de 5x5 puntos."""
    if not ES_WINDOWS:
        return 0.0
    x, y, w, h = rect_cliente_en_pantalla(hwnd)
    if w <= 0 or h <= 0:
        return 1.0
    tapados = total = 0
    for fy in (0.1, 0.3, 0.5, 0.7, 0.9):
        for fx in (0.1, 0.3, 0.5, 0.7, 0.9):
            total += 1
            pt = wintypes.POINT(int(x + w * fx), int(y + h * fy))
            otra = user32.WindowFromPoint(pt)
            raiz = user32.GetAncestor(otra, GA_ROOT) if otra else None
            if not raiz or int(raiz) != int(hwnd):
                tapados += 1
    return tapados / total


# =====================================================================
#  Capturadores
# =====================================================================
class Capturador:
    nombre = "base"

    def capturar(self) -> np.ndarray:  # imagen BGR uint8
        raise NotImplementedError

    def cerrar(self) -> None:
        pass

    def descripcion(self) -> str:
        return self.nombre


class CapturaPrintWindow(Capturador):
    nombre = "printwindow"

    def __init__(self, ventana: InfoVentana):
        if not ES_WINDOWS:
            raise ErrorCaptura("PrintWindow sólo existe en Windows")
        self.ventana = ventana

    def capturar(self) -> np.ndarray:
        hwnd = self.ventana.hwnd
        _verificar_ventana(hwnd)
        r = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(r))
        w, h = r.right - r.left, r.bottom - r.top
        if w <= 0 or h <= 0:
            raise ErrorCaptura("La ventana tiene tamaño 0")

        hdc_ventana = user32.GetDC(hwnd)
        if not hdc_ventana:
            raise ErrorCaptura("GetDC falló")
        hdc_mem = gdi32.CreateCompatibleDC(hdc_ventana)
        bmp = gdi32.CreateCompatibleBitmap(hdc_ventana, w, h)
        try:
            if not hdc_mem or not bmp:
                raise ErrorCaptura("No se pudo crear el bitmap de captura")
            viejo = gdi32.SelectObject(hdc_mem, bmp)
            ok = user32.PrintWindow(hwnd, hdc_mem, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
            gdi32.SelectObject(hdc_mem, viejo)  # GetDIBits pide el bitmap des-seleccionado
            if not ok:
                raise ErrorCaptura(f"PrintWindow devolvió error ({ctypes.get_last_error()})")

            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # negativo = filas de arriba hacia abajo
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            buf = np.empty((h, w, 4), dtype=np.uint8)
            filas = gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf.ctypes.data_as(ctypes.c_void_p),
                                    ctypes.byref(bmi), 0)
            if filas != h:
                raise ErrorCaptura("GetDIBits no devolvió la imagen completa")
            return cv2.cvtColor(buf, cv2.COLOR_BGRA2BGR)
        finally:
            if bmp:
                gdi32.DeleteObject(bmp)
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(hwnd, hdc_ventana)


class CapturaPantalla(Capturador):
    """Copia la zona de la pantalla donde está la ventana. Debe crearse en el hilo que la usa."""
    nombre = "pantalla"

    def __init__(self, ventana: InfoVentana):
        import mss  # import diferido: sólo si se usa
        self.ventana = ventana
        self._sct = mss.mss()
        self._ultimo_chequeo_tapado = 0.0
        self.fraccion_tapada = 0.0

    def capturar(self) -> np.ndarray:
        hwnd = self.ventana.hwnd
        _verificar_ventana(hwnd)
        x, y, w, h = rect_cliente_en_pantalla(hwnd)
        if w <= 0 or h <= 0:
            raise ErrorCaptura("La ventana tiene tamaño 0")
        if time.time() - self._ultimo_chequeo_tapado > 2.0:
            self.fraccion_tapada = porcentaje_tapado(hwnd)
            self._ultimo_chequeo_tapado = time.time()
        img = np.asarray(self._sct.grab({"left": x, "top": y, "width": w, "height": h}))
        return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)

    def cerrar(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass


def _frame_wgc_a_numpy(frame) -> np.ndarray | None:
    """Convierte el frame de windows-capture a BGR. Tolera diferencias entre versiones."""
    arr = None
    for attr in ("frame_buffer", "to_numpy", "convert_to_bgr"):
        if hasattr(frame, attr):
            v = getattr(frame, attr)
            arr = v() if callable(v) else v
            if arr is not None:
                break
    if arr is None:
        return None
    arr = np.asarray(arr)
    if arr.ndim == 3 and arr.shape[2] == 4:
        return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
    return arr.copy()


class CapturaWGC(Capturador):
    """Windows Graphics Capture mediante el paquete opcional `windows-capture`.

    Corre su propio hilo que recibe frames cuando el contenido cambia;
    capturar() devuelve el último frame recibido, recortado al área de juego."""
    nombre = "wgc"

    def __init__(self, ventana: InfoVentana, timeout_primer_frame: float = 3.0):
        if not ES_WINDOWS:
            raise ErrorCaptura("WGC sólo existe en Windows")
        try:
            from windows_capture import WindowsCapture  # noqa: F401
        except ImportError as e:
            raise ErrorCaptura("Falta el paquete opcional 'windows-capture' (pip install windows-capture)") from e

        self.ventana = ventana
        self._lock = threading.Lock()
        self._ultimo: np.ndarray | None = None
        self._t_ultimo = 0.0
        self._parar = False
        self._error: Exception | None = None
        self._cerrada = False
        self._timeout = timeout_primer_frame
        self._hilo = threading.Thread(target=self._correr, name="WGC", daemon=True)
        self._hilo.start()

    def _crear_sesion(self, sin_borde: bool):
        import inspect

        from windows_capture import WindowsCapture
        kwargs = dict(cursor_capture=False, draw_border=False if sin_borde else None, monitor_index=None)
        try:
            parametros = inspect.signature(WindowsCapture.__init__).parameters
        except (TypeError, ValueError):
            parametros = {}
        if "window_hwnd" in parametros:          # identificar la ventana exacta por su handle
            kwargs["window_hwnd"] = self.ventana.hwnd
        else:                                    # versiones que solo aceptan el título
            kwargs["window_name"] = self.ventana.titulo
        cap = WindowsCapture(**kwargs)

        @cap.event
        def on_frame_arrived(frame, capture_control):
            if self._parar:
                capture_control.stop()
                return
            try:
                img = _frame_wgc_a_numpy(frame)
            except Exception as e:  # pragma: no cover
                log.debug("Frame WGC ilegible: %s", e)
                return
            if img is not None:
                with self._lock:
                    self._ultimo = img
                    self._t_ultimo = time.time()

        @cap.event
        def on_closed():
            self._cerrada = True
            log.info("Sesión WGC cerrada")

        return cap

    def _correr(self):
        # Primero intenta sin el borde amarillo (Windows 11); si no se puede, con borde.
        for sin_borde in (True, False):
            try:
                self._crear_sesion(sin_borde).start()  # bloquea hasta que se detiene
                return
            except Exception as e:
                self._error = e
                if self._parar:
                    return
                log.debug("WGC (sin_borde=%s) falló: %s", sin_borde, e)

    def capturar(self) -> np.ndarray:
        _verificar_ventana(self.ventana.hwnd)
        limite = time.time() + self._timeout
        while True:
            with self._lock:
                img = self._ultimo
            if img is not None:
                break
            if self._cerrada or not self._hilo.is_alive() or time.time() > limite:
                raise ErrorCaptura(f"WGC no entregó imágenes ({self._error or 'sin frames'})")
            time.sleep(0.05)

        # Verificación: el frame tiene que tener el tamaño de NUESTRA ventana. Si WGC eligió
        # otra ventana con un título parecido, se descarta y 'auto' pasa al método siguiente.
        wl, wt, wr, wb = _limites_visibles_ventana(self.ventana.hwnd)
        ancho_esp, alto_esp = wr - wl, wb - wt
        if ancho_esp > 0 and alto_esp > 0 and (abs(img.shape[1] - ancho_esp) > 24 or abs(img.shape[0] - alto_esp) > 24):
            raise ErrorCaptura(f"WGC está capturando otra ventana ({img.shape[1]}x{img.shape[0]} en vez de "
                               f"{ancho_esp}x{alto_esp}); se descarta")

        # WGC captura la ventana entera: recortamos al área de juego
        try:
            cx, cy, cw, ch = rect_cliente_en_pantalla(self.ventana.hwnd)
            ox, oy = max(0, cx - wl), max(0, cy - wt)
            recorte = img[oy:oy + ch, ox:ox + cw]
            if recorte.size:
                img = recorte
        except ErrorCaptura:
            pass
        return img.copy()

    def antiguedad_frame(self) -> float:
        with self._lock:
            return time.time() - self._t_ultimo if self._t_ultimo else float("inf")

    def cerrar(self) -> None:
        self._parar = True


class CapturaArchivo(Capturador):
    """Lee una imagen o recorre las imágenes de una carpeta (una nueva cada `segundos_por_imagen`)."""
    nombre = "archivo"

    def __init__(self, ruta: str, segundos_por_imagen: float = 3.0):
        if os.path.isdir(ruta):
            exts = ("*.png", "*.jpg", "*.jpeg", "*.bmp")
            self.archivos = sorted(f for e in exts for f in glob.glob(os.path.join(ruta, e)))
        else:
            self.archivos = [ruta] if os.path.exists(ruta) else []
        if not self.archivos:
            raise ErrorCaptura(f"No hay imágenes en '{ruta}'")
        self._seg = segundos_por_imagen
        self._t0 = time.time()
        self._cache: dict[str, np.ndarray] = {}
        self.actual = ""

    def capturar(self) -> np.ndarray:
        i = int((time.time() - self._t0) / self._seg) % len(self.archivos)
        ruta = self.archivos[i]
        self.actual = os.path.basename(ruta)
        if ruta not in self._cache:
            img = cv2.imread(ruta, cv2.IMREAD_COLOR)
            if img is None:
                raise ErrorCaptura(f"No se pudo leer {ruta}")
            self._cache[ruta] = img
        return self._cache[ruta].copy()

    def descripcion(self) -> str:
        return f"archivo ({self.actual})"


def _parece_negra(img: np.ndarray) -> bool:
    return img is None or img.size == 0 or int(img.max()) < 8


def crear_capturador(metodo: str, titulo: str, ruta_archivo: str = "") -> tuple[Capturador, InfoVentana | None]:
    """Crea el capturador pedido. En modo 'auto' prueba WGC -> PrintWindow -> pantalla
    y descarta los que devuelvan imagen negra."""
    if metodo == "archivo":
        return CapturaArchivo(ruta_archivo), None

    if not ES_WINDOWS:
        raise ErrorCaptura("La captura de ventanas sólo funciona en Windows (usá el método 'archivo' para probar)")

    ventana = buscar_ventana(titulo)
    if ventana is None:
        raise VentanaNoDisponible(f"No encontré ninguna ventana con '{titulo}' en el título")
    _verificar_ventana(ventana.hwnd)

    clases = {"wgc": CapturaWGC, "printwindow": CapturaPrintWindow, "pantalla": CapturaPantalla}
    orden = ["wgc", "printwindow", "pantalla"] if metodo == "auto" else [metodo]
    errores = []
    for m in orden:
        if m not in clases:
            raise ErrorCaptura(f"Método de captura desconocido: {m}")
        cap = None
        try:
            cap = clases[m](ventana)
            img = cap.capturar()
            if _parece_negra(img):
                raise ErrorCaptura("devolvió una imagen negra")
            log.info("Capturando '%s' con el método %s (%dx%d)", ventana.titulo, m, img.shape[1], img.shape[0])
            return cap, ventana
        except VentanaNoDisponible:
            if cap:
                cap.cerrar()
            raise
        except Exception as e:
            errores.append(f"{m}: {e}")
            log.info("Método %s no disponible: %s", m, e)
            if cap:
                cap.cerrar()
    raise ErrorCaptura("Ningún método de captura funcionó -> " + " | ".join(errores))
