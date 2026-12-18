# Optimización de rendimiento de audioviz

Contexto: en la laptop (Ryzen Cezanne + Vega integrada, ~7,3 GB de RAM utilizable)
`visualizer` usa **~85 % de un núcleo** de forma constante a 60 fps. En la PC con
Windows (i5 12.ª, 32 GB, RTX 4060) eso no se notaba.

**Causa de fondo:** pygame dibuja todo por software, en el CPU. Cada cuadro se
compone píxel por píxel y la GPU solo recibe la imagen final para mostrarla.
Por eso **forzar la NVIDIA (prime-run / DRI_PRIME) no ayuda**: el CPU sigue
haciendo el mismo trabajo, se despierta la dGPU (en esta laptop eso causa cortes
de audio) y cada cuadro hay que copiarlo a la AMD, que es la que maneja la pantalla.

Los cambios están ordenados de menor a mayor esfuerzo. Cada uno se puede aplicar
y medir por separado.

---

## Cómo medir

Antes y después de cada cambio, con la misma ventana, el mismo tamaño y la misma
canción:

```bash
# CPU promedio del proceso durante 30 s
pidstat -p "$(pgrep -f dist/visualizer | head -1)" 30 1
# o, sin sysstat:
top -b -d 30 -n 2 -p "$(pgrep -f dist/visualizer | head -1)" | tail -1
```

Para ver dónde se va el tiempo dentro de Python:

```bash
python -m cProfile -o /tmp/av.prof run_visualizer.py   # usarlo ~30 s y cerrar
python -c "import pstats; pstats.Stats('/tmp/av.prof').sort_stats('cumtime').print_stats(25)"
```

O mejor, sin tocar nada: `py-spy top --pid <pid>` / `py-spy record -o perfil.svg --pid <pid>`.

---

## Nivel 1: configuración, sin tocar código (minutos)

### 1.1 Bajar a 30 fps
Ya existe `--fps` (`visualizer.py:558`), así que basta con agregarlo al lanzador:

```
Exec=env SDL_VIDEO_WAYLAND_WMCLASS=audioviz SDL_VIDEO_X11_WMCLASS=audioviz /var/home/v50512/repositories/audioviz/dist/visualizer --fps 30
```

Reduce el costo de dibujo a la mitad casi tal cual. Las ballistics ya se
compensan con el fps real (`analysis.py:143`), así que attack y decay se ven igual.

### 1.2 Usar una ventana más chica / evitar pantalla completa
El costo de `fill`, blits y polígonos crece con el área en píxeles: una ventana
de 1280×720 cuesta menos de la mitad que una de 1920×1080.

### 1.3 Apagar lo que no se use
Desde el panel (TAB): si el vinilo gira y no hace falta, el modo "solo carátula"
o "nada" (tecla C) elimina el `rotozoom` por cuadro (ver 2.1). Si una de las
visualizaciones (barras/círculo) no se mira, desactivarla.

### 1.4 Opcional: preferencia de configuración por plataforma
Que `config.py` traiga `fps=30` por defecto en Linux/laptops, o que se guarde
en la config del usuario en vez de depender del argumento.

---

## Nivel 2: cambios chicos y localizados (una tarde)

### 2.1 Precalcular el giro del vinilo (el más importante)
`visualizer.py:1039`: `pygame.transform.rotozoom(vinyl_base, vinyl_angle, 1.0)`
rota con suavizado una superficie grande con alfa **en cada cuadro**.

Opciones, de más simple a mejor:
- **Caché de ángulos:** al crear `vinyl_base` (cuando cambia `diam`), generar
  N rotaciones (p. ej. 120 → 3° por paso; a 45 °/s son 15 pasos por segundo) y
  en el bucle solo `screen.blit(cache[int(angle / 3) % 120], ...)`. Memoria:
  120 × diam² × 4 B (con diam=400 son ~77 MB; con 60 pasos, la mitad). Ajustar N
  según el tamaño, o limitar diam.
