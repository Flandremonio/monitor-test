# Plan del proyecto

Herramienta de **asistencia personal para Eterspire**: solo lee la pantalla (no envía
teclas ni clicks al juego). Avisos, estadísticas y registro de lo que aprendemos del juego.

## Hecho
- **v0.1 Monitor:** captura en segundo plano (WGC / PrintWindow / pantalla), detección de
  spot, tecla F y cartel de agotado, estados, avisos, interfaz y logs.
- **v0.2 Etapa 1 — Base de datos y estadísticas:** SQLite basada en eventos, eventos
  inmutables, migraciones solo aditivas, respaldos automáticos, períodos de actividad
  (corte a los 2 min, termina en la última señal), definiciones de actividad en JSON
  recalculables, resumen de la pesca de hoy en la interfaz, `--estadisticas`, pruebas.

- **v0.3 Capturas para aprender:** captura por cambio de escena (mín. 10 s), descarte de
  repetidas, tope 5 GB/sesión, borrado de analizadas vía `datos/capturas/analizadas.txt`.
- Corrección: el monitor podía capturarse a sí mismo (título con "Eterspire").

## Pendiente
1. **Probar en la PC real** con el juego abierto (captura real, CPU, detección).
2. **Etapa 2 — Interfaz de estadísticas:** widget flotante siempre visible (sin robar foco,
   con minigráfica) y panel completo con gráficos (spots por hora, duración de spots, mapa de
   calor de posiciones, comparación entre días, rachas). CustomTkinter + matplotlib.
3. **Análisis de capturas:** por tandas → `docs/JUEGO.md`; una captura de referencia por
   pantalla nueva en `docs/referencias/`.
4. **Arranque automático:** con Windows, en segundo plano; empieza solo al abrir Eterspire y
   se detiene al cerrarlo. Prioridad baja para no generar lag.
5. **Reglas de notificación configurables:** por evento, por tiempo, por umbral; cooldown,
   horarios de silencio, prioridad y canal (sonido, voz, Windows, celular).

## Ideas para más adelante
Avisos por voz y sonido por evento · aviso de inventario lleno · flecha hacia el spot nuevo ·
notificación al celular · temporizador de estudio tipo pomodoro · captura de diálogos (lore).

## Reglas
- Nunca enviar entradas al juego ni implementar evasión de anticheat.
- No borrar ni simplificar lo que funciona; migraciones solo aditivas; no tocar `datos/`.
- No afirmar que algo funciona sin probarlo.
