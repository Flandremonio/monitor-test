# Monitor de pesca · Eterspire (solo lectura)

Programa para Windows que **mira** la ventana de Eterspire, aunque esté en otro monitor y
estés usando otra aplicación. Detecta el estado de la pesca y **te avisa**:

- 🎣 **Spot de pesca visible**: el icono del lugar de pesca aparece en pantalla.
- ⌨️ **Interacción disponible**: aparece el indicador de la tecla **F**.
- ❌ **Spot agotado**: aparece el cartel *"This fishing spot has ran out of fish"*. Te avisa con sonido,
  una notificación de Windows y parpadeo en la barra de tareas.

> **No envía teclas, clicks ni ninguna entrada al juego.** No inyecta código, no lee la memoria
> del proceso y no le cambia el foco a ninguna ventana. Solo lee los píxeles de la ventana, como
> haría un programa de grabación o de streaming.

---

## 1. Instalación

1. Instalá **Python 3.10 o más nuevo** desde https://www.python.org/downloads/
   (en el instalador marcá **"Add python.exe to PATH"**).
2. Descomprimí esta carpeta donde quieras, por ejemplo `C:\eterspire_monitor`.
3. Doble clic en **`instalar.bat`**, o desde una terminal en la carpeta:
   ```
   py -m pip install -r requirements.txt
   py -m pip install -r requirements-opcional.txt
   ```
   | Paquete | Para qué | ¿Obligatorio? |
   |---|---|---|
   | `opencv-python` | reconocimiento de imágenes | sí |
   | `numpy` | manejo de imágenes | sí |
   | `Pillow` | mostrar la captura en la interfaz | sí |
   | `mss` | método de captura "pantalla" | sí |
   | `windows-capture` | método de captura **WGC** (el mejor en segundo plano) | opcional |
   | `winotify` | notificaciones de Windows | opcional |

   Tkinter, que se usa para la interfaz, viene incluido con Python.

## 2. Ejecución

- Doble clic en **`iniciar.bat`**, o `py main.py`.
- Para probar sin el juego: `py main.py --probar capturas_prueba`. Analiza las imágenes de esa carpeta
  y guarda al lado de cada una `resultado_*.png` con lo detectado marcado.

## 3. Uso rápido

1. Abrí Eterspire en **ventana sin bordes** (o en ventana) y dejalo en el segundo monitor.
2. En el programa, en **Ventana del juego** escribí `Eterspire`, o tocá **↻ Buscar ventanas** y elegila.
3. Dejá el **Método de captura** en `auto` y tocá **▶ Iniciar**.
4. Mirá la vista previa: los recuadros muestran lo que se detecta.
   - Amarillo: spot de pesca. La cruz marca el más cercano al centro, donde está tu personaje.
   - Verde: tecla F.
   - Rojo: cartel de agotado.
   - Azul: botón Okay.
5. Si algo no se detecta o se detecta de más, seguí la sección de **calibración**.

### Calibración (recomendado la primera vez)
Las plantillas que vienen incluidas se recortaron de capturas de ejemplo. Para que funcione lo mejor
posible con **tu** resolución:

1. Con el monitoreo andando, elegí el detector en el desplegable **Detector**.
2. Tocá **Crear plantilla…** y marcá un rectángulo **ajustado** al objeto: el icono del spot, el
   cuadradito de la F, el texto "ran out of fish" o el botón Okay. ENTER guarda, C cancela.
3. Podés tener varias plantillas por detector, por ejemplo spots con otro icono. Se guardan en
   `plantillas/<detector>/`. Borrá las que no sirvan desde el botón **Plantillas**.
4. **Umbral de similitud**: si no detecta, bajalo de a poco (0.75 → 0.70). Si detecta cosas
   que no son, subilo.
5. **Elegir región…**: limitá dónde busca cada detector. Por ejemplo, el cartel de agotado solo en el
   centro. Es más rápido y da menos falsos positivos.
