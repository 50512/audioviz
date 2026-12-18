#!/usr/bin/env python3
"""Helper del tap ALSA: reenvia a audioviz una copia del audio que MPV manda al DAC.

Donde corre: DENTRO del sandbox de Feishin (flatpak), lanzado por alsa-lib. El
plugin `file` del PCM `*_tap` (ver asoundrc) hace popen("|python3 este_archivo")
cada vez que MPV abre el dispositivo, y le escribe por stdin una cabecera WAV
seguida del PCM EXACTO que va al hardware. Al cerrar el dispositivo, alsa-lib
cierra la tuberia (EOF) y espera a que este proceso termine.

Regla de oro: NUNCA bloquear. Este proceso esta en el camino de escritura de
ALSA: si deja de leer stdin, la tuberia se llena, el write() de alsa-lib se
bloquea dentro del hilo de audio de MPV y la musica se corta. Por eso:
  - se lee stdin siempre, haya o no alguien escuchando;
  - el envio es un datagrama Unix con MSG_DONTWAIT: si audioviz no existe, no
    lee o tiene la cola llena, el paquete se DESCARTA (audioviz es latest-wins,
    no necesita lo viejo);
  - no se escribe nada en stdout/stderr (heredados de MPV: si nadie los vacia,
    escribir ahi tambien podria bloquear).

Solo stdlib: el runtime del flatpak trae python3 pero nada mas.

Protocolo (cada datagrama es autocontenido; detalle en docs/feishin-tap/PROTOCOLO.md):
    cabecera '<4sBBHIIQ' = magic b'AVTP', version, formato, canales, rate,
                           stream_id, frame_index
    seguida del PCM intercalado, en el formato NATIVO del DAC (sin convertir).
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import time

MAGIC = b"AVTP"
VERSION = 1
HEADER = struct.Struct("<4sBBHIIQ")

# Codigos de formato del protocolo (los entiende el receptor).
FMT_U8 = 1
FMT_S16_LE = 2
FMT_S24_3LE = 3
FMT_S32_LE = 4
FMT_FLOAT_LE = 5

# Payload maximo por datagrama. Muy por debajo del limite de un datagrama Unix
# (~200 KB con el sndbuf por defecto) y a la vez grande para no gastar syscalls:
# 32 KB son ~42 ms a 384 kHz/S32 estereo, ~186 ms a 44.1 kHz/S16 estereo. En la
# practica cada read() trae lo que alsa-lib escribio en un periodo (mucho menos).
MAX_PAYLOAD = 32 * 1024

# Tuberia mas grande = mas margen si este proceso tarda en ser planificado.
# 1 MiB es el maximo sin privilegios (/proc/sys/fs/pipe-max-size): ~340 ms a
# 384 kHz/S32 estereo. Lo normal de 64 KB serian solo ~21 ms a esa tasa.
PIPE_SIZE = 1 << 20
F_SETPIPE_SZ = 1031

# Sin receptor, no reintentamos el sendto en cada bloque: una vez cada esto.
RETRY_S = 0.5


def socket_path() -> str:
    """Ruta del socket de audioviz, visible desde el sandbox y desde el host.

    $XDG_RUNTIME_DIR/app/$FLATPAK_ID es el directorio que flatpak comparte entre
    el sandbox y el host (/run/user/UID/app/org.jeffvli.feishin en ambos lados).
    """
    explicit = os.environ.get("AUDIOVIZ_TAP_SOCKET")
    if explicit:
        return explicit
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    app_id = os.environ.get("FLATPAK_ID")
    if app_id:
        return os.path.join(runtime, "app", app_id, "audioviz-tap.sock")
    return os.path.join(runtime, "audioviz-tap.sock")


def read_exact(fd: int, n: int) -> bytes | None:
    buf = b""
    while len(buf) < n:
        chunk = os.read(fd, n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def parse_wav_header(fd: int) -> tuple[int, int, int, int] | None:
    """Lee la cabecera WAV que escribe alsa-lib. -> (formato, canales, rate, bytes/frame).

    alsa-lib escribe RIFF + 'fmt ' (16 bytes) + 'data' con tamano 0 (desconocido
    en un stream). Se recorren los chunks en general por si acaso. None si no se
    reconoce: el llamador entonces solo drena stdin.
    """
    riff = read_exact(fd, 12)
    if riff is None or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
        return None
    fmt = None
    while True:
        head = read_exact(fd, 8)
        if head is None:
            return None
        cid, size = head[:4], struct.unpack("<I", head[4:])[0]
        if cid == b"data":
            break
        body = read_exact(fd, size + (size & 1))
        if body is None:
            return None
        if cid == b"fmt ":
            fmt = body[:16]
    if fmt is None:
        return None

    tag, channels, rate, _byte_rate, block_align, bits = struct.unpack("<HHIIHH", fmt)
    if channels == 0 or block_align % channels:
        return None
    width = block_align // channels                 # bytes por muestra en el stream
    code = None
    if tag == 1:                                    # PCM entero
        code = {(8, 1): FMT_U8, (16, 2): FMT_S16_LE, (24, 3): FMT_S24_3LE,
                (32, 4): FMT_S32_LE}.get((bits, width))
    elif tag == 3 and bits == 32 and width == 4:    # IEEE float
        code = FMT_FLOAT_LE
    if code is None:
        return None
    return code, channels, rate, block_align


def drain(fd: int) -> None:
    while os.read(fd, 1 << 16):
        pass


def main() -> int:
    # Silencio total: stdout/stderr son los de MPV (ver docstring).
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    os.dup2(devnull, 2)

    fd = sys.stdin.fileno()
    try:
        import fcntl
        fcntl.fcntl(fd, F_SETPIPE_SZ, PIPE_SIZE)
    except OSError:
        pass                                        # sin margen extra; sigue andando

    parsed = parse_wav_header(fd)
    if parsed is None:
        drain(fd)                                   # formato no soportado: no estorbar
        return 0
    code, channels, rate, frame_bytes = parsed

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    path = socket_path()
    # Identifica este stream: el receptor lo usa para notar que MPV reabrio el
    # dispositivo (p. ej. otra tasa de muestreo) y reiniciar su buffer.
    stream_id = (os.getpid() ^ int(time.monotonic_ns())) & 0xFFFFFFFF
    max_frames = max(1, MAX_PAYLOAD // frame_bytes)

    frame_index = 0                                 # frames leidos desde el inicio
    leftover = b""
    retry_at = 0.0                                  # 0 = intentar enviar ya

    while True:
        data = os.read(fd, 1 << 16)
        if not data:                                # EOF: MPV cerro el dispositivo
            break
        if leftover:
            data = leftover + data
        n = len(data) // frame_bytes
        leftover = data[n * frame_bytes:]
        if n == 0:
            continue

        if retry_at and time.monotonic() < retry_at:
            frame_index += n                        # nadie escucha: descartar
            continue

        view = memoryview(data)
        for start in range(0, n, max_frames):
            count = min(max_frames, n - start)
            header = HEADER.pack(MAGIC, VERSION, code, channels, rate,
                                 stream_id, frame_index + start)
            payload = view[start * frame_bytes:(start + count) * frame_bytes]
            try:
                sock.sendmsg([header, payload], [], socket.MSG_DONTWAIT, path)
                retry_at = 0.0
            except BlockingIOError:
                pass                                # cola llena: audioviz va atrasado, descartar
            except (FileNotFoundError, ConnectionRefusedError):
                retry_at = time.monotonic() + RETRY_S   # audioviz no esta corriendo
                break
            except OSError:
                retry_at = time.monotonic() + RETRY_S   # cualquier otra cosa: nunca bloquear
                break
        frame_index += n

    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:
        # Pase lo que pase, seguir vaciando stdin hasta el EOF: si este proceso
        # muriera, alsa-lib escribiria a una tuberia rota en medio de la musica.
        try:
            drain(sys.stdin.fileno())
        except BaseException:
            pass
        code = 0
    sys.exit(code)