- **Rotar menos seguido:** recalcular la rotación cada 2–3 cuadros, o solo cuando
  el ángulo avanzó ≥ 1°.
- **`pygame.transform.rotate`** (sin suavizado) en vez de `rotozoom`: más barato,
  con algo de borde dentado.
- Si el disco es radialmente simétrico salvo algún detalle (reflejo/etiqueta),
  dibujar el disco estático una vez y rotar solo la parte que da la sensación de
  giro (una surface chica).

### 2.2 Guardar en caché los textos del HUD y de la ayuda
`visualizer.py:1060–1100`: `font.render(...)` se llama 2–3 veces por cuadro para
textos que casi nunca cambian (la línea de atajos es larga y no cambia nunca).
- Línea de atajos: generarla una vez y regenerarla solo si cambia `keymap`,
  el idioma, `fb2k_enabled` o la escala de UI.
- HUD: armar la cadena, y solo si es distinta a la anterior volver a llamar a
  `render`. Los fps conviene actualizarlos 1–2 veces por segundo, no en cada cuadro.
- `draw_metadata_bar` **ya está cubierto**: `FallbackFont.render`
  (`visualizer.py:264`) guarda en caché el último (texto, color). Lo que falta
  es el HUD y la línea de atajos.

### 2.3 Guardar la ventana de Hann
`analysis.py:28`: `np.hanning(n)` y `np.sum(window)` se recalculan en cada
análisis. Guardarlos en un dict por `n` (con `functools.lru_cache`).
Ganancia chica, pero es gratis.

### 2.4 Leer audio en bloques más grandes
`sources/linux/pipewire.py:70`: `_READ_MS = 5` → el hilo lector se despierta
~200 veces por segundo y compite por el GIL con el hilo de dibujo. Con 20–25 ms
la latencia visual sigue siendo imperceptible (la ventana de análisis es de
100 ms de todos modos) y se reducen los cambios de contexto.

### 2.5 No analizar si no hay audio nuevo / si no cambió nada
Ojo: `engine.py:poll()` **no** se saltea el análisis cuando no hay audio nuevo.
`read_last` siempre devuelve una ventana (con la música en pausa, parec sigue
mandando silencio), así que la FFT y el suavizado corren en cada cuadro y el
bucle redibuja todo.

Si la música está pausada (`spinning == False`) y no hay interacción:
- Esperar a que las barras terminen de caer por el decay (todas las bandas en
  el piso) antes de bajar el ritmo; si se corta antes, quedan congeladas a mitad
  de camino.
- Recién entonces bajar a ~5–10 fps, saltear `engine.poll()` y no hacer `flip()`
  si no cambió nada.

### 2.6 Bajar fps cuando la ventana no se ve
Con `pygame.WINDOWHIDDEN`/minimizado o sin foco (eventos `WINDOWMINIMIZED`,
`WINDOWFOCUSLOST`), dormir más (p. ej. `clock.tick(5)`). En Wayland una ventana
tapada sigue dibujándose si no se hace nada.

---

## Nivel 3: optimizaciones de dibujo (un par de días)

### 3.1 Barras: menos llamadas a pygame
`visualizations/bars.py:53`: un `pygame.draw.rect` por banda y por canal
(~120 bandas × 2 canales = 240 llamadas Python por cuadro). Alternativas:
- `surf.fill(color, rect)` es más rápido que `draw.rect` para rectángulos llenos.
- Con color sólido: calcular las alturas con numpy y usar `surf.fblits` /
  dibujar sobre un array (`pygame.surfarray.pixels2d`) con una máscara
  vectorizada (columna `x` llena hasta `h[x]`).
- Precalcular la geometría (x, ancho) por banda: solo cambian al redimensionar.

### 3.2 Círculo: vectorizar con numpy
`visualizations/circle_bars.py:104`: por cada barra se calculan 4 `cos`/`sin` en
Python puro y se llama a `draw.polygon`.
- Los ángulos `a0`, `a1` y sus `cos`/`sin` dependen solo de `n`: **precalcularlos**
  una vez (arrays numpy) y recalcular solo si cambia `n`.
