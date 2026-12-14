"""Barras de espectro: una barra por banda, altura = magnitud. La visualizacion
original y la que va activa por defecto.

Stereo se dibuja como dos mitades enfrentadas (graves en los bordes, agudos
hacia el centro); mono/multicanal, como filas apiladas.

Color: por defecto solido (izquierda celeste, derecha rojo). Se le puede activar
un degradado (mismos modos que el circulo, ver gradient.py) con dos alcances:

    por canal   dentro de cada canal, del grave (celeste) al agudo (rojo).
    extremos    un unico degradado que barre TODO el ancho: del grave de L
                (celeste, borde izq) al grave de R (rojo, borde der).
"""

from __future__ import annotations

from pygame._sdl2.video import Renderer

from ..engine import VizFrame
from ..theme import px
from .base import (RenderContext, SliderSetting, StepperSetting, ToggleSetting,
                   Visualization)
from .gradient import GRADIENT_LABELS, GRADIENT_MODES, build_gradient

# Modo de color: "solid" (colores por canal) + los degradados de gradient.py.
# Los *_LABELS son claves i18n; el panel las traduce al construir cada stepper.
BARS_GRADIENT_MODES = ["solid"] + GRADIENT_MODES
BARS_GRADIENT_LABELS = ["grad_solid"] + GRADIENT_LABELS
DEFAULT_BARS_GRADIENT = "solid"

# Alcance del degradado (donde se aplica).
BARS_SCOPES = ["channel", "span"]
BARS_SCOPE_LABELS = ["scope_channel", "scope_span"]
DEFAULT_BARS_SCOPE = "channel"

# En modo caratula con EXACTAMENTE 2 colores: mezclarlos (degradado) o asignar
# uno solido a cada canal. Con 1 color siempre es solido, con 3 siempre degradado.
BARS_COVER_2 = ["gradient", "split"]
BARS_COVER_2_LABELS = ["cover2_gradient", "cover2_channel"]
DEFAULT_BARS_COVER_2 = "gradient"


def draw_channel(r, band_h, rect, color, reverse=False):
    """r: el Renderer. band_h: (n_bands,) en 0..1. rect: (x, y, w, h).
    color: un RGB solido, o una secuencia de n colores indexada por banda.
    reverse invierte el orden de dibujo (agudos primero); el color, al indexarse
    por banda, sigue pegado a su banda pase lo que pase.

    Cada barra es un fill_rect (lo rellena la GPU); el CPU solo calcula alturas.
    Con color solido el draw_color se fija una vez para todo el canal."""
    x, y, w, h = rect
    n = len(band_h)
    bw = w / n
    width = int(bw) - 1
    if width <= 0:          # barras sin ancho (ventana muy angosta): nada que dibujar
        return
    solid = isinstance(color, tuple)
    if solid:
        r.draw_color = color
    order = range(n - 1, -1, -1) if reverse else range(n)
    heights = band_h.tolist()   # floats nativos: indexar numpy por barra es lento
    for pos, bi in enumerate(order):
        bh = max(1, int(heights[bi] * h))
        bx = int(x + pos * bw)
        if not solid:
            r.draw_color = color[bi]
        r.fill_rect((bx + 1, y + h - bh, width, bh))


