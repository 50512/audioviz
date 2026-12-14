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

## Mediciones

Registro completo y metodología en `bench/RESULTADOS.md`; se mide con
`.venv/bin/python bench/bench.py` después de cada cambio.

| Estado | CPU (% de un núcleo) | spectra (µs) |
|---|---|---|
| Base (`0e16358`) | 22.8 | 239.5 |
| + 2.2 | 22.8 | 240.5 |
| + 2.3 | 22.3 | 186.1 |

## Pendientes

En el orden sugerido por `OPTIMIZACION.md`:

| # | Cambio | Cuándo | Notas |
|---|---|---|---|
| 2.4 | `_READ_MS` 5 → 20 ms (`sources/linux/pipewire.py`) | Antes del 4.1 | Su peso relativo crece después del 4.1 |
| 2.6 | Bajar fps con la ventana minimizada / sin foco | Antes del 4.1 | Eventos `WINDOWMINIMIZED`, `WINDOWFOCUSLOST` |
| 3.2 | Círculo con numpy (`visualizations/circle_bars.py`) | Antes o durante el 4.1 | cos/sin e índices de color precalculados; alimentan `fill_quad` |
| 4.1 | Migrar a `pygame._sdl2.video` (Renderer + Texture) | — | Incluye lo útil de 3.1 (geometría de barras con numpy) y el vinilo como textura rotada |
| 2.5 | Bajar fps en pausa | Después del 4.1 | Esperar a que las barras caigan al piso antes de bajar el ritmo |

Descartados según la tabla (no se hacen): 2.1, 3.1 como paso aparte, 3.3, 3.4,
3.5 (salvo que el perfil post-4.1 diga lo contrario).
