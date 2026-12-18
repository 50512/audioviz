"""Fuente: tap ALSA de Feishin/MPV (audio de MPV cuando sale directo al DAC por hw:).

    Cuando Feishin reproduce con MPV hacia un dispositivo `hw:` (exclusivo,
    bit-perfect), PipeWire no ve ese audio y la fuente `pipewire` no recibe nada.
    El tap lo resuelve fuera de audioviz: un PCM `file` de ALSA en el sandbox de
    Feishin pasa los bytes al DAC sin tocarlos y manda una copia, por datagramas
    Unix, a un socket que esta fuente escucha. Instalacion, protocolo y pruebas:
    docs/feishin-tap/ y tools/feishin-tap/.

    ADVERTENCIAS:

    1. Solo hay datos mientras MPV tiene abierto un dispositivo `*_tap`. Si no,
       read() devuelve None (no es un fallo): el HUD muestra "esperando audio".

    2. El sample_rate es el del ARCHIVO (bit-perfect: el DAC corre a la tasa del
       FLAC), y cambia entre pistas. Cada vez que MPV reabre el dispositivo llega
       un stream_id nuevo y esta fuente se reconfigura sola.

    3. La copia sale cuando MPV escribe en el buffer del DAC, ~100 ms ANTES de
       sonar. Aun asi, a ojo se ve sincronizado SIN retraso (delay_ms = 0): la
       ventana de analisis (100 ms), el suavizado y el render ya atrasan lo que
       se ve mas o menos lo mismo. Con delay_ms > 0 se lee con ese retraso y,
       entre paquete y paquete (~20-25 ms), la posicion se extrapola con el reloj
       para que la ventana avance suave en vez de a saltos de un paquete.

    4. El volumen de hardware del DAC no se refleja: llega la senal digital, antes
       del volumen (como en fb2k). El volumen de MPV si, porque se aplica antes.

Solo un proceso puede escuchar el socket. Si ya hay otro (otra instancia de
audioviz o tools/feishin-tap/tap_probe.py), start() falla y el motor cae a la
siguiente fuente del fallback.
"""

from __future__ import annotations

import errno
import os
import socket
import struct
import threading
import time

import numpy as np

from ..base import AudioSource, Frame, RingBuffer

APP_ID = "org.jeffvli.feishin"
SOCKET_NAME = "audioviz-tap.sock"

# Cabecera de cada datagrama (ver docs/feishin-tap/PROTOCOLO.md).
_HEADER = struct.Struct("<4sBBHIIQ")
_MAGIC = b"AVTP"
_VERSION = 1

# formato -> bytes por muestra
_WIDTH = {1: 1, 2: 2, 3: 3, 4: 4, 5: 4}

# Retraso por defecto: 0. En teoria la copia va ~75-100 ms adelantada (el buffer
# del DAC mide 100 ms y MPV lo rellena cada periodo de 20-25 ms), pero probado a
# ojo con Feishin, 90 ms se veia claramente atrasado y 0 sincronizado: el resto
# de la cadena (ventana de analisis, suavizado, render) ya compensa. Se ajusta
# sin tocar codigo con la variable de entorno AUDIOVIZ_TAP_DELAY_MS. Valores de
# ~25 ms o mas habilitan la extrapolacion entre paquetes (movimiento mas suave).
DEFAULT_DELAY_MS = 0.0


def _env_delay_ms() -> float:
    try:
        return float(os.environ["AUDIOVIZ_TAP_DELAY_MS"])
    except (KeyError, ValueError):
        return DEFAULT_DELAY_MS

# Sin paquetes por mas de esto (pausa sin --audio-stream-silence, fin de la
# cola, Feishin cerrado): se entrega silencio para que las barras caigan en vez
# de congelarse en el ultimo cuadro...
_SILENCE_AFTER_S = 0.25
# ...y pasado esto se devuelve None: las barras ya estan en el piso y el motor
# conserva ese ultimo cuadro sin gastar FFTs de ceros.
_IDLE_AFTER_S = 3.0