6. Tocá **💾 Guardar configuración**. También se guarda sola al cerrar, en `config.json`.

---

## 3b. Estadísticas (base de datos local)

Desde la versión 0.2 el monitor **registra lo que pasa** en una base de datos local
(`datos/eterspire.db`, SQLite, sin instalar nada) y muestra en la interfaz un resumen de la
**pesca de hoy**: tiempo activo, spots agotados (y por hora), cuánto dura un spot y cuánto
tardás en encontrar el siguiente.

- **Por períodos de actividad:** el contador arranca con la primera señal de pesca y se corta
  tras **2 minutos** sin señales. El período termina en la última señal (la espera no se suma).
  Todo lo "por hora" se divide por el tiempo realmente pescando.
- **Tus datos están protegidos:**
  - viven en `datos/`, que las actualizaciones no tocan y que no se sube a GitHub;
  - los eventos son inmutables (la base rechaza modificarlos o borrarlos);
  - las actualizaciones del esquema solo agregan, y antes de cada una se hace un respaldo
    automático en `datos/respaldos/` (además de uno diario).
  - **Al actualizar la herramienta, copiá los archivos nuevos encima pero nunca borres la carpeta `datos/`.**
- **Definición de "pesca":** está en `definiciones/actividades.json` y es **provisoria**: se va
  ajustando con lo que aprendamos del juego. Como las estadísticas se calculan desde los
  eventos crudos, al cambiar la definición se recalcula todo el historial.
- Resumen por consola: `py main.py --estadisticas` (hoy) o `py main.py --estadisticas 7` (7 días).
- Para desactivar el registro: `"registrar_estadisticas": false` en `config.json`.
- Pruebas automáticas: `py -m unittest discover -s tests -v`

## 3c. Capturas para aprender el juego

Mientras el monitoreo está activo, la herramienta guarda **capturas de la ventana del juego** (nunca
del resto del escritorio) en `datos/capturas/AAAA-MM-DD/`, para que Claude aprenda cómo es el juego:
NPCs, lugares, misiones, menús e interfaz. Lo aprendido queda en `docs/JUEGO.md`.

- **Solo cuando cambia la escena** (se abre un menú, el mapa, cambiás de zona), con un mínimo de
  10 segundos entre capturas. Si la pantalla está quieta, no guarda nada.
- Descarta escenas casi iguales a alguna de las últimas 30 guardadas.
- Tope de **5 GB por sesión** (`capturas_limite_gb` en `config.json`). Cada captura pesa ~150–250 KB.
- **Después del análisis** Claude anota las capturas en `datos/capturas/analizadas.txt` y la
  herramienta las borra al abrirse (o con el botón **Borrar analizadas**). Solo borra archivos de esa carpeta.
- Se puede apagar con la casilla **"Guardar capturas para aprender el juego"**.
- Ajustes en `config.json`: `capturas_intervalo_min_s`, `capturas_umbral_cambio` (más bajo = más
  capturas), `capturas_calidad_jpg`.

## 4. Arquitectura

```
main.py                  arranque, logging, DPI, modo --probar
app/
  config.py              configuración (dataclasses) <-> config.json
  captura.py             CAPTURA: buscar ventana + métodos wgc / printwindow / pantalla / archivo
  vision.py              PROCESAMIENTO VISUAL: template matching multiescala, ROI, NMS, dibujo
  monitor.py             hilo de trabajo + máquina de estados + diagnóstico
  notificaciones.py      sonido, notificación de Windows, parpadeo en la barra de tareas
  gui.py                 INTERFAZ (Tkinter)
  base_datos.py          DATOS: SQLite, migraciones aditivas, respaldos, eventos inmutables
  registrador.py         convierte detecciones en eventos (aparece/desaparece) y los guarda
  estadisticas.py        períodos de actividad y métricas, calculadas desde los eventos
  capturas.py            capturas por cambio de escena + borrado de las ya analizadas
  version.py             versión de la herramienta
definiciones/
  actividades.json       qué cuenta como cada actividad (señales, corte de inactividad, métricas)
datos/                   (se crea sola) eterspire.db + respaldos/  ← TUS DATOS, no borrar
docs/                    PLAN.md (hoja de ruta), JUEGO.md (lo que aprendemos del juego)
tests/                   pruebas automáticas
plantillas/
  spot/  interaccion/  agotado/  okay/      imágenes de referencia (PNG)
capturas_prueba/         capturas de ejemplo para el método "archivo" y --probar
logs/monitor.log         registro de diagnóstico (rota a 1 MB, guarda 3 archivos)
```

