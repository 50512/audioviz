# Progreso de optimización

Seguimiento de los cambios de `OPTIMIZACION.md`, sección
**«Qué aplicar de los niveles 2 y 3 si se hace el 4.1»**. Solo figuran los
cambios que esa tabla marca como aplicables (más el propio 4.1).

## Aplicados

### 2.2 Caché de los textos del HUD y de la línea de atajos (`audioviz/visualizer.py`)
- Nueva clase `TextCache`: guarda la última surface por «ranura»
  (`hud_source`, `hud_rest`, `keybinds`) y solo vuelve a llamar a
  `font.render` si cambia la fuente, el texto o el color.
  - La fuente entra en la clave por identidad: `theme.font()` crea objetos
    nuevos al cambiar la escala de UI, así que eso invalida la caché solo.
  - El idioma, el keymap y `fb2k_enabled` cambian el texto de la línea de
    atajos, así que también la invalidan solos.
  - El parpadeo rojo del nombre de la fuente alterna entre dos colores: se
    re-renderiza solo durante el aviso (~3 s).
- Los fps del HUD se actualizan cada `HUD_FPS_REFRESH_S = 0.5` s en vez de en
  cada cuadro (si no, el texto del HUD cambiaría casi siempre y la caché no
  serviría).
- `draw_metadata_bar` ya estaba cubierto por la caché de `FallbackFont.render`.
- Con el 4.1, la misma lógica sirve para guardar `Texture` en vez de `Surface`.
- Verificado: compila, corre en headless con `--source tone` sin errores, y la
  caché devuelve la misma surface ante el mismo texto.
- Medido: sin diferencia medible en headless (22,8 % → 22,8 %). En headless no
  hay ventana real; con Renderer (4.1) la caché pesa más (evita crear texturas).

### 2.3 Ventana de Hann en caché (`audioviz/analysis.py`)
- `_hann(n)` con `functools.lru_cache(maxsize=8)` devuelve la ventana ya como
  columna `(n, 1)` (de solo lectura) y la ganancia `2 / sum(ventana)`.
  `spectra` ya no llama a `np.hanning` ni a `np.sum` en cada análisis.
- Verificado: el espectro es idéntico bit a bit al de antes.
- Medido: `spectra` 240 → 186 µs (−22 %); CPU total 22,8 % → 22,3 %.

### 4.1 Dibujo por GPU con `pygame._sdl2.video` (Renderer + Texture)
- `visualizer.py`:
  - La ventana es un `pygame.Window` con un `Renderer` (vsync apagado: el ritmo
    lo sigue marcando `clock.tick`). No hay display surface ni `set_mode`.
  - Pantalla completa (F11) y vuelta a ventana: misma ventana, cambiando
    `borderless`, `resizable`, `size` y `position` (antes se recreaba con
    `set_mode`). El modo sin bordes ya usaba `pygame.Window` y no cambió.
  - Vinilo: textura cacheada por diámetro, rotada por la GPU
    (`texture.draw(angle=-ángulo)`, el signo conserva el sentido de giro) con
    filtro lineal (`SDL_RENDER_SCALE_QUALITY=1`). Se fue el `rotozoom` por cuadro.
  - Carátula + marco: textura, rehecha solo si cambia la imagen o el tamaño.
  - HUD, atajos y now-playing: `TextureCache` sube la textura solo cuando cambia
    la Surface del texto (que ya venía cacheada por la 2.2 / `FallbackFont`).
  - Panel de configuración: sin cambios en `settings_panel.py`, `widgets.py` ni
    `color_picker.py`; dibuja en una Surface transparente que se sube como
    textura en cada cuadro **solo mientras está abierto**.
  - `to_rgba()` reemplaza a `convert_alpha()` (sin `set_mode` no hay formato de
    destino): carátula decodificada y esquinas redondeadas.
- `visualizations/base.py`: `draw(r, frame, ctx)` recibe el `Renderer`.
- `visualizations/bars.py`: cada barra es un `fill_rect`; con color sólido el
  `draw_color` se fija una vez por canal. Alturas vía `tolist()`.
- `visualizations/circle_bars.py`: cada cuña es un `fill_quad` con los mismos 4
  puntos. Sin precálculo con numpy (ver 3.2 descartado): el perfil no lo pide.
