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
- Verificado: compila, corre 3 s en headless con `--source tone` sin errores, y
  la caché devuelve la misma surface ante el mismo texto. Pendiente medir CPU.

## Pendientes

En el orden sugerido por `OPTIMIZACION.md`:

| # | Cambio | Cuándo | Notas |
|---|---|---|---|
| 2.3 | Ventana de Hann en caché (`analysis.py`) | Antes del 4.1 | `functools.lru_cache` por `n`. Gratis |
| 2.4 | `_READ_MS` 5 → 20 ms (`sources/linux/pipewire.py`) | Antes del 4.1 | Su peso relativo crece después del 4.1 |
| 2.6 | Bajar fps con la ventana minimizada / sin foco | Antes del 4.1 | Eventos `WINDOWMINIMIZED`, `WINDOWFOCUSLOST` |
| 3.2 | Círculo con numpy (`visualizations/circle_bars.py`) | Antes o durante el 4.1 | cos/sin e índices de color precalculados; alimentan `fill_quad` |
| 4.1 | Migrar a `pygame._sdl2.video` (Renderer + Texture) | — | Incluye lo útil de 3.1 (geometría de barras con numpy) y el vinilo como textura rotada |
| 2.5 | Bajar fps en pausa | Después del 4.1 | Esperar a que las barras caigan al piso antes de bajar el ritmo |

Descartados según la tabla (no se hacen): 2.1, 3.1 como paso aparte, 3.3, 3.4,
3.5 (salvo que el perfil post-4.1 diga lo contrario).
