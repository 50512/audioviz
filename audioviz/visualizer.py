"""GUI de referencia (pygame). Se engancha al Engine y no sabe NADA de sockets,
WASAPI, FFT ni ventanas de Hann. Solo pide frames y dibuja.

    python -m audioviz.gui_pygame --source loopback --attack-ms 20 --decay-ms 30
    python -m audioviz.gui_pygame --source fb2k
    python -m audioviz.gui_pygame --source mic

Teclas:
    1 / 2 / 3 / 4   fuente: loopback / fb2k / mic / tone   (hot-swap, sin reiniciar)
                    Solo se ofrecen las fuentes compatibles con tu SO: loopback,
                    fb2k y mic son de Windows, asi que en Linux esas teclas quedan
                    inertes. En Linux la tecla 1 es 'pipewire' (captura la salida
                    del sistema, el equivalente de loopback), la 2 es 'alsatap'
                    (Feishin/MPV directo al DAC por hw:, ver docs/feishin-tap) y
                    queda tone en la 4.
                    fb2k (tecla 2) es ademas de nicho y esta oculta por defecto:
                    habilitala en el panel (TAB) o con --enable-fb2k
    Q / A       attack  -/+
    W / S       decay   -/+
    M           metadata (now playing) on/off
    C           vista: caratula+disco / disco / caratula / nada
    T           ventana siempre encima (always-on-top) on/off
    F11         pantalla completa on/off
    TAB         panel de configuracion (mouse) on/off
    ESC         salir (o cerrar el panel si esta abierto)

Requiere: pip install pygame-ce websockets
"""

from __future__ import annotations

import argparse
import ctypes
import glob
import io
import math
import os
import sys

import numpy as np
import pygame
import pygame.freetype
# Dibujo acelerado por GPU (SDL_Renderer). pygame-ce lo marca experimental, por
# eso la version queda fijada en requirements.txt.
from pygame._sdl2.video import Renderer, Texture

from . import config, i18n, theme
from .engine import Engine
from .i18n import t
from .metadata import NO_ART, create_media_monitor
from .sources import is_available
from .settings_panel import SettingsPanel
from .theme import px
from .visualizations import RenderContext, build_visualizations
from .visualizations.bars import (BARS_GRADIENT_MODES, BARS_SCOPES,
                                  DEFAULT_BARS_GRADIENT, DEFAULT_BARS_SCOPE)
from .visualizations.circle_bars import DEFAULT_RADIUS_MULT
from .visualizations.gradient import DEFAULT_GRADIENT, GRADIENT_MODES
from .visualizations.palette import extract_palette

BG = (14, 14, 18)
GRID = (34, 34, 42)
CH_COLORS = [(90, 200, 250), (250, 130, 110), (150, 230, 140), (240, 200, 90)]
TEXT = (150, 150, 165)
# Aviso de fallback de fuente: el nombre de la fuente en el HUD parpadea en rojo
# unos segundos cuando el motor cayo a una fuente distinta de la pedida (la
# original estaba inaccesible o inservible).
SOURCE_FLASH_COLOR = (235, 70, 70)
SOURCE_FLASH_SECS = 3.0
META_BG = (24, 24, 30)
META_TEXT = (225, 225, 232)
META_TEXT_PAUSED = (140, 140, 150)
# Medidas en px LOGICOS (96 dpi): pasan por px() al usarse (escala de UI, theme).
META_BAR_H = 28
META_FONT_SIZE = 15
HUD_FONT_SIZE = 14
HUD_LINE_H = 18
HUD_MARGIN = 16
HUD_FPS_REFRESH_S = 0.5   # cada cuanto se actualiza el valor de fps del HUD
# La barra de now-playing puede traer cualquier idioma. Consolas (primaria)
# mantiene el look monoespaciado del ASCII; las de reserva cubren japones
# (kana + kanji + Han, asi que tambien chino), coreano (hangul) y emojis.
# pygame.font no encadena glifos, asi que lo hacemos nosotros via
# pygame.freetype. El emoji va al final: freetype no pinta las capas de color
# (COLR/CPAL) de Segoe UI Emoji, pero si su contorno monocromo, asi que los
# titulos con emoji salen como glifos y no como cajas o '?'.
# La cadena mezcla nombres de Windows y de Linux: FallbackFont descarta las que
# no esten instaladas, asi cada SO usa las suyas. En Linux: Noto Sans CJK (kana,
# kanji y hangul en un solo archivo) y alternativas comunes; para emoji solo
# sirven fuentes con contorno (Noto Emoji monocromo, Symbola): las de color en
# bitmap (Noto Color Emoji, Twemoji) freetype no las dibuja.
META_FONT_CHAIN = [
    "consolas",
    # Windows
    "yugothicui", "malgungothic",
    # Linux
    "notosanscjkjp", "notosanscjk", "sourcehansans", "wenquanyizenhei",
    "wenquanyimicrohei", "droidsansfallback", "nanumgothic",
    # emoji / simbolos (contorno monocromo)
    "segoeuiemoji", "notoemoji", "symbola", "notosanssymbols2",
]
# --- caratula (label sobre el vinilo) ---
THUMB_BACKDROP = (34, 36, 48, 235)   # relleno del marco: mas notorio que el fondo (14,14,18)
THUMB_BORDER = (96, 108, 142)        # trazo del borde: acento frio, claro pero oscuro
THUMB_BORDER_W = 3
THUMB_MARGIN = 12          # grosor del marco alrededor de la caratula
THUMB_RADIUS_FRAC = 0.05   # radio de esquinas redondeadas, como fraccion del lado
THUMB_FRACTION = 0.32      # lado del recuadro de la caratula, como fraccion del lado menor de la ventana
THUMB_MIN_PX = 64
THUMB_MAX_PX = 320

# --- disco de vinilo (detras de la caratula) ---
VINYL_ART_RATIO = 1.7      # diametro del disco = lado de la caratula * esto
VINYL_BODY = (20, 20, 26)
VINYL_GROOVE = (44, 46, 58)
VINYL_LABEL = (30, 31, 40)   # circulo central (tapado por la caratula si existe)
VINYL_SHEEN = (46, 50, 66)   # brillo aditivo que hace visible el giro
VINYL_SPIN_DPS = 45.0        # grados por segundo mientras hay reproduccion


# Pantalla completa via SDL (fullscreen de escritorio) en vez de ventana
# borderless del tamano del monitor. En Windows el borderless funciona bien; en
# X11/Wayland el WM no lo trata como fullscreen y lo recorta al area de trabajo.
NATIVE_FULLSCREEN = not sys.platform.startswith("win")

_sdl_cache: object | None = None


def _sdl_lib():
    """La libreria SDL2 que trae pygame (SDL2.dll / libSDL2-2*.so), cargada por
    ctypes y cacheada (None si no se puede). La usamos para funciones que pygame
    no expone: origen de cada monitor, alto del marco de la ventana y posicion
    global del cursor. El sentinel False evita reintentar una carga que ya
    fallo."""
    global _sdl_cache
    if _sdl_cache is None:
        try:
            path = _find_sdl_path()
            _sdl_cache = ctypes.CDLL(path) if path else False
        except Exception:
            _sdl_cache = False
    return _sdl_cache or None


def _find_sdl_path() -> str | None:
    """Ruta de la libreria SDL2 que usa pygame. En Windows es SDL2.dll junto al
    paquete; en Linux/macOS los wheels la traen en pygame_ce.libs/ (o
    pygame.libs/, .dylibs/) con un sufijo de hash. Si no aparece ahi, buscamos la
    que ya esta cargada en el proceso (/proc/self/maps): es la misma instancia
    que usa pygame, asi que las ventanas y monitores que ve son los mismos."""
    base = os.path.dirname(pygame.__file__)
    if sys.platform.startswith("win"):
        dll = os.path.join(base, "SDL2.dll")
        if os.path.exists(dll):
            return dll
        cands = glob.glob(os.path.join(base, "SDL2*.dll"))
        return cands[0] if cands else None
    patterns = [os.path.join(base, "..", d, n)
                for d in ("pygame_ce.libs", "pygame.libs", ".dylibs")
                for n in ("libSDL2-2*.so*", "libSDL2.so*", "libSDL2-2*.dylib", "libSDL2*.dylib")]
    for pat in patterns:
        cands = [c for c in glob.glob(pat) if "_image" not in c and "_mixer" not in c
                 and "_ttf" not in c]
        if cands:
            return cands[0]
    try:
        with open("/proc/self/maps") as f:
            for line in f:
                path = line.rsplit(" ", 1)[-1].strip()
                name = os.path.basename(path)
                if name.startswith("libSDL2") and ".so" in name and not any(
                        x in name for x in ("_image", "_mixer", "_ttf")):
                    return path
    except OSError:
        pass
    return None