- Verificado:
  - Capturas antes/después (headless, mismo cuadro): barras, círculo, vinilo
    (mismo ángulo: sentido de giro correcto), HUD, barra de metadata con CJK,
    carátula con su paleta en el círculo y panel abierto: iguales. Única
    diferencia visible: las cuñas de largo mínimo del círculo se ven un poco más
    finas (`fill_quad` rasteriza los bordes distinto que `draw.polygon`).
  - Ventana real: F11 → pantalla completa 2880×1800 → F11 → vuelve a 1750×980,
    sin excepciones. Misma tasa de cuadros que antes (~62 fps).
  - No probado a mano: arrastre de la ventana sin bordes, cambio de monitor en
    pantalla completa (solo hay un monitor) y Windows.
- Medido con ventana real: **44,5 % → 13,7 %** (barras) y **46,5 % → 14,7 %**
  (barras + círculo), −69 %. Sin GPU (headless): igual o apenas peor.
- `bench/bench.py --display`: mide con ventana real (necesario para el 4.1).

## Mediciones

Registro completo y metodología en `bench/RESULTADOS.md`; se mide con
`.venv/bin/python bench/bench.py` después de cada cambio.

| Estado | CPU (% de un núcleo) | spectra (µs) |
|---|---|---|
| Base (`0e16358`) | 22.8 | 239.5 |
| + 2.2 | 22.8 | 240.5 |
| + 2.3 | 22.3 | 186.1 |

Círculo (3.2), ver `bench/RESULTADOS.md`:

| Estado | draw del círculo (µs) | CPU solo círculo (%) | CPU barras + círculo (%) |
|---|---|---|---|
| Antes de 3.2 | 395.8 | 21.7 | 22.9 |
| + 3.2 (probado y revertido) | 357.6 | 21.6 | 22.9 |

4.1, con ventana real (`bench.py --display`; los valores de arriba son headless y
no son comparables con estos):

| Estado | CPU barras (%) | CPU barras + círculo (%) |
|---|---|---|
| Antes de 4.1 | 44.5 | 46.5 |
| + 4.1 | **13.7** | **14.7** |

## Pendientes

En el orden sugerido por `OPTIMIZACION.md`:

| # | Cambio | Cuándo | Notas |
|---|---|---|---|
| 2.5 | Bajar fps en pausa | Después del 4.1 | Esperar a que las barras caigan al piso antes de bajar el ritmo |

## Descartados por decisión

La tabla los marcaba como aplicables, pero se decidió no hacerlos (2026-12-13):

- **2.4** `_READ_MS` 5 → 20 ms (`sources/linux/pipewire.py`). Se probó y se
  revirtió: la ganancia es demasiado chica para dejar el cambio.
  - Medido con captura real (PipeWire, música sonando, 60 fps): CPU 22,8 % →
    22,3 % con 20 ms, 22,4 % con 15 ms, 22,7 % con 10 ms.
  - Con 20 ms, ~21 % de los cuadros a 60 fps repiten la ventana de audio
    anterior (tirones), que es justo lo que el valor 5 había corregido; con
    15 ms, ~11 %. Solo 10 ms (o menos) no repite cuadros, y ahí la ganancia
    queda dentro del ruido.
- **2.6** Bajar fps con la ventana sin foco o tapada. No aplica al uso real:
  un visualizador casi nunca tiene el foco, y se usa con una terminal (Konsole)
  transparente encima, así que «sin foco» o «tapada» no significa «no se ve».
  Bajar fps en esos casos degradaría justo el caso de uso normal.

- **3.2** Círculo con numpy (`visualizations/circle_bars.py`). Se probó y se
  revirtió: en la app no se nota.
  - Medido: `draw` del círculo 396 → 358 µs (−10 %, píxeles idénticos), pero
    CPU de la app sin cambio (21,7 % → 21,6 % solo círculo; 22,9 % → 22,9 % con
    barras). Ahorra ~40 µs por cuadro (~0,2 % de un núcleo a 60 fps): el costo
    real son las 126 llamadas a `pygame.draw.polygon` (rasterizado por CPU).
  - La tabla lo justificaba porque los arrays sobreviven al 4.1, pero el 4.1
    reescribe `draw()` igual, y con `fill_quad` sigue habiendo una llamada
    Python por barra: precalcular solo ahorraría esos mismos ~40 µs. Si el
    perfil post-4.1 lo pide, se hace directo en la versión con Renderer.
  - Se conservan las herramientas de medición (`bench.py --viz`,
    `bench/circle_micro.py`) para comparar el círculo en el 4.1.

Descartados según la tabla (no se hacen): 2.1, 3.1 como paso aparte, 3.3, 3.4,
3.5 (salvo que el perfil post-4.1 diga lo contrario: hoy el análisis es lo
que más pesa en Python, pero son ~5 % de un núcleo en total; ver
`bench/RESULTADOS.md`).
