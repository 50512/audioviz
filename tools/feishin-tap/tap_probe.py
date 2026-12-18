#!/usr/bin/env python3
"""Receptor de diagnostico del tap: escucha el socket y muestra lo que llega.

    python tools/feishin-tap/tap_probe.py                 # estadisticas cada 1 s
    python tools/feishin-tap/tap_probe.py --dump out.raw  # ademas guarda el PCM crudo

Hace el papel que mas adelante tendra la fuente de audio de audioviz (bind del
socket + lectura de datagramas). Mientras corre, audioviz NO puede escuchar el
mismo socket: es uno u otro.

Solo stdlib. Formato de los datagramas: docs/feishin-tap/PROTOCOLO.md.
"""

from __future__ import annotations

import argparse
import os
import socket
import struct
import sys
import time

HEADER = struct.Struct("<4sBBHIIQ")
FORMATS = {1: ("U8", 1), 2: ("S16_LE", 2), 3: ("S24_3LE", 3), 4: ("S32_LE", 4),
           5: ("FLOAT_LE", 4)}
APP_ID = "org.jeffvli.feishin"


def default_socket() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(runtime, "app", APP_ID, "audioviz-tap.sock")


def bind(path: str) -> socket.socket:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        os.unlink(path)                 # socket viejo de una ejecucion anterior
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    # Cola de recepcion amplia: absorbe rafagas si este proceso se atrasa.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind(path)
    return sock


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--socket", default=default_socket())
    ap.add_argument("--dump", help="guardar el PCM crudo recibido (todos los streams seguidos)")
    ap.add_argument("--seconds", type=float, default=0, help="salir tras N s (0 = hasta Ctrl+C)")
    ap.add_argument("--idle-exit", type=float, default=0,
                    help="salir tras N s sin datos, una vez que llego algo")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    sock = bind(args.socket)
    sock.settimeout(0.25)
    dump = open(args.dump, "wb") if args.dump else None
    print(f"escuchando en {args.socket}", file=sys.stderr, flush=True)

    t0 = time.monotonic()
    last_rx = None
    stream = None                       # stream_id actual
    expected = 0                        # frame_index esperado en el proximo paquete
    stats = {"packets": 0, "frames": 0, "lost": 0, "streams": 0}
    window = {"packets": 0, "frames": 0, "lost": 0}
    next_report = t0 + 1.0
    try:
        while True:
            now = time.monotonic()
            if args.seconds and now - t0 >= args.seconds:
                break
            if args.idle_exit and last_rx and now - last_rx >= args.idle_exit:
                break
            try:
                data = sock.recv(1 << 18)
            except socket.timeout:
                data = None
            now = time.monotonic()
            if data and len(data) >= HEADER.size:
                magic, ver, fmt, ch, rate, sid, idx = HEADER.unpack_from(data)
                if magic != b"AVTP" or ver != 1 or fmt not in FORMATS:
                    continue
                name, width = FORMATS[fmt]
                payload = memoryview(data)[HEADER.size:]
                frames = len(payload) // (width * ch)
                if sid != stream:
                    stream = sid
                    expected = idx
                    stats["streams"] += 1
                    print(f"stream {sid:08x}: {name} {ch} ch {rate} Hz", flush=True)
                if idx > expected:
                    stats["lost"] += idx - expected
                    window["lost"] += idx - expected
                expected = idx + frames
                stats["packets"] += 1
                stats["frames"] += frames
                window["packets"] += 1
                window["frames"] += frames
                last_rx = now
                if dump:
                    dump.write(payload)
            if not args.quiet and now >= next_report:
                print(f"  {window['packets']:4d} paquetes  {window['frames']:7d} frames/s"
                      f"  perdidos {window['lost']}", flush=True)
                window = {"packets": 0, "frames": 0, "lost": 0}
                next_report = now + 1.0
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        try:
            os.unlink(args.socket)
        except FileNotFoundError:
            pass
        if dump:
            dump.close()
    print(f"total: {stats['streams']} streams, {stats['packets']} paquetes, "
          f"{stats['frames']} frames, perdidos {stats['lost']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
