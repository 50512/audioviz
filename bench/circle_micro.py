"""Microbenchmark de CircleBarsVisualization.draw (headless, sin ventana).

Dibuja una secuencia fija de frames (espectros pseudoaleatorios con semilla fija)
sobre una surface de 1000x560 y mide los µs por llamada a draw(). Ademas imprime
un hash de los pixeles de todos los frames: si dos versiones dan el mismo hash,
dibujan exactamente lo mismo (entre la version con Surface y la del 4.1 con
Renderer el hash difiere: rasterizan los bordes distinto).

Uso:
    .venv/bin/python bench/circle_micro.py [--tree DIR] [--bands 126] [--symmetric 1]
--tree permite medir otra copia del repo (p. ej. un `git worktree` de un commit).
126 bandas = el default (octaves, C0..F#10, 12 por octava).
"""

import argparse
import hashlib
import os
import sys
import timeit
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--bands", type=int, default=126)
    ap.add_argument("--symmetric", type=int, default=1)
    args = ap.parse_args()
    sys.path.insert(0, str(args.tree))

    import numpy as np
    import pygame
    from audioviz.engine import VizFrame
    from audioviz.visualizations.base import RenderContext
    from audioviz.visualizations import circle_bars
    from audioviz.visualizations.circle_bars import CircleBarsVisualization

    pygame.init()
    w, h = 1000, 560
    # Desde el 4.1 draw() recibe un Renderer (aca, el de software de SDL en una
    # ventana oculta: mide el costo de CPU de las llamadas, no el de una GPU).
    # Antes recibia una Surface: se soportan ambas para comparar con --tree.
    use_renderer = hasattr(circle_bars, "Renderer")
    if use_renderer:
        from pygame._sdl2.video import Renderer
        win = pygame.Window("bench", (w, h), hidden=True)
        target = Renderer(win)
    else:
        target = pygame.Surface((w, h))

    def clear():
        if use_renderer:
            target.draw_color = (0, 0, 0)
            target.clear()
        else:
            target.fill((0, 0, 0))

    def pixels():
        surf = target.to_surface() if use_renderer else target
        return pygame.image.tobytes(surf, "RGB")

    ctx = RenderContext(
        width=w, height=h, header_h=30, max_height_frac=1.0,
        colors=[(90, 200, 250), (250, 130, 110)], grid_color=(60, 60, 60),
        bars_gradient_mode="solid", bars_gradient_scope="channel",
        center=(w // 2, h // 2), disc_radius=120.0, circle_radius_mult=1.0,
        circle_max_height_frac=1.0, circle_gradient_mode="cool",
        circle_symmetric=bool(args.symmetric), cover_palette=None,
        custom_colors=[(90, 200, 250), (250, 130, 110)], custom_mid=None,
        bars_use_cover=False, circle_use_cover=False, bars_use_custom=False,
        circle_use_custom=False, bars_cover_2col="gradient")

    rng = np.random.default_rng(0)
    n = args.bands
    frames = [VizFrame(sample_rate=48000, channels=2,
                       bands_db=rng.uniform(-80.0, 5.0, (2, n)).astype(np.float32),
                       peaks_db=np.zeros(2, np.float32), centers=np.ones(n))
              for _ in range(64)]
    viz = CircleBarsVisualization()

    # Hash de pixeles: igualdad visual entre versiones.
    digest = hashlib.sha256()
    for f in frames:
        clear()
        viz.draw(target, f, ctx)
        digest.update(pixels())

    i = [0]

    def one():
        viz.draw(target, frames[i[0] & 63], ctx)
        i[0] += 1

    t = min(timeit.repeat(one, number=500, repeat=5)) / 500
    print(f"circle_draw_us={t * 1e6:.1f}")
    print(f"pixels_sha256={digest.hexdigest()[:16]}")


if __name__ == "__main__":
    main()