- Calcular todos los puntos de golpe con numpy (`inner * cos0 + cx`, etc.) y en
  el bucle solo llamar a `polygon` con tuplas ya hechas.
- Igual para los índices de color simétrico (`t` depende solo de `a`).

### 3.3 Dirty rects / no redibujar lo estático
Hoy cada cuadro hace `screen.fill(BG)` (`visualizer.py:947`) y redibuja todo.
- Capa de fondo estática (fondo + marco de la carátula + barra de metadata) en
  una surface que se regenera solo al cambiar tamaño, pista o tema; en cada
  cuadro, `blit` de esa capa + lo dinámico.
- Más agresivo: `pygame.display.update(rects)` con solo las zonas que cambiaron
  (las barras, el disco) en vez de `flip()`.

### 3.4 Formato de superficies
Asegurar que todo lo que se blitea muchas veces esté en el formato de la
pantalla: `.convert()` (sin alfa) o `.convert_alpha()` solo cuando hace falta
transparencia. Los blits alfa son bastante más caros que los opacos. Revisar
`make_vinyl`, `build_art_panel` y las surfaces intermedias.

### 3.5 Análisis en un hilo aparte
Mover `spectra` + `bands_from_edges` + smoother a un hilo/worker que publique
el último `VizFrame`. NumPy libera el GIL durante la FFT, así que el dibujo y el
análisis se solapan. Ganancia moderada; vale más en CPUs con muchos núcleos lentos.

---

## Nivel 4: reestructuración, dibujo en GPU (semana+)

### 4.1 Migrar a `pygame._sdl2.video` (Renderer + Texture)
**Aplicado (2026-12-13):** 44,5 % → 13,7 % de un núcleo con ventana real. Ver
`PROGRESS.md` y `bench/RESULTADOS.md`.

pygame-ce trae el renderer acelerado de SDL2. Con él:
- El vinilo es una `Texture` y se rota en la GPU **gratis**
  (`texture.draw(dstrect=..., angle=vinyl_angle)`), sin cachés.
- Carátula, marco, textos del HUD y metadata: texturas que se crean una vez y
  se dibujan en cada cuadro casi sin costo de CPU.
- Barras: `draw_color` + `fill_rect` → la GPU rellena; el CPU solo calcula
  alturas. **No existe `fill_rects` (plural)** en pygame-ce 2.5.7: sigue siendo
  una llamada Python por barra (~240 por cuadro), así que conviene precalcular
  con numpy la geometría (x, ancho por banda; ver 3.1) y en el bucle solo
  armar los rects.
- Círculo: `Renderer` **sí tiene polígonos rellenos**: `fill_quad`,
  `fill_triangle` (y `Texture.draw_quad` para degradados). Cada barra es un
  `fill_quad` con los mismos 4 puntos que hoy van a `draw.polygon`: el port es
  casi 1:1 y aprovecha los arrays precalculados de 3.2.
- La GPU que hace el trabajo es la **AMD integrada** (la misma que compone el
  escritorio): no hay que despertar la NVIDIA.

Impacto en el código:
- `visualizer.py` (bucle principal, ventana, fullscreen/NOFRAME, panel de
  configuración) cambia de `Surface` a `Window`/`Renderer`.
- La interfaz `Visualization.draw(surf, frame, ctx)` (`visualizations/base.py`)
  pasa a recibir el `Renderer`. Cada visualización se reescribe.
- `settings_panel.py`, `widgets.py` y `theme.py` dibujan con `Surface`/fuentes:
  se pueden mantener dibujando a una `Surface` fuera de pantalla y subirla como
  textura solo cuando cambia (el panel es modal, no se actualiza en cada cuadro).
- Riesgo: `_sdl2` está marcado como experimental en pygame-ce; su API puede cambiar.
  Fijar la versión en `requirements.txt`.

