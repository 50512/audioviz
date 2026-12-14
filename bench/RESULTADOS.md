# Registro de rendimiento

Todas las mediciones con `bench/bench.py` (ver su docstring), en la misma máquina:

- CPU: AMD Ryzen 5 5600H (Cezanne), 12 hilos · Python 3.14.10 · numpy 2.5.1 ·
  pygame-ce 2.5.7 (SDL 2.32.10)
- Headless (SDL dummy), `--source tone --no-config --fps 60`, vista por defecto
  (disco girando + carátula + barras + círculo + HUD + atajos), sin D-Bus/MPRIS.
- **CPU**: % de un núcleo (user+sys / pared), 3 corridas de 20 s, se toma la
  mediana. Incluye el arranque (~1 s de los 20).
- **spectra**: µs por llamada a `analysis.spectra` (4800 muestras × 2 canales),
  mejor de 5 × 2000 llamadas.

Ojo: sin ventana real no se mide la composición ni el envío a pantalla, así que
los valores absolutos son menores que el ~85 % visto en la laptop con ventana.
Sirven para comparar versiones entre sí.

| Fecha | Estado | CPU corridas (%) | CPU mediana (%) | spectra (µs) | Notas |
|---|---|---|---|---|---|
| 2026-12-13 | Base (commit `0e16358`, sin cambios) | 23.0 / 22.8 / 22.7 | **22.8** | 239.5 | Línea base |
| 2026-12-13 | + 2.2 caché de HUD y atajos | 22.7 / 22.8 / 22.8 | **22.8** | 240.5 | Sin diferencia medible en headless |
| 2026-12-13 | + 2.3 ventana de Hann en caché | 22.4 / 22.3 / 22.3 | **22.3** | 186.1 | spectra −22 %; CPU total −0,5 pp |

## Círculo de barras (3.2)

El círculo viene apagado por defecto, así que las filas de arriba no lo dibujan.
Para la 3.2 se midió con `bench.py --viz circle` (solo círculo, más disco,
carátula y HUD) y `--viz bars,circle`, y con `bench/circle_micro.py`:
µs por llamada a `CircleBarsVisualization.draw` (126 bandas, 1000×560, mejor de
5 × 500) y hash de los píxeles de 64 frames fijos para comprobar que el dibujo
no cambia.

| Fecha | Estado | draw (µs), simétrico | draw (µs), lineal | CPU `--viz circle` (%) | CPU `--viz bars,circle` (%) | Píxeles |
|---|---|---|---|---|---|---|
| 2026-12-13 | Antes (commit `e32bb4c`) | 395.8 | 388.5 | 21.7 / 21.7 / 21.7 → **21.7** | 23.0 / 22.9 / 22.9 → **22.9** | `64ed21e1…` / `a9ef2a8d…` |
| 2026-12-13 | + 3.2 círculo con numpy (**revertido**) | 357.6 | 359.5 | 21.8 / 21.6 / 21.6 → **21.6** | 22.9 / 22.9 / 22.9 → **22.9** | idénticos |

`draw` baja ~10 %, pero en la app no se nota: casi todo el costo son las 126
llamadas a `pygame.draw.polygon` (código C, rasterizado por software), no la
trigonometría en Python. Esa parte se va a la GPU con `fill_quad` en el 4.1.
Decisión: revertido por ganancia mínima (ver `PROGRESS.md`). La fila «Antes»
es el estado actual del círculo.

## 4.1: Renderer + Texture (dibujo por GPU), con ventana real

Para el 4.1 el headless no sirve: con el driver dummy SDL usa su renderer por
software, así que no se ve la GPU. Se midió con `bench.py --display`: ventana
real en el escritorio (KDE Wayland; SDL usa x11/XWayland, igual que la app),
1750×980 px (escala de UI 1,75), `--source tone`, 60 fps, 3 corridas de 20 s.
Mismo método de CPU (incluye el CPU del driver de video dentro del proceso).
Tasa de cuadros verificada igual en ambas versiones (~62 fps medidos), así que
la baja de CPU no viene de dibujar menos.

| Fecha | Estado | Vista | CPU corridas (%) | CPU mediana (%) |
|---|---|---|---|---|
| 2026-12-13 | Antes (commit `7442606`) | default (barras) | 44.3 / 44.5 / 44.5 | **44.5** |
| 2026-12-13 | Antes (commit `7442606`) | barras + círculo | 46.5 / 46.4 / 46.7 | **46.5** |
| 2026-12-13 | + 4.1 | default (barras) | 13.6 / 13.7 / 13.8 | **13.7** (−69 %) |
| 2026-12-13 | + 4.1 | barras + círculo | 14.9 / 14.6 / 14.7 | **14.7** (−68 %) |

Headless con la versión 4.1 (renderer por software de SDL, el peor caso: una
máquina sin aceleración): default 22.5 % (antes 22.3 %), barras + círculo
23.9 % (antes 22.9 %). Sin GPU queda igual o apenas peor; no es el caso de uso.

Perfil post-4.1 (cProfile, ventana real, 15 s, barras + círculo): el hilo
principal pasa casi todo el tiempo esperando en `clock.tick`. Lo que queda en
Python, por 15 s: `analysis.bands_from_edges` 0,48 s (~3 % de un núcleo; hace
~100 reducciones numpy por cuadro, una por banda), `analysis.spectra` 0,29 s,
`circle_bars.draw` 0,30 s, `bars.draw_channel` 0,15 s, `present` 0,15 s. El
análisis pasó a pesar más que el dibujo.

`bench/circle_micro.py` con la versión 4.1: `draw` del círculo 395,8 → 165,1 µs
(renderer por software en ventana oculta; el Renderer encola los comandos y
rasteriza al presentar, así que esto mide sobre todo el costo de las llamadas
Python). El hash de píxeles cambia respecto a la versión con Surface: los bordes
de las cuñas se rasterizan distinto.
