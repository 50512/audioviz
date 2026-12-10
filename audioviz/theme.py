"""Paleta y medidas del panel de configuracion, en un solo lugar.

Las comparten el panel (settings_panel), los controles genericos (widgets) y el
selector de color (color_picker), asi que viven aca para no duplicarlas ni
generar dependencias cruzadas entre esos modulos. Alineadas con la paleta del
visualizador (fondo 14,14,18 / acento frio 90,200,250).

Escala de UI (pantallas HiDPI): todas las medidas de aca y las que estan
cableadas en los modulos de UI son LOGICAS (pensadas para 96 dpi / escala 100%).
Se pasan a pixeles reales con `px()` al momento de usarlas, y las fuentes se
piden con `font()`, que ya devuelve el tamano escalado. El factor sale de
`detect_scale()` (lo que el escritorio pide) o de un valor fijo elegido en el
panel; se cambia en caliente con `set_scale_setting()`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pygame

# --- colores -----------------------------------------------------------------
OVERLAY = (0, 0, 0, 150)          # oscurece el fondo para enfocar el modal
PANEL_BG = (22, 23, 30)
PANEL_BORDER = (70, 78, 104)
TITLE = (225, 225, 232)
LABEL = (150, 150, 165)
VALUE = (210, 212, 222)
TRACK = (44, 46, 58)
TRACK_FILL = (90, 200, 250)
KNOB = (214, 218, 232)
BTN_BG = (36, 38, 48)
BTN_HOVER = (52, 55, 68)
BTN_TEXT = (200, 202, 214)
TOGGLE_ON = (90, 200, 140)
TOGGLE_OFF = (66, 68, 82)
TOGGLE_KNOB = (232, 234, 242)
TAB_ACTIVE_BG = (52, 55, 68)     # pestana seleccionada
TAB_INACTIVE_BG = (28, 29, 38)   # pestanas de fondo
TAB_ACCENT = (90, 200, 250)      # subrayado de la pestana activa (acento frio)
TAB_TEXT_ON = (225, 225, 232)
TAB_TEXT_OFF = (140, 142, 156)
SWATCH_BORDER = (120, 128, 150)  # borde de los recuadros de color (swatch/preview)

# --- medidas -----------------------------------------------------------------
ROW_H = 34
TAB_H = 30
PAD = 16
LABEL_W = 124
PANEL_W = 576   # ancho pensado para que las 6 pestanas fijas + las de viz respiren


# --- escala de UI --------------------------------------------------------------
# Valores ofrecidos en el panel. 0 = automatico (lo que pida el escritorio).
SCALE_CHOICES = (0.0, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)
_SCALE_MIN, _SCALE_MAX = 0.5, 4.0

_setting = 0.0      # eleccion del usuario (0 = auto)
_auto = 1.0         # factor detectado del escritorio
_scale = 1.0        # factor vigente
_fonts: dict = {}   # (px, bold) -> pygame.font.Font


def _clamp(f: float) -> float:
    return max(_SCALE_MIN, min(_SCALE_MAX, f))


def _xft_scale() -> float | None:
    """Escala pedida por el escritorio a las apps X11 (y XWayland) via Xft.dpi.
    KDE Plasma la fija en 96 * escala cuando las apps X11 "se escalan solas"
    (el default en Plasma 6); GNOME y otros la publican igual via xsettings."""
    if shutil.which("xrdb") is None:
        return None
    try:
        out = subprocess.run(["xrdb", "-query"], capture_output=True, text=True,
                             timeout=1.0).stdout
    except Exception:
        return None
    for line in out.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Xft.dpi":
            try:
                return float(value.strip()) / 96.0
            except ValueError:
                return None
    return None


def _env_scale() -> float | None:
    """Pistas de escala de los toolkits (por si no hay Xft.dpi)."""
    for var in ("GDK_SCALE", "QT_SCALE_FACTOR"):
        try:
            value = float(os.environ.get(var, ""))
        except ValueError:
            continue
        if value > 0:
            return value
    return None


def _windows_scale() -> float:
    """Si el proceso NO declara ser DPI-aware, Windows ya agranda la ventana
    entera (bitmap): escalar aca lo duplicaria. Solo si es DPI-aware usamos el
    DPI del sistema."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        ctx = user32.GetThreadDpiAwarenessContext()
        if user32.GetAwarenessFromDpiAwarenessContext(ctx) <= 0:
            return 1.0   # DPI_AWARENESS_UNAWARE (o invalido): Windows escala solo
        return user32.GetDpiForSystem() / 96.0
    except Exception:
        return 1.0


def detect_scale() -> float:
    """Factor de escala que pide el escritorio. Requiere pygame.display ya
    inicializado (consulta el driver de video de SDL)."""
    try:
        driver = pygame.display.get_driver()
    except Exception:
        driver = ""
    if sys.platform.startswith("win"):
        return _clamp(_windows_scale())
    if driver == "wayland":
        # SDL2 nativo en Wayland no pide high-DPI: el compositor ya escala la
        # ventana entera. Escalar aca lo duplicaria.
        return 1.0
    if driver == "x11":
        return _clamp(_xft_scale() or _env_scale() or 1.0)
    return 1.0


def init_scale(setting: float) -> None:
    """Detecta la escala del escritorio y aplica la eleccion guardada. Llamar
    una vez, despues de pygame.init()."""
    global _auto
    _auto = detect_scale()
    set_scale_setting(setting)


def set_scale_setting(setting: float) -> None:
    """Fija la eleccion del usuario (0 = auto) y recalcula el factor vigente."""
    global _setting, _scale
    _setting = float(setting) if setting in SCALE_CHOICES else 0.0
    _scale = _auto if _setting == 0.0 else _clamp(_setting)
    _fonts.clear()


def scale_steps() -> list[float]:
    """Opciones del selector de escala en el orden en que se recorren: los
    valores fijos de menor a mayor, con Auto (0) intercalado en la posicion de
    la escala detectada. Asi, desde Auto, < y > llevan a los fijos mas cercanos
    (con 175% detectado: 150% <- Auto -> 200%), no a los extremos de la lista.
    El fijo igual a lo detectado se omite (Auto ya lo representa, y si no el
    primer paso no cambiaria nada), salvo que sea el elegido."""
    fixed = [v for v in SCALE_CHOICES[1:] if v != _auto or v == _setting]
    pos = sum(1 for v in fixed if v < _auto)
    return fixed[:pos] + [0.0] + fixed[pos:]


def get_scale_setting() -> float:
    return _setting


def auto_scale() -> float:
    return _auto


def scale() -> float:
    return _scale


def px(n) -> int:
    """Medida logica -> pixeles reales. Lo positivo nunca baja de 1 px."""
    v = int(round(n * _scale))
    return max(1, v) if n > 0 else v


def font(size: int, bold: bool = False) -> pygame.font.Font:
    """Fuente monoespaciada de la UI, ya escalada. Cacheada por tamano real."""
    key = (px(size), bold)
    f = _fonts.get(key)
    if f is None:
        f = _fonts[key] = pygame.font.SysFont("consolas", key[0], bold=bold)
    return f