Estimación: CPU de dibujo cerca de cero; queda el análisis (pocos %).

### 4.2 Alternativa: OpenGL directo (moderngl + pygame como ventana)
Más control (shaders para degradados, glow, desenfoque de carátula en GPU,
barras instanciadas en un solo draw call), pero es la reescritura más grande y
agrega dependencias. Solo vale la pena si se quieren efectos que hoy serían
imposibles por CPU.

---

## Qué aplicar de los niveles 2 y 3 si se hace el 4.1

Si el 4.1 (Renderer + Texture) se va a hacer, parte de los niveles 2 y 3 es
trabajo que después se tira. Criterio: hacer solo lo que sobrevive a la
migración o no tiene que ver con el dibujo.

| Cambio | Con 4.1 | ¿Vale la pena? |
|---|---|---|
| **2.1** Vinilo | La textura rota en la GPU sin costo: queda obsoleto | **No.** Como mucho, el parche de "rotar solo si avanzó ≥ 1°" si el 4.1 se va a demorar meses |
| **2.2** Caché de HUD y atajos | Sobrevive. Con Renderer es aún más necesario: `render` en cada cuadro pasaría a ser rasterizar + crear una `Texture` + subirla | **Sí, antes del 4.1.** Es la misma lógica de "regenerar solo si cambia", guardando texturas en vez de surfaces |
| **2.3** Ventana de Hann | No depende del dibujo | **Sí.** Gratis |
| **2.4** `_READ_MS` 5 → 20 ms | No depende del dibujo. Después del 4.1, el hilo lector y el análisis son la mayor parte del CPU que queda | ~~Sí~~ **Descartado** (2026-12-13): ganancia mínima y con 20 ms hay tirones a 60 fps. Ver `PROGRESS.md` |
| **2.5** Bajar fps en pausa | No depende del dibujo (con la corrección de arriba) | **Sí, después del 4.1.** Para la batería; pocas líneas |
| **2.6** Ventana minimizada/tapada | No depende del dibujo | ~~Sí~~ **Descartado** (2026-12-13): el visualizador se usa sin foco y con una terminal transparente encima. Ver `PROGRESS.md` |
| **3.1** Barras | Se reescriben en el 4.1; solo sobrevive la geometría precalculada | **No como paso aparte.** Hacer la parte de numpy dentro del 4.1 |
| **3.2** Círculo con numpy | Sobrevive casi entero: cos/sin e índices de color precalculados alimentan `fill_quad` | ~~Sí~~ **Descartado** (2026-12-13): probado, −10 % en `draw` pero sin cambio en la app; el 4.1 reescribe `draw()` igual. Ver `PROGRESS.md` |
| **3.3** Dirty rects / capa estática | Con Renderer se limpia y redibuja todo cada cuadro; las texturas estáticas cuestan casi nada | **No.** Trabajo descartado |
| **3.4** `convert()`/`convert_alpha()` | El formato solo importa al subir la textura, una vez | **No** (salvo que el 4.1 se posponga mucho) |
| **3.5** Análisis en otro hilo | En teoría gana importancia, pero la FFT de ~4800 muestras × 2 canales tarda microsegundos y el hilo agrega estado compartido | **No**, salvo que el perfil post-4.1 diga lo contrario |

---

## Orden sugerido

1. **1.1** (30 fps) → medir.
2. **2.2 + 2.3** (cambios chicos que sobreviven al 4.1) → medir. (2.4 y 2.6 descartados.)
3. ~~**3.2**~~ (descartado: sin ganancia visible; ver `PROGRESS.md`).
4. **4.1**: barras con `fill_rect` y geometría precalculada en numpy (lo útil
   de 3.1), círculo con `fill_quad` (precalcular con numpy solo si el perfil lo pide), vinilo como textura rotada.
5. **2.5** (pausa) sobre la versión con Renderer.
6. Medir con `py-spy`; considerar **3.5** solo si el análisis domina el perfil.