class BarsVisualization(Visualization):
    id = "bars"
    label = "viz_bars"   # clave i18n; el panel la traduce (pestana y toggle)
    default_on = True

    def __init__(self) -> None:
        # Cache de las paletas por banda: recalcular n colores (o 2n) cada cuadro
        # seria un derroche. La clave incluye n porque puede cambiar en caliente.
        self._cache = None
        self._cache_key = None

    def settings(self) -> list:
        # Los labels (fila y valores) son claves i18n; el panel los traduce.
        return [
            SliderSetting("s_max_height", "max_bar_height", 0, 100, step=1,
                          fmt=lambda v: f"{int(v)} %"),
            StepperSetting("s_bars_colormode", "bars_gradient_mode",
                           BARS_GRADIENT_MODES, BARS_GRADIENT_LABELS),
            StepperSetting("s_bars_scope", "bars_gradient_scope",
                           BARS_SCOPES, BARS_SCOPE_LABELS),
            ToggleSetting("s_custom_colors", "bars_use_custom"),
            ToggleSetting("s_use_cover", "bars_use_cover"),
            StepperSetting("s_bars_cover2", "bars_cover_2col",
                           BARS_COVER_2, BARS_COVER_2_LABELS),
        ]

    def _bar_colors(self, n, stops, mode, scope):
        """(left, right, row) de colores por banda para los stops/modo/alcance.
        - "por canal": las tres son el mismo degradado grave->agudo.
        - "extremos": un degradado de 2n barre L (mitad baja) y R (mitad alta);
          right queda invertido porque el canal derecho se dibuja invertido, asi
          el ultimo color cae en el borde derecho."""
        key = (n, tuple(map(tuple, stops)), mode, scope)
        if key == self._cache_key:
            return self._cache
        row = build_gradient(n, stops, mode)
        if scope == "span":
            full = build_gradient(2 * n, stops, mode)
            left, right = full[:n], list(reversed(full[n:]))
        else:
            left = right = row
        self._cache = (left, right, row)
        self._cache_key = key
        return self._cache

    def draw(self, r: Renderer, frame: VizFrame, ctx: RenderContext) -> None:
        heights = frame.normalized()           # (channels, n_bands) en 0..1
        ch = frame.channels
        n = heights.shape[1]
        w, h = ctx.width, ctx.height
        # Margenes en px logicos (escala de UI); top deja lugar al HUD de 2 lineas.
        pad, top, gap = px(16), px(56) + ctx.header_h, px(12)
        max_plot_h = h * ctx.max_height_frac

        # Fuente de color: caratula (la paleta manda: 1 color = solido, 2/3 =
        # degradado interpolado en oklch) o los colores por defecto con el modo
        # elegido. El alcance (por canal / extremos) aplica en ambos casos.
        use_cover = bool(ctx.bars_use_cover and ctx.cover_palette)
        if use_cover:
            stops, mode = ctx.cover_palette, "oklch"
            # "por canal" con exactamente 2 colores: un color solido por canal en
            # vez de mezclarlos. Con 1 color siempre solido; con 3, siempre degradado.
            split = len(stops) == 2 and ctx.bars_cover_2col == "split"
            solid = len(stops) == 1 or split
        else:
            # Fallback (sin caratula util): la paleta personalizada del usuario si
            # esta barra la tiene activada, o los colores por defecto. El 3er color
            # (medio) es parte de lo personalizado, asi que solo entra en ese caso y
            # solo como punto medio del degradado (en solido cada canal es plano).
            chan = ctx.custom_colors if ctx.bars_use_custom else ctx.colors
            mid = ctx.custom_mid if ctx.bars_use_custom else None
            stops = [chan[0], chan[1]]
            mode = ctx.bars_gradient_mode
            solid = mode == "solid"
            if not solid and mid is not None:
                stops = [chan[0], mid, chan[1]]

        row_col = None
        if solid:
            # Solido: color plano por canal. Con caratula, cada canal toma un color
            # de la paleta ciclando (stops[-1]==stops[0] si hay 1 solo, asi que ese
            # unico color va a ambos canales); si no, la fuente elegida (chan): izq
            # grave / der agudo.
            if use_cover:
                left_col, right_col = stops[0], stops[-1]
            else:
                left_col, right_col = chan[0], chan[1]
        else:
            left_col, right_col, row_col = self._bar_colors(
                n, stops, mode, ctx.bars_gradient_scope)

        if ch == 2:
            # Stereo: canales lado a lado.
            # Canal izquierdo: graves en borde izquierdo, agudos hacia el centro.
            # Canal derecho: agudos hacia el centro, graves en borde derecho (invertido).
            plot_h = h - top - pad
            bar_h = min(plot_h, max_plot_h)
            half = w // 2
            bottom = top + plot_h

            left_w = half - pad - gap // 2
            r.draw_color = ctx.grid_color
            r.draw_line((pad, bottom), (pad + left_w, bottom))
            draw_channel(r, heights[0], (pad, bottom - bar_h, left_w, bar_h), left_col)

            right_x = half + gap // 2
            right_w = w - pad - right_x
            r.draw_color = ctx.grid_color
            r.draw_line((right_x, bottom), (right_x + right_w, bottom))
            draw_channel(r, heights[1], (right_x, bottom - bar_h, right_w, bar_h), right_col,
                         reverse=True)
        else:
            # Mono/multicanal: filas apiladas. El alcance "extremos" no tiene
            # sentido aca (no hay dos mitades enfrentadas), asi que cada fila usa
            # el degradado grave->agudo (row_col) o su color solido de canal.
            plot_h = (h - top - pad - gap * (ch - 1)) / ch
            bar_h = min(plot_h, max_plot_h)
            for c in range(ch):
                y = top + c * (plot_h + gap)
                bottom = y + plot_h
                if solid:
                    # caratula: cicla la paleta por canal (1 color -> siempre el
                    # mismo); si no, cicla la fuente elegida (chan) por fila.
                    col = stops[c % len(stops)] if use_cover else chan[c % len(chan)]
                else:
                    col = row_col
                r.draw_color = ctx.grid_color
                r.draw_line((pad, bottom), (w - pad, bottom))
                draw_channel(r, heights[c], (pad, bottom - bar_h, w - 2 * pad, bar_h), col)