Flujo: **[captura] → [visión] → [monitor / estados] → cola → [interfaz] + [notificaciones]**

- El **hilo de monitoreo** captura cada *N* ms, analiza y publica una "instantánea" en una cola de
  tamaño 1. La interfaz la lee cada 100 ms y nunca se bloquea.
- **Máquina de estados**: `Sin ventana` · `Buscando spot` · `Spot visible` · `Interacción (F)` · `Agotado`.
  Un cambio de estado se confirma solo si se repite en *N* frames seguidos (opción "Frames para
  confirmar"). Así se evitan avisos por un frame aislado.
- **Cómo distingue el cartel de agotado de otros carteles**: tiene que coincidir el **texto** "ran out of
  fish". Además, si está activada la opción, tiene que haber un **botón Okay debajo y alineado** con ese texto.

### Tecnologías y por qué
| Tecnología | Uso | Motivo |
|---|---|---|
| Python 3.10+ | todo | pedido; rápido de modificar |
| OpenCV `matchTemplate` (`TM_CCOEFF_NORMED`) | detección | robusto a brillo/contraste; rápido; sin entrenamiento |
| Búsqueda multiescala gruesa → fina + "escala aprendida" | tolerar resolución/zoom | después de la primera detección prueba solo 3 escalas: mucho menos CPU |
| Modo "bordes" (Canny) opcional | iluminación muy cambiante | compara contornos en vez de tonos |
| ctypes + Win32 (EnumWindows, PrintWindow, DWM) | buscar/capturar ventana | sin pywin32, sin dependencias extra |
| windows-capture (WGC) | captura moderna | la API oficial de Windows para capturar ventanas tapadas |
| mss | captura de zona de pantalla | la más compatible cuando la ventana está a la vista |
| Tkinter + Pillow | interfaz | viene con Python, liviano |
| logging + RotatingFileHandler | diagnóstico | errores con traceback en `logs/monitor.log` |

### Consumo de CPU
- Intervalo configurable. Por defecto analiza 2 veces por segundo.
- Cada detector reduce la imagen antes de analizar ("Reducción al analizar", por defecto 0.5)
  y busca solo dentro de su región de interés.
- Si la ventana es más ancha que "Ancho máx. de análisis", se achica primero.
- Si el frame casi no cambió, reutiliza el resultado anterior.
- Una vez que encontró algo, recuerda la escala y prueba solo esa.
- OpenCV limitado a 2 hilos (`cv2.setNumThreads(2)`).
- En la interfaz, "Rendimiento" muestra cuántos ms tarda cada ciclo. Si notás mucho uso de CPU, subí el
  intervalo, achicá las regiones o bajá "Reducción al analizar" a 0.4.

---

## 5. Captura en segundo plano: APIs de Windows y limitaciones

### Métodos disponibles
| Método | API | Ventana tapada | Requisitos / notas |
|---|---|---|---|
| **wgc** | Windows.Graphics.Capture | ✅ sí | Windows 10 1903+. En **Windows 10 dibuja un borde amarillo** alrededor de la ventana capturada; en Windows 11 el programa intenta desactivarlo. Solo manda frames cuando la imagen cambia (en un juego, siempre). |
| **printwindow** | `PrintWindow(hwnd, PW_CLIENTONLY \| PW_RENDERFULLCONTENT)` | ✅ casi siempre | Windows 8.1+. En algunos juegos DirectX devuelve **negro**, y en otros puede causar micro-tirones porque fuerza un redibujado. |
| **pantalla** | copia del escritorio (mss / BitBlt) | ❌ captura lo que esté arriba | La más compatible. Sirve si el juego está **visible** en el segundo monitor. El programa avisa si detecta la ventana tapada. |
| **archivo** | — | — | Imágenes de disco, para probar y calibrar. |

En modo `auto` prueba en orden **WGC → PrintWindow → pantalla**, y descarta un método si da error o devuelve una imagen negra.

### Según el modo de pantalla del juego
| Modo de Eterspire | pantalla | printwindow | wgc | Comentario |
|---|---|---|---|---|
| **Ventana** | ✅ si está visible | ✅ | ✅ | Funciona todo. Se recorta la barra de título automáticamente. |
| **Ventana sin bordes** | ✅ si está visible | ✅ | ✅ | **Recomendado.** |
| **Pantalla completa exclusiva** | ⚠️ | ❌ | ❌ | Al hacer clic en el otro monitor, el juego suele **minimizarse** o perder la imagen. Además, la captura de ventana no ve la cadena de dibujo exclusiva. No recomendado. |
| **Minimizado** | ❌ | ❌ | ❌ | Windows **no dibuja** ventanas minimizadas. No hay imagen que capturar con ningún método. |

### Otras limitaciones a tener en cuenta
- **El juego puede pausarse en segundo plano.** Muchos juegos Unity bajan los FPS o se pausan cuando
  pierden el foco ("Run in background"). Eso depende del juego, no de la captura. Si la vista previa
  se congela cuando hacés clic en otra ventana, es eso.
- **Escalado DPI (125 % / 150 %)**: el programa se declara *Per-Monitor DPI Aware* para trabajar en píxeles
  reales. Si mezclás monitores con distinto escalado, puede cambiar el tamaño aparente. Las escalas
  múltiples y la calibración lo compensan.
- **HDR** puede alterar los colores capturados. Si detecta mal con HDR activado, recreá las plantillas
  con HDR activado o desactivalo.
- Las ventanas con **protección de contenido** (`SetWindowDisplayAffinity`) salen negras. No es el caso
  habitual de un juego, pero existe.
- Varias ventanas con el mismo título: se usa la primera con coincidencia exacta y, si no hay, la
  primera que contenga el texto.

---

## 6. Problemas frecuentes
| Síntoma | Qué hacer |
|---|---|
| "No encontré ninguna ventana…" | Tocá **↻ Buscar ventanas** y elegí el título exacto del juego. |
| "La ventana está minimizada" | Restaurala. Puede quedar detrás de otras ventanas, pero no minimizada. |
| Captura negra | Cambiá el método (printwindow ↔ wgc) o pasá el juego a ventana sin bordes. |
| Detecta cosas que no son | Subí el umbral, limitá la región o recreá la plantilla más ajustada. |
| No detecta nada | Bajá el umbral, ampliá el rango de escalas o creá una plantilla nueva desde tu captura. |
| Avisos repetidos | Subí "Frames para confirmar" o el `cooldown_notificacion_s` en `config.json`. |
| Error raro | Mirá `logs/monitor.log`: ahí está el detalle técnico con el traceback. |

## 7. Configuración avanzada (`config.json`)
Se crea solo la primera vez. Campos principales:
- `titulo_ventana`, `metodo_captura`, `intervalo_ms`, `frames_confirmacion`
- `ancho_maximo_analisis`: la "resolución" de análisis
- `cooldown_notificacion_s`: segundos mínimos entre dos avisos iguales
- `detectores.<nombre>`:
  - `umbral`, `roi` [x, y, ancho, alto] en fracciones de 0 a 1
  - `escala_min`, `escala_max`, `pasos_escala`
  - `escala_procesamiento`, `modo` ("gris" o "bordes"), `max_resultados`
