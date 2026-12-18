"""El motor. Es a esto a lo que se engancha la GUI.

Reparto de responsabilidades:

    Source  -> entrega audio crudo               (no sabe de FFT ni de pixeles)
    Engine  -> analiza y mantiene el estado      (no sabe de pixeles)
    GUI     -> dibuja y ofrece controles         (no sabe de sockets ni de WASAPI)

La GUI solo llama a poll(). Los parametros son propiedades vivas: escribirlas
reconfigura el motor en caliente, sin reiniciar nada.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .analysis import (DB_CEIL, DB_FLOOR, Smoother, bands_from_edges,
                       log_edges, octave_bands, spectra)
from .sources import AudioSource, available_sources


@dataclass(frozen=True)
class VizFrame:
    """Todo lo que la GUI necesita para dibujar un frame. Nada mas."""

    sample_rate: int
    channels: int
    bands_db: np.ndarray   # (channels, n_bands) dBFS, ya suavizado
    peaks_db: np.ndarray   # (channels,) dBFS, SIN suavizar (verdad cruda)
    centers: np.ndarray    # (n_bands,) centro de cada banda en Hz

    def normalized(self) -> np.ndarray:
        """bands_db mapeado a 0..1. Es lo que quieres para alturas de barra."""
        return np.clip((self.bands_db - DB_FLOOR) / (DB_CEIL - DB_FLOOR), 0.0, 1.0)


def make_source(name: str, **kw) -> AudioSource:
    if name == "fb2k":
        from .sources import Fb2kSource
        return Fb2kSource(**kw)
    if name == "loopback":
        from .sources import LoopbackSource
        return LoopbackSource(**kw)
    if name == "mic":
        from .sources import MicSource
        return MicSource(**kw)
    if name == "pipewire":
        from .sources import PipeWireSource
        return PipeWireSource(**kw)
    if name == "alsatap":
        from .sources import AlsaTapSource
        return AlsaTapSource(**kw)
    if name == "tone":
        from .sources import ToneSource
        return ToneSource(**kw)
    raise ValueError(f"fuente desconocida: {name!r}")


# Orden de fallback entre fuentes, filtrado por el SO actual: las fuentes de otro
# SO ni se intentan (en Linux no hay loopback/mic WASAPI que probar). Si la pedida
# no arranca (dispositivo inaccesible, endpoint en modo exclusivo, puerto
# ocupado...), se prueba la siguiente, y asi hasta 'tone': el fallback definitivo,
# siempre disponible en cualquier SO (es sintetico, no depende de hardware ni red).
SOURCE_ORDER = available_sources()


class Engine:
    def __init__(self, source: str = "loopback", fps: float = 60.0,
                 attack_ms: float = 20.0, decay_ms: float = 300.0,
                 n_bands: int = 48, lo_hz: float = 30.0, hi_hz: float = 16000.0,
                 distribution: str = "log", note_lo: str = "C0",
                 note_hi: str = "F#10", bands_per_octave: int = 12,
                 tuning: float = 440.0, transpose: int = 0,
                 bandwidth: float = 0.5, fb2k_enabled: bool = False) -> None:
        # fb2k es nicho y levanta su propio servidor WebSocket: solo participa del
        # fallback automatico (y del listado de la GUI) si esta habilitada. Se fija
        # ANTES de set_source para que el arranque ya respete el gate.
        self._fb2k_enabled = bool(fb2k_enabled)
        self._fps = fps
        self._attack_ms = attack_ms
        self._decay_ms = decay_ms
        self.lo_hz, self.hi_hz = lo_hz, hi_hz
        self.distribution = distribution

        # Guardamos TODOS los parametros del plan (no solo el plan ya cocinado)
        # para poder reconstruirlo en caliente desde la GUI. Antes vivian solo
        # como argumentos de __init__ y se perdian tras construir self._plan.
        self._n_bands_req = n_bands
        self._note_lo = note_lo
        self._note_hi = note_hi
        self._bands_per_octave = bands_per_octave
        self._tuning = tuning
        self._transpose = transpose
        self._bandwidth = bandwidth
        self._build_plan()

        self._smoother = Smoother(fps, attack_ms, decay_ms)
        self._source: AudioSource | None = None
        self._source_name = ""
        self._last: VizFrame | None = None

        # Callback opcional (requested, actual) que dispara set_source cuando cae
        # a una fuente distinta de la pedida. Lo usa la GUI para avisar al usuario
        # (parpadeo rojo). En __init__ aun es None: el arranque no lo notifica,
        # pero el llamador puede comparar source_name con lo que pidio.
        self.on_fallback = None

        self.set_source(source)

    # --- parametros vivos: la GUI escribe, el motor se reconfigura -----------

    @property
    def attack_ms(self) -> float:
        return self._attack_ms

    @attack_ms.setter
    def attack_ms(self, v: float) -> None:
        self._attack_ms = max(v, 0.0)
        self._retune()

    @property
    def decay_ms(self) -> float:
        return self._decay_ms

    @decay_ms.setter
    def decay_ms(self, v: float) -> None:
        self._decay_ms = max(v, 0.0)
        self._retune()

    @property
    def fps(self) -> float:
        return self._fps

    @fps.setter
    def fps(self, v: float) -> None:
        # Critico: alpha se deriva de tau Y del framerate. Si la GUI mide un fps
        # real distinto del nominal, hay que reavisar o las ballistics mienten.
        self._fps = max(v, 1.0)
        self._retune()

    def _retune(self) -> None:
        self._smoother.set_rates(self._fps, self._attack_ms, self._decay_ms)

    # --- plan de bandas: reconstruible en caliente ---------------------------
    #
    # attack/decay/fps solo reajustan el Smoother (un alpha). El plan de bandas
    # es mas pesado: cambia CUANTAS bandas hay y donde caen. Por eso vive aparte.

    def _build_plan(self) -> None:
        if self.distribution == "octaves":
            # El numero de bandas NO se configura aca: lo dicta el rango de notas.
            self._plan = octave_bands(self._note_lo, self._note_hi,
                                      self._bands_per_octave, self._tuning,
                                      self._transpose, self._bandwidth)
        else:
            self._plan = log_edges(self._n_bands_req, self.lo_hz, self.hi_hz)
        self.n_bands = len(self._plan[2])

    def reconfigure_analysis(self, *, distribution: str | None = None,
                             n_bands: int | None = None,
                             note_lo: str | None = None,
                             note_hi: str | None = None,
                             bands_per_octave: int | None = None,
                             tuning: float | None = None,
                             lo_hz: float | None = None,
                             hi_hz: float | None = None) -> None:
        """Reconstruye el plan de bandas en caliente, SIN tocar la fuente de
        audio (no hay corte de sonido). Lo que no se pasa conserva su valor.

        Resetea el suavizado a proposito: el numero y el centro de las bandas
        pueden cambiar, y el estado viejo del Smoother ya no les corresponde."""
        if distribution is not None:
            self.distribution = distribution
        if n_bands is not None:
            self._n_bands_req = n_bands
        if note_lo is not None:
            self._note_lo = note_lo
        if note_hi is not None:
            self._note_hi = note_hi
        if bands_per_octave is not None:
            self._bands_per_octave = bands_per_octave
        if tuning is not None:
            self._tuning = tuning
        if lo_hz is not None:
            self.lo_hz = lo_hz
        if hi_hz is not None:
            self.hi_hz = hi_hz
        self._build_plan()
        self._smoother.reset()
        self._last = None

    # Solo lectura: la GUI los necesita para inicializar los controles del panel.
    @property
    def n_bands_req(self) -> int:
        return self._n_bands_req

    @property
    def note_lo(self) -> str:
        return self._note_lo

    @property
    def note_hi(self) -> str:
        return self._note_hi

    @property
    def bands_per_octave(self) -> int:
        return self._bands_per_octave

    @property
    def tuning(self) -> float:
        return self._tuning

    # --- fuente intercambiable en caliente ----------------------------------

    @property
    def source_name(self) -> str:
        return self._source_name

    @property
    def fb2k_enabled(self) -> bool:
        return self._fb2k_enabled

    @fb2k_enabled.setter
    def fb2k_enabled(self, v: bool) -> None:
        # Solo afecta a los proximos cambios de fuente (fallback y listado); no
        # arranca ni detiene la fuente actual. La GUI, al apagarlo con fb2k activa,
        # cambia de fuente por su cuenta.
        self._fb2k_enabled = bool(v)

    def _fallback_chain(self, name: str) -> list[str]:
        """La fuente pedida seguida de las que quedan en SOURCE_ORDER, hasta 'tone'.
        fb2k queda FUERA del fallback automatico salvo que este habilitada (no
        queremos invadir su socket sin que el usuario lo pida). Una fuente pedida
        explicitamente que no este en la cadena se prueba sola y cae a 'tone': asi
        set_source('fb2k') se honra aunque el gate este apagado (es intencion
        explicita), pero un fallo de loopback nunca deriva a fb2k por su cuenta."""
        order = [s for s in SOURCE_ORDER if s != "fb2k" or self._fb2k_enabled]
        if name in order:
            chain = order[order.index(name):]
        else:
            chain = [name, "tone"]
        # La fuente activa NO se suelta hasta que un cambio triunfe (para no cortar
        # el audio si todo falla), asi que sigue con su recurso tomado. Reinstanciarla
        # como fallback chocaria con ese recurso: el caso claro es fb2k, cuyo servidor
        # WebSocket ocupa un puerto que un segundo Fb2kSource no podria volver a abrir
        # (y su start() no lo detectaria, dejando una fuente muerta). La quitamos de
        # los fallbacks; la fuente PEDIDA (el head de la cadena) se respeta siempre.
        return [c for i, c in enumerate(chain)
                if i == 0 or c != self._source_name]

    def set_source(self, name: str, **kw) -> None:
        """Cambia de fuente en caliente. Si la pedida no arranca, cae a la
        siguiente de SOURCE_ORDER, y asi hasta 'tone' (fallback definitivo). Si
        el ultimo eslabon tambien falla, la excepcion se propaga: ya no hay red.

        La fuente anterior no se suelta hasta que UNA nueva arranca de verdad, asi
        un cambio que falla por completo no corta el audio que ya estaba sonando.
        Los kw solo se pasan a la fuente PEDIDA; los fallbacks arrancan por defecto
        (sus parametros pueden no aplicar a otra fuente)."""
        chain = self._fallback_chain(name)
        for i, candidate in enumerate(chain):
            src = None
            try:
                src = make_source(candidate, **(kw if candidate == name else {}))
                src.start()
            except Exception:
                # Arranque a medias: limpiamos lo que haya quedado (p.ej. loopback
                # deja PyAudio() vivo si open() falla) y probamos la siguiente.
                if src is not None:
                    try:
                        src.stop()
                    except Exception:
                        pass
                if i == len(chain) - 1:
                    raise   # ultimo eslabon: sin fallback, que crashee
                continue

            if self._source is not None:
                self._source.stop()
            self._source = src
            self._source_name = candidate
            self._smoother.reset()   # el estado anterior no aplica a la fuente nueva
            self._last = None
            if candidate != name and self.on_fallback is not None:
                self.on_fallback(name, candidate)
            return

    # --- lo unico que la GUI llama en su bucle -------------------------------

    def poll(self) -> VizFrame | None:
        """Ultimo frame analizado, o None si aun no hay audio. No bloquea."""
        frame = self._source.read()
        if frame is None:
            return self._last  # mantenemos el ultimo: evita parpadeo en huecos

        peaks_db, mags, freqs = spectra(frame)
        raw = bands_from_edges(mags, freqs, *self._plan)
        smoothed = self._smoother(raw).copy()

        self._last = VizFrame(
            sample_rate=frame.sample_rate,
            channels=frame.channels,
            bands_db=smoothed,
            peaks_db=peaks_db,
            centers=self._plan[2],
        )
        return self._last

    def close(self) -> None:
        if self._source:
            self._source.stop()

    def __enter__(self) -> "Engine":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