def default_socket_path() -> str:
    """$XDG_RUNTIME_DIR/app/org.jeffvli.feishin/audioviz-tap.sock: la carpeta que
    flatpak comparte entre el sandbox de Feishin y el host (misma ruta en ambos)."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(runtime, "app", APP_ID, SOCKET_NAME)


def _to_float(payload: bytes, fmt: int, channels: int) -> np.ndarray | None:
    """PCM intercalado en el formato nativo del DAC -> (frames, channels) float32."""
    if fmt == 2:                                    # S16_LE
        x = np.frombuffer(payload, dtype="<i2").astype(np.float32) * (1.0 / 32768.0)
    elif fmt == 4:                                  # S32_LE (24 bit de MPV alineados a la izq.)
        x = np.frombuffer(payload, dtype="<i4").astype(np.float32) * (1.0 / 2147483648.0)
    elif fmt == 5:                                  # FLOAT_LE
        x = np.frombuffer(payload, dtype="<f4").astype(np.float32)
    elif fmt == 3:                                  # S24_3LE: 3 bytes por muestra
        b = np.frombuffer(payload, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = (v ^ 0x800000) - 0x800000               # extension de signo de 24 bit
        x = v.astype(np.float32) * (1.0 / 8388608.0)
    elif fmt == 1:                                  # U8
        x = (np.frombuffer(payload, dtype=np.uint8).astype(np.float32) - 128.0) * (1.0 / 128.0)
    else:
        return None
    return x.reshape(-1, channels)


class AlsaTapSource(AudioSource):
    def __init__(self, window_ms: float = 100.0, delay_ms: float | None = None,
                 socket_path: str | None = None) -> None:
        # Misma ventana (en duracion) que las demas fuentes: attack/decay se
        # comportan igual al cambiar de fuente.
        self.window_ms = window_ms
        self.delay_ms = max(0.0, _env_delay_ms() if delay_ms is None else delay_ms)
        self.socket_path = socket_path or default_socket_path()

        self._sock: socket.socket | None = None
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

        # Estado del stream actual. Lo escribe el hilo lector (con _lock) y lo lee
        # read() desde el hilo de render.
        self._stream_id: int | None = None
        self._rate = 0
        self._channels = 0
        self._window = 0
        self._ring: RingBuffer | None = None
        self._written = 0              # frames escritos al ring en este stream
        self._t_last = 0.0             # monotonic del ultimo paquete
        self._expected = 0             # proximo frame_index esperado
        self.lost_frames = 0           # descartes del helper o de la cola (diagnostico)

    # --- propiedades informativas (las usa el HUD via Frame.sample_rate) -----

    @property
    def sample_rate(self) -> int:
        return self._rate

    @property
    def channels(self) -> int:
        return self._channels

    # --- ciclo de vida -------------------------------------------------------

    def start(self) -> None:
        path = self.socket_path
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        self._claim_path(path)

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            # Cola amplia: absorbe rafagas si el lector se atrasa un momento
            # (a 384 kHz/S32 estereo son ~3 MB/s).
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
            sock.bind(path)
            sock.settimeout(0.25)                   # para notar _stop sin datos
        except OSError:
            sock.close()
            raise
        self._sock = sock
        self._stop.clear()
        self._reader = threading.Thread(target=self._pump, name="alsatap", daemon=True)
        self._reader.start()

    @staticmethod
    def _claim_path(path: str) -> None:
        """Quita un socket viejo; falla si OTRO proceso lo esta escuchando.

        Con datagramas Unix, connect() a una ruta con alguien bindeado funciona;
        a un socket huerfano (proceso muerto) da ECONNREFUSED."""
        if not os.path.exists(path):
            return
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            probe.connect(path)
        except OSError as e:
            if e.errno in (errno.ECONNREFUSED, errno.ENOTSOCK):
                os.unlink(path)                     # huerfano: lo reclamamos
                return
            raise
        finally:
            probe.close()
        raise RuntimeError(f"otro proceso ya escucha el tap en {path}")

    def stop(self) -> None:
        self._stop.set()
        if self._reader is not None:
            self._reader.join(timeout=1.0)
            self._reader = None
        if self._sock is not None:
            self._sock.close()
            self._sock = None
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

    # --- hilo lector ---------------------------------------------------------

    def _pump(self) -> None:
        sock = self._sock
        assert sock is not None
        while not self._stop.is_set():
            try:
                data = sock.recv(1 << 18)
            except socket.timeout:
                continue
            except OSError:
                break                               # socket cerrado en stop()
            if len(data) <= _HEADER.size:
                continue
            magic, ver, fmt, ch, rate, sid, idx = _HEADER.unpack_from(data)
            if magic != _MAGIC or ver != _VERSION or fmt not in _WIDTH or ch == 0 or rate == 0:
                continue
            payload = data[_HEADER.size:]
            usable = len(payload) - len(payload) % (_WIDTH[fmt] * ch)
            block = _to_float(payload[:usable], fmt, ch)
            if block is None or block.shape[0] == 0:
                continue
            self._write(sid, rate, ch, idx, block)

    def _write(self, sid: int, rate: int, ch: int, idx: int, block: np.ndarray) -> None:
        with self._lock:
            if sid != self._stream_id or rate != self._rate or ch != self._channels:
                # Stream nuevo (MPV reabrio el dispositivo): reconfigurar todo a la
                # tasa/canales que llegan. La ventana se deriva del rate REAL.
                self._stream_id = sid
                self._rate = rate
                self._channels = ch
                self._window = max(64, int(rate * self.window_ms / 1000.0))
                delay = int(rate * self.delay_ms / 1000.0)
                # Ventana + retraso + margen para rafagas y jitter del scheduler.
                self._ring = RingBuffer(self._window + delay + rate // 2, ch)
                self._written = 0
                self._expected = idx
            elif idx > self._expected:
                # Paquetes perdidos: rellenar con silencio para que la linea de
                # tiempo del ring siga alineada con el reloj (si no, el retraso
                # se acortaria). Con mas de medio segundo perdido no vale la pena:
                # mejor arrancar de nuevo desde aca.
                gap = idx - self._expected
                self.lost_frames += gap
                if gap < self._rate // 2:
                    self._ring.write(np.zeros((gap, ch), dtype=np.float32))
                    self._written += gap
            self._ring.write(block)
            self._written += block.shape[0]
            self._expected = idx + block.shape[0]
            self._t_last = time.monotonic()

    # --- contrato AudioSource ------------------------------------------------

    def read(self) -> Frame | None:
        with self._lock:
            ring, rate, ch, window = self._ring, self._rate, self._channels, self._window
            written, t_last = self._written, self._t_last
        if ring is None:
            return None

        idle = time.monotonic() - t_last
        if idle > _IDLE_AFTER_S:
            return None
        if idle > _SILENCE_AFTER_S:
            return Frame(sample_rate=rate, audio=np.zeros((window, ch), dtype=np.float32))

        # Cabeza de reproduccion estimada: lo ultimo recibido, mas lo que el DAC
        # consumio desde entonces (reloj), menos el adelanto de la copia. skip es
        # cuantos frames antes de lo mas reciente termina la ventana.
        delay = rate * self.delay_ms / 1000.0
        newest_skip = written - window              # el mayor skip con datos suficientes
        if newest_skip < 0:                         # aun no hay una ventana completa
            return None
        skip = int(round(delay - idle * rate))
        skip = max(0, min(skip, newest_skip))
        audio = ring.read_last(window, skip)
        if audio is None:
            return None
        return Frame(sample_rate=rate, audio=audio)