_display_bounds_cache: list[tuple[int, int, int, int]] | None = None


def _load_display_bounds() -> list[tuple[int, int, int, int]]:
    """Origen y tamano (x, y, w, h) de cada monitor, via SDL_GetDisplayBounds.
    pygame solo expone get_desktop_sizes() (tamanos, sin origen), pero para
    anclar la pantalla completa a un monitor concreto necesitamos su esquina en
    el escritorio virtual. Llamamos a la SDL2.dll que trae pygame por ctypes.
    Devuelve [] si algo falla (el llamador cae a un valor por defecto)."""
    sdl = _sdl_lib()
    if sdl is None:
        return []
    try:
        class _Rect(ctypes.Structure):
            _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int),
                        ("w", ctypes.c_int), ("h", ctypes.c_int)]

        sdl.SDL_GetDisplayBounds.argtypes = [ctypes.c_int, ctypes.POINTER(_Rect)]
        out = []
        for i in range(pygame.display.get_num_displays()):
            r = _Rect()
            if sdl.SDL_GetDisplayBounds(i, ctypes.byref(r)) == 0:
                out.append((r.x, r.y, r.w, r.h))
        return out
    except Exception:
        return []


def _window_top_border(win) -> int:
    """Alto en px del marco superior (title bar + borde) de la ventana, via
    SDL_GetWindowBordersSize. Se consulta con la ventana AUN con bordes: es el
    desplazamiento que hay que compensar al pasar a frameless (subir la ventana
    ese alto). Cae a 31 (title bar tipica a 100%% DPI en Windows) si SDL no ayuda."""
    sdl = _sdl_lib()
    if sdl is not None:
        try:
            sdl.SDL_GetWindowFromID.restype = ctypes.c_void_p
            sdl.SDL_GetWindowFromID.argtypes = [ctypes.c_uint32]
            wptr = sdl.SDL_GetWindowFromID(ctypes.c_uint32(win.id))
            top = ctypes.c_int(); left = ctypes.c_int()
            bottom = ctypes.c_int(); right = ctypes.c_int()
            sdl.SDL_GetWindowBordersSize.argtypes = \
                [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
            rc = sdl.SDL_GetWindowBordersSize(wptr, ctypes.byref(top), ctypes.byref(left),
                                              ctypes.byref(bottom), ctypes.byref(right))
            if rc == 0 and top.value > 0:
                return top.value
        except Exception:
            pass
    return 31


def _global_mouse() -> tuple[int, int] | None:
    """Posicion absoluta del cursor en el escritorio (px), via SDL. Es
    independiente de la ventana, asi arrastrar no se realimenta cuando movemos la
    ventana bajo el puntero. None si SDL no coopera (el llamador no arrastra)."""
    sdl = _sdl_lib()
    if sdl is None:
        return None
    try:
        sdl.SDL_GetGlobalMouseState.argtypes = \
            [ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        sdl.SDL_GetGlobalMouseState.restype = ctypes.c_uint32
        x = ctypes.c_int(); y = ctypes.c_int()
        sdl.SDL_GetGlobalMouseState(ctypes.byref(x), ctypes.byref(y))
        return (x.value, y.value)
    except Exception:
        return None


def display_bounds(idx: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) del monitor idx (acotado a los disponibles). Si SDL no
    coopera, cae al monitor primario en (0,0)."""
    global _display_bounds_cache
    if _display_bounds_cache is None:
        _display_bounds_cache = _load_display_bounds()
    bounds = _display_bounds_cache
    if not bounds:
        w, h = pygame.display.get_desktop_sizes()[0]
        return (0, 0, w, h)
    return bounds[max(0, min(idx, len(bounds) - 1))]


class FallbackFont:
    """Renderiza texto eligiendo, por caracter, la primera fuente de la cadena
    que tenga ese glifo. Resuelve el caso de titulos con kanji/hangul/etc. que
    con una sola fuente saldrian como cajas o '?'. Cachea el ultimo render
    porque la metadata cambia rara vez."""

    def __init__(self, names, size, bold=False) -> None:
        self.fonts = []
        for name in names:
            # SysFont con un nombre inexistente NO falla: devuelve la fuente por
            # defecto de pygame (sin CJK), que taparia a las de mas abajo en la
            # cadena. Por eso solo se cargan las que realmente estan instaladas.
            if pygame.font.match_font(name) is None:
                continue
            try:
                f = pygame.freetype.SysFont(name, size, bold=bold)
            except Exception:
                continue   # p.ej. fuente bitmap: no admite negrita sintetica
            f.origin = True   # render_to posiciona por baseline -> alinea fuentes distintas
            self.fonts.append(f)
        if not self.fonts:   # nada instalado de la cadena: la de pygame, mejor que nada
            f = pygame.freetype.Font(None, size)
            f.origin = True
            self.fonts.append(f)
        self._cache_key = None
        self._cache_surf = None

    def _font_for(self, ch: str):
        for f in self.fonts:
            m = f.get_metrics(ch)
            if m and m[0] is not None:   # freetype devuelve None si falta el glifo
                return f
        return self.fonts[0]   # nadie lo tiene: caja de la primaria, mejor que nada

    def render(self, text: str, color) -> pygame.Surface:
        key = (text, color)
        if key == self._cache_key:
            return self._cache_surf

        # Agrupa caracteres consecutivos que usan la misma fuente.
        runs: list[tuple[str, object]] = []
        for ch in text:
            f = self._font_for(ch)
            if runs and runs[-1][1] is f:
                runs[-1] = (runs[-1][0] + ch, f)
            else:
                runs.append((ch, f))

        ascent = max((f.get_sized_ascender() for _, f in runs), default=1)
        descent = min((f.get_sized_descender() for _, f in runs), default=0)  # negativo
        advances = [sum(m[4] for m in f.get_metrics(run) if m) for run, f in runs]
        width = max(1, int(sum(advances)))
        height = max(1, int(ascent - descent))

        surf = pygame.Surface((width, height), pygame.SRCALPHA)
        x = 0.0
        for (run, f), adv in zip(runs, advances):
            f.render_to(surf, (int(x), ascent), run, color)
            x += adv

        self._cache_key, self._cache_surf = key, surf
        return surf


def to_rgba(surf: pygame.Surface) -> pygame.Surface:
    """Copia de surf en 32 bits con alfa por pixel. Reemplaza a convert_alpha(),
    que sin pygame.display.set_mode (aca la ventana es un pygame.Window con
    Renderer) no tiene formato de destino y falla. Una imagen sin alfa queda
    opaca: se pinta sobre negro opaco y el blit solo copia el RGB. Una con alfa
    se copia tal cual (pygame no mezcla sobre un destino de alfa 0: copia)."""
    out = pygame.Surface(surf.get_size(), pygame.SRCALPHA)
    if not surf.get_flags() & pygame.SRCALPHA:
        out.fill((0, 0, 0, 255))
    out.blit(surf, (0, 0))
    return out


class TextureCache:
    """Textura por "ranura", rehecha solo si cambia la Surface de origen.

    Los textos ya vienen cacheados como Surface (TextCache, FallbackFont), que
    devuelven el MISMO objeto mientras no cambien: se compara por identidad y se
    guarda una referencia, asi un id liberado no se confunde con uno nuevo.
    Subir una textura cuesta (rasterizar + copiar a la GPU): hacerlo en cada
    cuadro anularia la ganancia del Renderer."""

    def __init__(self, renderer: Renderer):
        self.renderer = renderer
        self._slots: dict[str, tuple[pygame.Surface, Texture]] = {}

    def get(self, slot: str, surf: pygame.Surface) -> Texture:
        hit = self._slots.get(slot)
        if hit is not None and hit[0] is surf:
            return hit[1]
        tex = Texture.from_surface(self.renderer, surf)
        self._slots[slot] = (surf, tex)
        return tex

    def blit(self, slot: str, surf: pygame.Surface, pos) -> None:
        """Dibuja surf (via su textura cacheada) con la esquina sup. izq. en pos."""
        x, y = pos
        self.get(slot, surf).draw(dstrect=(x, y, surf.get_width(), surf.get_height()))


class TextCache:
    """Cache de textos renderizados por "ranura" (HUD, linea de atajos...).

    Cada ranura recuerda su ultimo (fuente, texto, color) y la surface
    resultante: solo se vuelve a llamar a font.render si algo de eso cambio.
    La fuente entra en la clave por identidad: theme.font() crea objetos nuevos
    al cambiar la escala de UI, asi que eso invalida solo. El idioma, el keymap
    o fb2k cambian el texto, y tambien invalidan solo."""

    def __init__(self):
        self._slots: dict[str, tuple[tuple, pygame.Surface]] = {}

    def render(self, slot: str, font, text: str, color) -> pygame.Surface:
        key = (font, text, tuple(color))   # font: se compara por identidad
        hit = self._slots.get(slot)
        if hit is not None and hit[0] == key:
            return hit[1]
        surf = font.render(text, True, color)
        self._slots[slot] = (key, surf)
        return surf


def draw_metadata_bar(renderer, textures, font, w, info) -> None:
    """Barra de "now playing" pegada al borde superior. info: MediaInfo.
    font es un FallbackFont (soporta glifos no latinos: kanji, hangul...).

    Muestra TODO lo que extrae el monitor (titulo, artista, album y estado de
    reproduccion) para verificar que llega completo; puede desbordar la ventana,
    no importa: es una barra de diagnostico, no la version final."""
    bar_h = px(META_BAR_H)
    renderer.draw_color = META_BG
    renderer.fill_rect((0, 0, w, bar_h))
    # Cada campo se incluye solo si existe; ninguno es obligatorio.
    parts = [p for p in (info.title, info.artist, info.album_title) if p]
    if info.playback_status:
        parts.append(f"[{info.playback_status}]")
    if not parts:
        return
    label = "  -  ".join(parts)
    color = META_TEXT if info.is_playing else META_TEXT_PAUSED
    text = font.render(label, color)
    x = max(px(8), (w - text.get_width()) // 2)
    y = (bar_h - text.get_height()) // 2
    textures.blit("meta", text, (x, y))


def thumb_box(w, h, scale: float = 1.0) -> int:
    """Lado del recuadro donde entra la caratula. El tamano "natural" se acota a
    THUMB_MIN/MAX_PX y luego se multiplica por `scale` (permite reducirlo por
    debajo del minimo natural a voluntad). Como el vinilo y el radio del circulo
    se derivan de este lado, escalarlo aca los reduce a todos en cascada."""
    natural = max(px(THUMB_MIN_PX), min(int(min(w, h) * THUMB_FRACTION), px(THUMB_MAX_PX)))
    return max(1, int(natural * scale))


def fit_within(orig_size, box) -> tuple[int, int]:
    """Tamano que conserva el aspecto y cabe en un cuadrado de lado box."""
    ow, oh = orig_size
    scale = min(box / ow, box / oh)
    return max(1, int(ow * scale)), max(1, int(oh * scale))


def _rounded_mask(size, radius, ss=4) -> pygame.Surface:
    """Mascara blanca con esquinas redondeadas, suavizada por supersampling."""
    w, h = size
    big = pygame.Surface((w * ss, h * ss), pygame.SRCALPHA)
    pygame.draw.rect(big, (255, 255, 255, 255), big.get_rect(), border_radius=radius * ss)
    return pygame.transform.smoothscale(big, (w, h))


def round_corners(surf, radius) -> pygame.Surface:
    """Devuelve una copia de surf con las esquinas redondeadas (bordes suaves)."""
    out = to_rgba(surf)
    mask = _rounded_mask(out.get_size(), radius)
    out.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
    return out


def build_art_panel(art_surf, box) -> pygame.Surface:
    """Caratula escalada + esquinas redondeadas, montada sobre un marco
    redondeado (fondo THUMB_BACKDROP + borde THUMB_BORDER). Se rehace solo
    cuando cambia la imagen o el tamano de ventana, no por frame."""
    aw, ah = fit_within(art_surf.get_size(), box)
    art = pygame.transform.smoothscale(art_surf, (aw, ah))
    art = round_corners(art, max(1, int(min(aw, ah) * THUMB_RADIUS_FRAC)))

    m = px(THUMB_MARGIN)
    pw, ph = aw + 2 * m, ah + 2 * m
    pr = max(1, int(min(pw, ph) * THUMB_RADIUS_FRAC))
    ss = 4
    big = pygame.Surface((pw * ss, ph * ss), pygame.SRCALPHA)
    pygame.draw.rect(big, THUMB_BACKDROP, big.get_rect(), border_radius=pr * ss)
    pygame.draw.rect(big, THUMB_BORDER, big.get_rect(),
                     width=px(THUMB_BORDER_W) * ss, border_radius=pr * ss)
    panel = pygame.transform.smoothscale(big, (pw, ph))

    panel.blit(art, (m, m))
    return panel


def make_vinyl(diameter, ss=2) -> pygame.Surface:
    """Disco de vinilo: cuerpo + surcos + label central + brillo aditivo (que
    hace visible el giro). Renderizado a ss veces y reducido, para bordes
    suaves. Cacheado por diametro."""
    d = diameter
    big = d * ss
    surf = pygame.Surface((big, big), pygame.SRCALPHA)
    c = big // 2
    r = c - 1
    pygame.draw.circle(surf, VINYL_BODY, (c, c), r)

    step = max(2, int(r * 0.028))
    for gr in range(int(r * 0.34), r, step):
        pygame.draw.circle(surf, VINYL_GROOVE, (c, c), gr, ss)

    pygame.draw.circle(surf, VINYL_LABEL, (c, c), int(r * 0.33))
    pygame.draw.circle(surf, VINYL_BODY, (c, c), max(2, int(r * 0.02)))  # agujero del eje

    # Brillo: dos barras opuestas, difuminadas por reduccion/ampliacion. En
    # BLEND_RGB_ADD el alpha del destino no cambia, asi que fuera del disco
    # (alpha 0) el brillo no aparece: se recorta solo al circulo.
    sheen = pygame.Surface((big, big), pygame.SRCALPHA)
    bar_w = max(1, int(big * 0.09))
    for ang in (0.5, 0.5 + math.pi):
        dx, dy = math.cos(ang) * r, math.sin(ang) * r
        pygame.draw.line(sheen, VINYL_SHEEN, (c - dx, c - dy), (c + dx, c + dy), bar_w)
    blur = max(4, big // 6)
    sheen = pygame.transform.smoothscale(pygame.transform.smoothscale(sheen, (blur, blur)), (big, big))
    surf.blit(sheen, (0, 0), special_flags=pygame.BLEND_RGB_ADD)

    return pygame.transform.smoothscale(surf, (d, d))


class ViewState:
    """Estado de la vista que NO vive en el Engine (es pura presentacion).
    Lo comparten los atajos de teclado, el panel de configuracion y el codigo
    de dibujo: una unica fuente de verdad para que no se desincronicen."""

    def __init__(self, show_metadata: bool, thumb_mode: int, max_bar_height: float,
                 enabled_viz: dict[str, bool], circle_radius_mult: float = 1.1,
                 circle_max_height: float = 100.0, circle_center: float = 50.0,
                 circle_gradient_mode: str = "rgb",
                 vinyl_scale: float = 1.0, bars_gradient_mode: str = "solid",
                 bars_gradient_scope: str = "channel", bars_use_cover: bool = False,
                 circle_use_cover: bool = False, bars_cover_2col: str = "gradient",
                 circle_symmetric: bool = False,
                 color_lo: tuple = (90, 200, 250), color_hi: tuple = (250, 130, 110),
                 color_mid: tuple = (185, 125, 230), color_use_mid: bool = False,
                 colors_gradient_mode: str = "rgb",
                 bars_use_custom: bool = False, circle_use_custom: bool = False,
                 fullscreen_display: int = 0, palette_strict: bool = True,
                 palette_relaxed: bool = True, palette_default_fallback: bool = True,
                 frameless: bool = False, always_on_top: bool = False,
                 show_hud: bool = True, show_keybinds: bool = True,
                 hud_source: bool = True, hud_rate: bool = True,
                 hud_channels: bool = True, hud_analysis: bool = True,
                 hud_ballistics: bool = True, hud_fps: bool = True):
        self.show_metadata = show_metadata
        self.thumb_mode = thumb_mode
        # Tope de altura de las barras verticales, como % del alto de la pantalla.
        self.max_bar_height = max_bar_height
        # Que visualizaciones estan activas, por id. El visualizador dibuja todas
        # las activas (superpuestas); el panel de configuracion las alterna.
        self.enabled_viz = enabled_viz
        # Multiplicador del radio interior del circulo de barras (x el radio del
        # vinilo). Ajustable en caliente desde el panel.
        self.circle_radius_mult = circle_radius_mult
        # Tope de largo de las barras del circulo, como % del espacio disponible.
        # Independiente de max_bar_height: el circulo tiene menos recorrido radial
        # y compartir el limite le recortaria demasiado el rango de movimiento.
        self.circle_max_height = circle_max_height
        # Altura del centro del conjunto disco+caratula+circulo de barras, como % del
        # alto de la ventana (0 = abajo, 100 = arriba, 50 = mitad). Mueve a los tres
        # en bloque; el vinilo, la caratula y el anillo comparten centro.
        self.circle_center = circle_center
        # Modo de degradado del circulo (rgb/warm/cool/oklab). Ajustable en vivo.
        self.circle_gradient_mode = circle_gradient_mode
        # Multiplicador del tamano del vinilo. Cascada: reduce el vinilo, la
        # caratula y el radio interior del circulo (todos derivan de thumb_box).
        self.vinyl_scale = vinyl_scale
        # Color de las barras verticales: modo (solid/rgb/warm/cool/oklch) y
        # alcance del degradado (channel = por canal, span = de extremo a extremo).
        self.bars_gradient_mode = bars_gradient_mode
        self.bars_gradient_scope = bars_gradient_scope
        # Usar la paleta de la caratula en vez de los colores por defecto, por
        # visualizacion. La cantidad de colores extraidos define el mapeo.
        self.bars_use_cover = bars_use_cover
        self.circle_use_cover = circle_use_cover
        # Caratula con 2 colores en barras: mezclarlos (gradient) o uno por canal (split).
        self.bars_cover_2col = bars_cover_2col
        # Circulo: color por posicion (simetrico, sin costura) en vez de por banda.
        self.circle_symmetric = circle_symmetric
        # Colores base del modo normal (no caratula). color_lo/color_hi son los dos
        # extremos del degradado (grave/L y agudo/R); son tuplas RGB. color_mid es
        # un 3er color opcional (punto medio) que solo aplica con color_use_mid y en
        # modo degradado (en barras solidas no; el circulo siempre es degradado).
        # colors_gradient_mode es el modo del degradado de la barra de PREVIEW de la
        # pestana de colores; no toca el modo que elige cada visualizacion.
        self.color_lo = color_lo
        self.color_hi = color_hi
        self.color_mid = color_mid
        self.color_use_mid = color_use_mid
        self.colors_gradient_mode = colors_gradient_mode
        # Por visualizacion: si su fallback (cuando la caratula no aporta) usa los
        # colores personalizados en vez de los de por defecto. La caratula, si esta
        # activa y da colores utiles, siempre manda sobre ambos.
        self.bars_use_custom = bars_use_custom
        self.circle_use_custom = circle_use_custom
        # Indice del monitor al que se ancla la pantalla completa (F11).
        self.fullscreen_display = fullscreen_display
        # Filtros del extractor de color de la caratula, cada uno on/off desde el
        # panel (ver extract_palette): 1er filtro estricto, 2do filtro (fallback
        # permisivo) y el fallback por defecto. Con este ultimo apagado el motor
        # pinta con los colores crudos extraidos, por mas inutilizables que sean.
        self.palette_strict = palette_strict
        self.palette_relaxed = palette_relaxed
        self.palette_default_fallback = palette_default_fallback
        # Ventana sin bordes (frameless windowed). Se aplica quitando el marco in
        # situ y estirando la ventana hacia arriba para recuperar el alto de la
        # title bar (en frameless Windows no permite redimensionar, asi que ese
        # alto se compensa). Sin title bar la ventana se arrastra a mano. F11
        # (pantalla completa) es un estado aparte que manda sobre este.
        self.frameless = frameless
        # Ventana siempre encima del resto (always-on-top). Independiente del
        # marco y de la pantalla completa; se reasigna tras recrear la ventana.
        self.always_on_top = always_on_top
        # HUD de datos (esquina sup. izq.): show_hud es el interruptor maestro de
        # toda la linea (fuente + Hz/canales/analisis/ballistics/fps) y cada
        # hud_* alterna un valor concreto dentro de ella. show_keybinds controla,
        # aparte, la linea de ayuda con los atajos de teclado.
        self.show_hud = show_hud
        self.show_keybinds = show_keybinds
        self.hud_source = hud_source
        self.hud_rate = hud_rate
        self.hud_channels = hud_channels
        self.hud_analysis = hud_analysis
        self.hud_ballistics = hud_ballistics
        self.hud_fps = hud_fps


def main() -> None:
    # Los flags de configuracion usan default=SUPPRESS: si no se pasan, NO
    # aparecen en args. Asi se distingue "el usuario lo puso" de "quedo en el
    # default", que es lo que permite la precedencia flag > archivo > default.
    # El `dest` de cada uno coincide con la clave del esquema en config.py.
    S = argparse.SUPPRESS
    ap = argparse.ArgumentParser()
    # Solo se pueden pedir fuentes compatibles con este SO (Windows+Generic o
    # Linux+Generic). available_sources(True) las lista incluyendo fb2k (pedirla
    # por --source la habilita); el resto del gate de fb2k no aplica al flag.
    ap.add_argument("--source", default=S, choices=config.available_sources(True))
    ap.add_argument("--enable-fb2k", dest="fb2k_enabled", action="store_true", default=S,
                     help="habilita foobar2000 (fb2k) como fuente. Es de nicho y "
                          "levanta su propio servidor WebSocket, por eso queda oculta "
                          "por defecto; --source fb2k tambien la habilita")
    ap.add_argument("--attack-ms", dest="attack_ms", type=float, default=S)
    ap.add_argument("--decay-ms", dest="decay_ms", type=float, default=S)
    ap.add_argument("--bands", dest="n_bands", type=int, default=S, help="solo para --dist log")
    ap.add_argument("--dist", dest="distribution", default=S, choices=["log", "octaves"])
    ap.add_argument("--note-lo", dest="note_lo", default=S)
    ap.add_argument("--note-hi", dest="note_hi", default=S)
    ap.add_argument("--bpo", dest="bands_per_octave", type=int, default=S, help="bandas por octava")
    ap.add_argument("--tuning", type=float, default=S)
    ap.add_argument("--max-bar-height", dest="max_bar_height", type=float, default=S,
                     help="altura maxima de las barras, como %% del alto de la pantalla (0-100)")
    ap.add_argument("--circle-radius-mult", dest="circle_radius_mult", type=float, default=S,
                     help="radio interior del circulo de barras, como multiplo del radio "
                          "del vinilo central (1.0-3.0)")
    ap.add_argument("--circle-max-height", dest="circle_max_height", type=float, default=S,
                     help="largo maximo de las barras del circulo, como %% del espacio "
                          "disponible hasta el borde (0-100)")
    ap.add_argument("--circle-center", dest="circle_center", type=float, default=S,
                     help="altura del centro del disco+caratula+circulo, como %% del "
                          "alto de la ventana (0 = abajo, 100 = arriba, 50 = mitad)")
    ap.add_argument("--circle-gradient", dest="circle_gradient_mode", default=S, choices=GRADIENT_MODES,
                     help="modo de degradado del circulo: rgb (medio gris), warm "
                          "(via verde/amarillo), cool (via magenta), oklch (perceptual)")
    ap.add_argument("--vinyl-scale", dest="vinyl_scale", type=float, default=S,
                     help="multiplicador del tamano del vinilo (y en cascada de la "
                          "caratula y el radio del circulo); 0.3-1.0")
    ap.add_argument("--bars-gradient", dest="bars_gradient_mode", default=S, choices=BARS_GRADIENT_MODES,
                     help="color de las barras verticales: solid (por canal) o un "
                          "degradado (rgb/warm/cool/oklch)")
    ap.add_argument("--bars-scope", dest="bars_gradient_scope", default=S, choices=BARS_SCOPES,
                     help="alcance del degradado de barras: channel (grave->agudo por "
                          "canal) o span (grave L -> grave R, todo el ancho)")
    # No-config: argumentos de arranque, no se persisten.
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--seconds", type=float, default=0.0, help="0 = infinito")
    ap.add_argument("--no-config", action="store_true",
                     help="no leer ni escribir el archivo de configuracion (arranque limpio)")
    args = ap.parse_args()

    # Solo se validan los flags realmente pasados (con SUPPRESS, los ausentes no
    # existen en args). Los valores del archivo se sanean aparte, sin abortar.
    if hasattr(args, "max_bar_height") and not 0.0 <= args.max_bar_height <= 100.0:
        ap.error("--max-bar-height debe estar entre 0 y 100")
    if hasattr(args, "circle_radius_mult") and not 1.0 <= args.circle_radius_mult <= 3.0:
        ap.error("--circle-radius-mult debe estar entre 1.0 y 3.0")
    if hasattr(args, "circle_max_height") and not 0.0 <= args.circle_max_height <= 100.0:
        ap.error("--circle-max-height debe estar entre 0 y 100")
    if hasattr(args, "circle_center") and not 0.0 <= args.circle_center <= 100.0:
        ap.error("--circle-center debe estar entre 0 y 100")
    if hasattr(args, "vinyl_scale") and not 0.3 <= args.vinyl_scale <= 1.0:
        ap.error("--vinyl-scale debe estar entre 0.3 y 1.0")

    # Merge de precedencia: DEFAULTS < archivo guardado < flags explicitos.
    file_cfg = {} if args.no_config else config.load()
    cli = {k: getattr(args, k) for k in config.DEFAULTS if hasattr(args, k)}
    eff = {**config.DEFAULTS, **file_cfg, **cli}
    config.sanitize(eff)
    # Idioma de la UI: estado global del proceso. Se fija antes de construir el
    # panel; HUD y linea de atajos leen t() en vivo cada cuadro.
    i18n.set_language(eff["language"])

    pygame.init()
    pygame.freetype.init()
    # Escala de UI (HiDPI): se detecta con el video ya inicializado y antes de
    # crear la ventana, para que su tamano inicial tambien escale. Acotado al
    # escritorio por si la escala es grande y la pantalla chica.
    theme.init_scale(eff["ui_scale"])
    desk_w, desk_h = pygame.display.get_desktop_sizes()[0]
    win_size = (min(px(1000), int(desk_w * 0.9)), min(px(560), int(desk_h * 0.9)))
    # Ventana + Renderer de SDL (4.1 de OPTIMIZACION.md): todo se dibuja en la
    # GPU (rectangulos, cuadrilateros y texturas). No hay display surface: la
    # ventana es un pygame.Window y el mismo objeto sirve para togglear borde,
    # moverla, redimensionarla y pasar a pantalla completa (no se recrea nunca).
    # Rotar/escalar texturas con filtro lineal (el vinilo girando): sin esto SDL
    # usa vecino mas cercano y el disco se ve dentado.
    os.environ.setdefault("SDL_RENDER_SCALE_QUALITY", "1")
    win = pygame.Window("audioviz", win_size, resizable=True)
    # vsync apagado: el ritmo lo sigue marcando clock.tick(fps), igual que antes
    # (las ballistics se derivan del fps medido).
    renderer = Renderer(win, vsync=False)
    textures = TextureCache(renderer)   # textos del HUD, atajos y now-playing
    clock = pygame.time.Clock()
    # Fuentes: el HUD (solo ASCII) se pide cada cuadro a theme.font(), que la
    # cachea por tamano; la del now-playing (cualquier idioma) se rehace solo si
    # cambia la escala de UI (ver meta_font()).
    meta_font_cache: list = [None, None]   # [tamano en px, FallbackFont]

    def meta_font() -> FallbackFont:
        size = px(META_FONT_SIZE)
        if meta_font_cache[0] != size:
            meta_font_cache[:] = [size, FallbackFont(META_FONT_CHAIN, size, bold=True)]
        return meta_font_cache[1]

    engine = Engine(source=eff["source"], fps=args.fps, attack_ms=eff["attack_ms"],
                    decay_ms=eff["decay_ms"], n_bands=eff["n_bands"],
                    distribution=eff["distribution"], note_lo=eff["note_lo"],
                    note_hi=eff["note_hi"], bands_per_octave=eff["bands_per_octave"],
                    tuning=eff["tuning"], fb2k_enabled=eff["fb2k_enabled"])

    # Parpadeo rojo del nombre de la fuente cuando el motor cae a un fallback.
    # arm_source_flash marca hasta cuando dura el aviso; on_fallback lo dispara
    # en los cambios en caliente (atajo/panel). El arranque no pasa por el
    # callback (aun no existia), asi que lo detectamos comparando lo pedido con
    # lo que quedo activo.
    source_flash_until = 0.0

    # Textos del HUD y de la ayuda: se renderizan solo si cambian (ver TextCache).
    # Los fps se muestran redondeados y se refrescan HUD_FPS_REFRESH_S, no en
    # cada cuadro: si no, el texto cambiaria casi siempre y la cache no serviria.
    hud_text = TextCache()
    hud_fps_shown = 0.0
    hud_fps_next = 0.0

    def arm_source_flash(*_):
        nonlocal source_flash_until
        source_flash_until = pygame.time.get_ticks() / 1000.0 + SOURCE_FLASH_SECS

    engine.on_fallback = arm_source_flash
    if engine.source_name != eff["source"]:
        arm_source_flash()

    # La metadata y la caratula las provee un unico monitor local, ajeno al motor
    # de audio: en Windows se suscribe a los eventos de la sesion multimedia de
    # winrt y en Linux a las senales MPRIS por D-Bus (audioviz/metadata/); en
    # otros SO todavia no hay backend y devuelve None. read()/read_thumbnail() nunca bloquean el frame ni afectan al resto
    # del visualizador si no hay nada reproduciendo.
    media_monitor = create_media_monitor()
    if media_monitor:
        media_monitor.start()
    # C cicla 4 vistas: (caratula+disco, solo disco, solo caratula, nada).
    # Cada estado dice si se dibuja el vinilo y/o la caratula.
    THUMB_MODES = [(True, True), (True, False), (False, True), (False, False)]
    # Claves i18n (una por vista); el panel las traduce al idioma vigente.
    THUMB_MODE_LABELS = ["thumb_disc_cover", "thumb_disc", "thumb_cover", "thumb_none"]

    # Visualizaciones del espectro. Cada una se dibuja si esta activa; el estado
    # de activacion vive en la vista y lo alterna el panel de configuracion.
    visualizations = build_visualizations()
    # Arranca con el default de cada visualizacion y lo pisa con lo guardado
    # (solo ids conocidos: ignoramos entradas viejas de visualizaciones que ya no
    # existen). Los flags no tocan enabled_viz; solo el panel/archivo.
    enabled_viz = {v.id: v.default_on for v in visualizations}
    for vid, on in (eff.get("enabled_viz") or {}).items():
        if vid in enabled_viz:
            enabled_viz[vid] = bool(on)

    # thumb_mode acotado por si el archivo trae un indice fuera de rango.
    thumb_mode = max(0, min(int(eff["thumb_mode"]), len(THUMB_MODES) - 1))

    view = ViewState(show_metadata=bool(eff["show_metadata"]), thumb_mode=thumb_mode,
                     max_bar_height=eff["max_bar_height"], enabled_viz=enabled_viz,
                     circle_radius_mult=eff["circle_radius_mult"],
                     circle_max_height=eff["circle_max_height"],
                     circle_center=eff["circle_center"],
                     circle_gradient_mode=eff["circle_gradient_mode"],
                     vinyl_scale=eff["vinyl_scale"],
                     bars_gradient_mode=eff["bars_gradient_mode"],
                     bars_gradient_scope=eff["bars_gradient_scope"],
                     bars_use_cover=bool(eff["bars_use_cover"]),
                     circle_use_cover=bool(eff["circle_use_cover"]),
                     bars_cover_2col=eff["bars_cover_2col"],
                     circle_symmetric=bool(eff["circle_symmetric"]),
                     color_lo=tuple(eff["color_lo"]), color_hi=tuple(eff["color_hi"]),
                     color_mid=tuple(eff["color_mid"]),
                     color_use_mid=bool(eff["color_use_mid"]),
                     colors_gradient_mode=eff["colors_gradient_mode"],
                     bars_use_custom=bool(eff["bars_use_custom"]),
                     circle_use_custom=bool(eff["circle_use_custom"]),
                     fullscreen_display=int(eff["fullscreen_display"]),
                     palette_strict=bool(eff["palette_strict"]),
                     palette_relaxed=bool(eff["palette_relaxed"]),
                     palette_default_fallback=bool(eff["palette_default_fallback"]),
                     frameless=bool(eff["frameless"]),
                     always_on_top=bool(eff["always_on_top"]),
                     show_hud=bool(eff["show_hud"]),
                     show_keybinds=bool(eff["show_keybinds"]),
                     hud_source=bool(eff["hud_source"]),
                     hud_rate=bool(eff["hud_rate"]),
                     hud_channels=bool(eff["hud_channels"]),
                     hud_analysis=bool(eff["hud_analysis"]),
                     hud_ballistics=bool(eff["hud_ballistics"]),
                     hud_fps=bool(eff["hud_fps"]))
    def persist_config() -> None:
        """Vuelca el estado vivo al archivo (salvo --no-config). Best-effort:
        config.save degrada en silencio si no puede escribir. Lo usan el cierre
        del panel y el cambio de fuente (que ocurre tambien fuera del panel)."""
        if not args.no_config:
            config.save(config.snapshot(view, engine))

    # on_source_change: la fuente puede cambiar desde el panel o por atajo, y en
    # ambos casos queremos guardarla al instante, sin esperar al cierre del panel.
    panel = SettingsPanel(engine, view, THUMB_MODE_LABELS, visualizations,
                          on_source_change=persist_config)
    # Cache: el hilo del socket solo entrega bytes crudos; decodificar a
    # Surface y subirla como textura se hace aca, en el hilo principal, y solo
    # cuando cambian los bytes.
    thumb_raw = None
    thumb_surface: pygame.Surface | None = None
    art_tex: Texture | None = None                # caratula + marco ya compuestos, en la GPU
    art_tex_for: tuple | None = None              # (box, escala) para los que se compuso
    vinyl_tex: Texture | None = None              # disco sin rotar (la GPU lo rota), por diametro
    vinyl_diam: int | None = None
    # Panel de configuracion: sigue dibujando con pygame.draw sobre una Surface
    # (widgets, picker de color) y se sube como textura solo mientras esta abierto.
    panel_surf: pygame.Surface | None = None
    vinyl_angle = 0.0                              # se acumula solo mientras hay play
    cover_palette: list | None = None             # 1..3 colores de la caratula actual

    def extract_cover_palette(surf):
        """extract_palette con los flags vivos de los filtros (panel de ajustes)."""
        return extract_palette(surf, strict=view.palette_strict,
                               relaxed=view.palette_relaxed,
                               default_fallback=view.palette_default_fallback)

    def palette_flags():
        return (view.palette_strict, view.palette_relaxed, view.palette_default_fallback)

    applied_palette_flags = palette_flags()   # flags con los que se extrajo la paleta

    # Tecla fija por fuente (1/2/3/4). Solo se mapean las compatibles con este SO:
    # en Linux las teclas de loopback/fb2k/mic quedan inertes (no existen esas
    # fuentes) y en Windows la de pipewire. fb2k (tecla 2) ademas esta gateada por
    # su toggle (ver mas abajo). loopback y pipewire comparten la tecla 1 -- son la
    # "captura de la salida del sistema" de cada SO y nunca coexisten (una es de
    # Windows, la otra de Linux), asi que is_available deja solo la que aplica.
    # Igual fb2k (Windows) y alsatap (Linux) comparten la 2: las dos reciben el
    # audio directo del reproductor en vez de capturar la salida del sistema.
    SOURCE_KEYS = [(pygame.K_1, "1", "loopback"), (pygame.K_1, "1", "pipewire"),
                   (pygame.K_2, "2", "fb2k"), (pygame.K_2, "2", "alsatap"),
                   (pygame.K_3, "3", "mic"), (pygame.K_4, "4", "tone")]
    keymap = {key: name for key, _, name in SOURCE_KEYS if is_available(name)}
    running = True
    elapsed = 0.0

    # F11 alterna pantalla completa. Guardamos el tamano de la ventana (que el
    # usuario pudo haber redimensionado) para restaurarlo al volver.
    fullscreen = False
    windowed_size = win.size
    applied_display = view.fullscreen_display   # monitor que ya esta aplicado

    # Estado del modo frameless-windowed (distinto de la pantalla completa):
    #   frameless_applied  -> si la ventana esta ahora mismo sin bordes en modo
    #                         ventana (con la compensacion de alto aplicada).
    #   frameless_top      -> px que subimos la ventana al entrar; se revierten al
    #                         salir (SDL_GetWindowBordersSize da 0 ya sin marco,
    #                         asi que hay que recordar el valor con el que entramos).
    # El arrastre manual (no hay title bar) usa la posicion global del cursor.
    frameless_applied = False
    frameless_top = 31
    dragging = False
    drag_offset = (0, 0)

    def clamp_display(idx: int) -> int:
        return max(0, min(idx, pygame.display.get_num_displays() - 1))

    def set_frameless(on: bool) -> None:
        # Quita/pone el marco IN SITU (la ventana no se recrea: el Renderer sigue
        # valido y cambiar win.size redimensiona su area de dibujo). Al entrar, sube la ventana
        # y la agranda 'top' px para que el area dibujable ocupe donde estaba la
        # title bar; al salir revierte ese delta exacto (los arrastres horizontales
        # y verticales del usuario se conservan, solo deshacemos la compensacion).
        nonlocal frameless_applied, frameless_top
        if on == frameless_applied:
            return
        if on:
            top = _window_top_border(win)   # con la ventana AUN con bordes
            x, y = win.position
            w, h = win.size
            win.borderless = True
            win.size = (w, h + top)
            win.position = (x, y - top)
            frameless_top = top
            frameless_applied = True
        else:
            x, y = win.position
            w, h = win.size
            win.position = (x, y + frameless_top)
            win.size = (w, h - frameless_top)
            win.borderless = False
            frameless_applied = False

    def sync_on_top() -> None:
        # Aplica la preferencia always-on-top a la ventana actual. Idempotente y
        # sin efectos de geometria, asi que se puede llamar sin llevar la cuenta:
        # al togglear, al cerrar el panel y al entrar/salir de pantalla completa.
        win.always_on_top = view.always_on_top

    def enter_fullscreen(idx: int) -> int:
        # La misma ventana, sin bordes ni redimension y del tamano del monitor
        # elegido, MOVIDA a su esquina real (origen via SDL_GetDisplayBounds).
        # Equivale al viejo set_mode(NOFRAME) sin recrear la ventana ni el
        # Renderer (y sin perder sus texturas). Devuelve el indice aplicado.
        #
        # Fuera de Windows eso no alcanza: el WM (KWin, Mutter...) trata a una
        # ventana borderless comun como ventana normal y la recorta al area de
        # trabajo (queda el hueco del panel/taskbar). Ahi pedimos fullscreen de
        # escritorio real (_NET_WM_STATE_FULLSCREEN / xdg fullscreen, sin cambio
        # de modo). SDL elige el monitor segun donde este la ventana, asi que
        # primero la centramos en el monitor destino (saliendo antes de
        # fullscreen si ya lo estaba, para poder moverla).
        idx = clamp_display(idx)
        x, y, w, h = display_bounds(idx)
        if NATIVE_FULLSCREEN:
            win.set_windowed()
            ww, wh = win.size
            win.position = (x + max(0, (w - ww) // 2), y + max(0, (h - wh) // 2))
            win.set_fullscreen(desktop=True)
            return idx
        win.resizable = False
        win.borderless = True
        win.size = (w, h)
        win.position = (x, y)
        return idx

    def leave_fullscreen() -> None:
        # Vuelve a ventana con bordes y redimensionable, con el tamano previo y
        # centrada en el monitor donde estaba la pantalla completa (si no, queda
        # en la esquina con la barra de titulo fuera de la pantalla).
        if NATIVE_FULLSCREEN:
            win.set_windowed()
        win.borderless = False
        win.resizable = True
        win.size = windowed_size
        mx, my, mw, mh = display_bounds(applied_display)
        ww, wh = windowed_size
        win.position = (mx + max(0, (mw - ww) // 2), my + max(0, (mh - wh) // 2))

    # Restaura la preferencia frameless guardada (arrancamos en ventana, no en
    # pantalla completa, asi que se aplica directo sobre la ventana con bordes).
    if view.frameless:
        set_frameless(True)
    sync_on_top()   # restaura la preferencia always-on-top guardada

    while running:
        # El guardado se dispara al CERRAR el panel: recordamos si estaba abierto
        # antes de procesar los eventos y comparamos despues. Cubre todas las vias
        # de cierre (TAB, ESC, clic fuera) sin tocar la logica interna del panel.
        panel_was_open = panel.open
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                running = False
                continue
            # Con un campo de texto del panel enfocado, el teclado es suyo: no
            # robamos TAB/F11 ni los atajos (se escribirian en vez de tipearse).
            editing = panel.editing
            # TAB abre/cierra el panel. El panel atiende sus propios clics (y el
            # ESC cuando esta abierto); si consume el evento, no lo tratamos como
            # atajo. Con el panel cerrado los atajos directos siguen intactos.
            if not editing and ev.type == pygame.KEYDOWN and ev.key == pygame.K_TAB:
                panel.toggle()
                continue
            # F11 alterna pantalla completa <-> ventana. Usamos borderless (una
            # ventana sin bordes del tamano del escritorio): conserva la
            # resolucion nativa del display y evita los glitches del cambio de
            # modo que trae FULLSCREEN real. Al entrar guardamos el tamano
            # actual; al salir lo restauramos como ventana redimensionable.
            if not editing and ev.type == pygame.KEYDOWN and ev.key == pygame.K_F11:
                fullscreen = not fullscreen
                if fullscreen:
                    # El tamano a restaurar es el de la ventana normal: si estamos
                    # en frameless le descontamos la compensacion de alto. El
                    # fullscreen es su propia ventana sin bordes (NOFRAME), asi que
                    # el estado frameless-windowed deja de estar aplicado.
                    w, h = win.size
                    windowed_size = (w, h - frameless_top) if frameless_applied else (w, h)
                    frameless_applied = False
                    dragging = False
                    applied_display = enter_fullscreen(view.fullscreen_display)
                    sync_on_top()
                else:
                    leave_fullscreen()
                    # Re-aplica la preferencia frameless sobre la ventana restaurada.
                    if view.frameless:
                        set_frameless(True)
                    sync_on_top()
                continue
            if panel.handle(ev, win.size):
                continue
            # Ventana sin bordes: arrastre manual (no hay title bar que agarrar).
            # Solo con el panel cerrado (si esta abierto, panel.handle ya se llevo
            # el clic arriba) y fuera de pantalla completa. La posicion global del
            # cursor evita realimentacion al mover la ventana bajo el puntero.
            if frameless_applied and not fullscreen:
                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    gm = _global_mouse()
                    if gm is not None:
                        wx, wy = win.position
                        drag_offset = (gm[0] - wx, gm[1] - wy)
                        dragging = True
                    continue
                if ev.type == pygame.MOUSEMOTION and dragging:
                    gm = _global_mouse()
                    if gm is not None:
                        win.position = (gm[0] - drag_offset[0], gm[1] - drag_offset[1])
                    continue
                if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1 and dragging:
                    dragging = False
                    continue
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    running = False
                elif ev.key in keymap:
                    src_name = keymap[ev.key]
                    # fb2k oculta = su tecla (2) queda inerte hasta habilitarla en
                    # el panel: no la ofrecemos y no arrancamos su servidor por un
                    # atajo. El resto de fuentes responden normal.
                    if src_name == "fb2k" and not engine.fb2k_enabled:
                        pass
                    # La tecla del modo actual es inerte: re-pedir la misma fuente
                    # recrearia el recurso (p.ej. el websocket de fb2k) sin soltar
                    # el anterior, provocando conflicto y bloqueo momentaneo.
                    elif src_name == engine.source_name:
                        pass
                    else:
                        try:
                            engine.set_source(src_name)     # hot-swap
                            persist_config()                # guarda la fuente elegida
                        except Exception as exc:
                            print(f"no se pudo cambiar de fuente: {exc}")
                # Parametros vivos: escribir la propiedad reconfigura el motor.
                elif ev.key == pygame.K_q:
                    engine.attack_ms = max(1.0, engine.attack_ms - 5)
                elif ev.key == pygame.K_a:
                    engine.attack_ms = engine.attack_ms + 5
                elif ev.key == pygame.K_w:
                    engine.decay_ms = max(0.0, engine.decay_ms - 5)
                elif ev.key == pygame.K_s:
                    engine.decay_ms = engine.decay_ms + 5
                elif ev.key == pygame.K_m:
                    view.show_metadata = not view.show_metadata
                elif ev.key == pygame.K_c:
                    view.thumb_mode = (view.thumb_mode + 1) % len(THUMB_MODES)
                elif ev.key == pygame.K_t:
                    view.always_on_top = not view.always_on_top
                    sync_on_top()
                    persist_config()   # guarda al instante (atajo fuera del panel)

        # El panel se acaba de cerrar: persistimos el estado (salvo --no-config).
        if panel_was_open and not panel.open:
            # Si se tocaron los filtros del extractor de color, re-extraemos la
            # paleta de la caratula actual en caliente (el k-means es barato y la
            # imagen ya esta decodificada; sin esto el cambio no se veria hasta la
            # proxima pista).
            if palette_flags() != applied_palette_flags:
                applied_palette_flags = palette_flags()
                if thumb_surface is not None:
                    cover_palette = extract_cover_palette(thumb_surface)
            # Cambio del modo frameless: se aplica al cerrar el panel, salvo en
            # pantalla completa (ahi se aplicara al salir de ella, con F11).
            if not fullscreen and view.frameless != frameless_applied:
                set_frameless(view.frameless)
            sync_on_top()   # el panel pudo togglear always-on-top
            persist_config()

        # Si el panel cambio el monitor de destino mientras estamos en pantalla
        # completa, movemos la ventana al nuevo monitor en caliente. (El panel no
        # mueve la ventana el mismo: lo aplica el bucle, que lleva el estado.)
        if fullscreen and view.fullscreen_display != applied_display:
            applied_display = enter_fullscreen(view.fullscreen_display)
            sync_on_top()

        frame = engine.poll()          # <- lo unico que la GUI le pide al motor
        renderer.draw_color = BG
        renderer.clear()
        w, h = win.size

        # Centro del conjunto disco+caratula+circulo: la X queda al medio; la Y la
        # controla circle_center como ALTURA (% del alto, 50 = mitad, el default de
        # siempre): mas alto sube el conjunto, mas bajo lo baja. Por eso invertimos
        # respecto al eje Y de pantalla (que crece hacia abajo). Se calcula una sola
        # vez y lo comparten el ctx del circulo y el vinilo/caratula, asi los tres se
        # mueven en bloque.
        center = (w // 2, int(h * (1.0 - view.circle_center / 100.0)))

        # El estado de reproduccion se lee SIEMPRE (aunque la barra este oculta
        # con M): controla el giro del vinilo. Sin metadata, el disco gira.
        now_playing = media_monitor.read() if media_monitor else None
        spinning = now_playing.is_playing if now_playing is not None else True

        # La barra de now-playing se DIBUJA despues (mas abajo), para que quede por
        # encima del circulo/vinilo y no la tape ninguna visualizacion. Aca solo
        # reservamos su alto para que el resto (HUD, ctx) sepa cuanto ocupa arriba.
        media_info = now_playing if view.show_metadata else None
        header_h = px(META_BAR_H) if media_info is not None else 0

        if frame is not None:
            # Geometria del vinilo central: la comparte el ctx para que las
            # visualizaciones (p.ej. el circulo) se ubiquen respecto al disco,
            # este visible o no. Misma cuenta que usa el bloque del vinilo.
            disc_radius = thumb_box(w, h, view.vinyl_scale) * VINYL_ART_RATIO / 2.0
            # Colores personalizados del usuario (grave/agudo + un 3er color medio
            # opcional). Cada visualizacion decide si los usa como fallback (cuando
            # la caratula no aporta), via su propio toggle. Los `colors` por defecto
            # son los historicos por canal, para quien no active lo personalizado.
            custom_colors = [view.color_lo, view.color_hi]
            custom_mid = view.color_mid if view.color_use_mid else None
            ctx = RenderContext(width=w, height=h, header_h=header_h,
                                max_height_frac=view.max_bar_height / 100.0,
                                colors=CH_COLORS, grid_color=GRID,
                                bars_gradient_mode=view.bars_gradient_mode,
                                bars_gradient_scope=view.bars_gradient_scope,
                                center=center, disc_radius=disc_radius,
                                circle_radius_mult=view.circle_radius_mult,
                                circle_max_height_frac=view.circle_max_height / 100.0,
                                circle_gradient_mode=view.circle_gradient_mode,
                                circle_symmetric=view.circle_symmetric,
                                cover_palette=cover_palette,
                                custom_colors=custom_colors,
                                custom_mid=custom_mid,
                                bars_use_cover=view.bars_use_cover,
                                circle_use_cover=view.circle_use_cover,
                                bars_use_custom=view.bars_use_custom,
                                circle_use_custom=view.circle_use_custom,
                                bars_cover_2col=view.bars_cover_2col)
            for viz in visualizations:
                if view.enabled_viz.get(viz.id):
                    viz.draw(renderer, frame, ctx)

        # Decodificamos la caratula SIEMPRE que cambien los bytes (aunque el arte
        # no se muestre): asi thumb_surface no queda viejo y la paleta de color
        # esta lista para las visualizaciones que la usen, este el disco visible
        # o no. El decode/extraccion solo ocurre en el cambio de bytes.
        if media_monitor:
            raw = media_monitor.read_thumbnail()
            if raw is not None and raw is not thumb_raw:
                thumb_raw = raw
                if raw is NO_ART:
                    # El servicio confirmo que la pista actual no tiene caratula:
                    # borramos lo que hubiera, no lo dejamos pegado de la anterior.
                    thumb_surface = art_tex = art_tex_for = None
                    cover_palette = None
                else:
                    try:
                        decoded = to_rgba(pygame.image.load(io.BytesIO(raw)))
                    except Exception:
                        decoded = None  # frame corrupto/incompleto: no tocamos lo que ya habia
                    if decoded is not None:
                        thumb_surface = decoded
                        art_tex = art_tex_for = None  # invalida el panel: hay imagen nueva
                        cover_palette = extract_cover_palette(decoded)  # 1..3 colores, o None

        # C cicla entre caratula+disco / solo disco / solo caratula / nada.
        show_vinyl, show_art = THUMB_MODES[view.thumb_mode]
        if show_vinyl or show_art:
            box = thumb_box(w, h, view.vinyl_scale)

            # Disco de fondo: textura cacheada por diametro; la GPU la rota en
            # cada cuadro (antes: rotozoom por CPU de toda la imagen).
            if show_vinyl:
                diam = int(box * VINYL_ART_RATIO)
                if vinyl_tex is None or diam != vinyl_diam:
                    vinyl_tex = Texture.from_surface(renderer, make_vinyl(diam))
                    vinyl_diam = diam
                if spinning:
                    vinyl_angle = (vinyl_angle + VINYL_SPIN_DPS * clock.get_time() / 1000.0) % 360.0
                # rotozoom giraba en sentido antihorario con angulo positivo; SDL gira
                # en sentido horario: se niega para conservar el sentido de giro.
                dst = pygame.Rect(0, 0, diam, diam)
                dst.center = center
                vinyl_tex.draw(dstrect=dst, angle=-vinyl_angle)

            # Caratula + marco encima (estaticos), solo si hay imagen. El panel
            # se rehace si la imagen cambio (invalidado arriba) o si cambio el
            # tamano de la ventana (box distinto).
            if show_art and thumb_surface is not None:
                # La clave incluye la escala de UI: el marco (px) cambia con ella.
                if art_tex is None or art_tex_for != (box, theme.scale()):
                    art_tex = Texture.from_surface(renderer, build_art_panel(thumb_surface, box))
                    art_tex_for = (box, theme.scale())
                dst = art_tex.get_rect()
                dst.center = center
                art_tex.draw(dstrect=dst)

        # Barra de now-playing: se pinta ahora, encima del circulo y el vinilo, para
        # que ninguna visualizacion la tape (su alto ya se reservo arriba en header_h).
        if media_info is not None:
            draw_metadata_bar(renderer, textures, meta_font(), w, media_info)

        # HUD de datos (esquina sup. izq.) y linea de ayuda con atajos. Ambos son
        # desactivables desde el panel (tabs "visual" y "datos"). Un cursor
        # vertical apila lo que este activo, asi la ayuda sube si el HUD esta oculto.
        font = theme.font(HUD_FONT_SIZE)
        hud_y = header_h + px(HUD_MARGIN)
        if view.show_hud:
            # El nombre de la fuente se dibuja aparte (puede parpadear en rojo
            # durante el aviso de fallback, ~3 veces por segundo) y el resto arranca
            # despues de el. Cada valor se incluye solo si su toggle esta activo.
            now_s = pygame.time.get_ticks() / 1000.0
            src_color = TEXT
            if now_s < source_flash_until and int(now_s * 6) % 2 == 0:
                src_color = SOURCE_FLASH_COLOR
            x = px(HUD_MARGIN)
            if view.hud_source:
                name_surf = hud_text.render("hud_source", font, engine.source_name, src_color)
                textures.blit("hud_source", name_surf, (x, hud_y))
                x += name_surf.get_width()
            if frame is not None:
                parts = []
                if view.hud_rate:
                    parts.append(f"{frame.sample_rate} Hz")
                if view.hud_channels:
                    parts.append(f"{frame.channels}ch")
                if view.hud_analysis:
                    parts.append(f"{engine.distribution} {engine.n_bands}b")
                if view.hud_ballistics:
                    parts.append(f"attack {engine.attack_ms:.0f}ms  decay {engine.decay_ms:.0f}ms")
                if view.hud_fps:
                    if now_s >= hud_fps_next:
                        hud_fps_shown = clock.get_fps()
                        hud_fps_next = now_s + HUD_FPS_REFRESH_S
                    parts.append(f"{hud_fps_shown:.0f} fps")
                rest = "".join(f"  |  {p}" for p in parts)
            else:
                rest = f"  |  {t('hud_waiting')}"
            if rest:
                textures.blit("hud_rest", hud_text.render("hud_rest", font, rest, TEXT), (x, hud_y))
            hud_y += px(HUD_LINE_H)
        if view.show_keybinds:
            # Teclas de fuente en el hint: solo las mapeadas en este SO (keymap) y,
            # de esas, fb2k solo si esta habilitada (su tecla queda inerte si no).
            # En Windows con fb2k: 1/2/3/4; sin ella: 1/3/4. En Linux: 1/2/4.
            # Se compara la FUENTE mapeada, no solo la tecla: loopback y pipewire
            # comparten la 1 y si no saldria dos veces ("1/1/4").
            src_keys = "/".join(lbl for key, lbl, name in SOURCE_KEYS
                                if keymap.get(key) == name
                                and (name != "fb2k" or engine.fb2k_enabled))
            keys_line = (f"{src_keys} {t('kb_source')}   Q/A attack   W/S decay   M metadata   "
                         f"C {t('kb_view')}   T on-top   F11 {t('kb_fullscreen')}   TAB config   ESC {t('kb_exit')}")
            textures.blit("keybinds", hud_text.render("keybinds", font, keys_line, GRID),
                          (px(HUD_MARGIN), hud_y))
        # Panel modal encima de todo, si esta abierto: se dibuja como siempre en
        # una Surface transparente del tamano de la ventana y se sube entera como
        # textura en cada cuadro (solo mientras esta abierto: hover, sliders y el
        # picker cambian con el mouse). Cerrado no cuesta nada.
        if panel.open:
            if panel_surf is None or panel_surf.get_size() != (w, h):
                panel_surf = pygame.Surface((w, h), pygame.SRCALPHA)
            panel_surf.fill((0, 0, 0, 0))
            panel.draw(panel_surf)
            Texture.from_surface(renderer, panel_surf).draw()
        renderer.present()

        dt = clock.tick(args.fps) / 1000.0
        elapsed += dt

        # CRITICO: alpha se deriva de tau Y del framerate. Si la GUI no alcanza
        # los fps nominales, el fps real miente y las ballistics se desvian.
        # Realimentamos el fps MEDIDO para que tau siga siendo el que pediste.
        real = clock.get_fps()
        if real > 1.0 and abs(real - engine.fps) > 2.0:
            engine.fps = real

        if args.seconds and elapsed > args.seconds:
            running = False

    engine.close()
    if media_monitor:
        media_monitor.stop()
    pygame.quit()


if __name__ == "__main__":
    main()
