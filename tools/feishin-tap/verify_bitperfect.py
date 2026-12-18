#!/usr/bin/env python3
"""Verifica que el tap sea bit-perfect, con el MPV del flatpak de Feishin.

    python tools/feishin-tap/verify_bitperfect.py            # tarjeta KA11, dispositivo ka11_tap
    python tools/feishin-tap/verify_bitperfect.py --card KA11 --device ka11_tap
    python tools/feishin-tap/verify_bitperfect.py --mpv-arg=--audio-stream-silence=yes

Para cada caso (16 bit/44.1 kHz, 24 bit/96 kHz, 24 bit/192 kHz):
  1. genera un FLAC de ruido a -40 dBFS (casi inaudible; ejercita todos los bits
     bajos, que es donde se notaria cualquier conversion o dither);
  2. lo reproduce con /app/bin/mpv dentro del flatpak, en las mismas condiciones
     que Feishin (--no-config, volumen 100, sin replaygain), hacia alsa/<device>;
  3. mientras suena, lee /proc/asound/<card>/pcm0p/sub0/hw_params: formato y tasa
     que negocio el DAC;
  4. compara, muestra por muestra, lo recibido por el socket del tap contra el
     FLAC decodificado por ffmpeg en ese mismo formato.

Bit-perfect = el DAC corre a la tasa del archivo con un formato entero que
contiene sus bits, y la copia del tap es identica al FLAC. Como el plugin `file`
de ALSA pasa al hw los MISMOS bytes que copia (no convierte), (4) prueba tambien
lo que llego al DAC.

Requiere: ffmpeg en el host y la tarjeta LIBRE (PipeWire no debe tenerla abierta:
apagar su perfil o pausar todo lo que suene por ella). Usar con el volumen del
DAC bajo de todos modos.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

APP_ID = "org.jeffvli.feishin"
HEADER = struct.Struct("<4sBBHIIQ")
FORMATS = {1: "U8", 2: "S16_LE", 3: "S24_3LE", 4: "S32_LE", 5: "FLOAT_LE"}
# Formato del tap -> como pedirle a ffmpeg la referencia en ESE formato.
# ffmpeg entrega FLAC de 24 bit como s32 alineado a la izquierda (<< 8), que es
# exactamente lo que hace MPV al mandarlo como S32_LE.
FFMPEG_FMT = {"S16_LE": ("s16le", "s16"), "S32_LE": ("s32le", "s32")}

CASES = [
    ("16bit-44k1", 44100, "s16"),
    ("24bit-96k", 96000, "s32"),
    ("24bit-192k", 192000, "s32"),
]


def runtime_dir() -> str:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(runtime, "app", APP_ID)


class Receiver(threading.Thread):
    """Recibe los datagramas del tap y junta el PCM del primer stream."""

    def __init__(self, path: str) -> None:
        super().__init__(daemon=True)
        self.path = path
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        self.sock.bind(path)
        self.sock.settimeout(0.2)
        self.stop = threading.Event()
        self.data = bytearray()
        self.info: tuple | None = None
        self.streams = 0
        self.lost = 0
        self._sid = None
        self._expected = 0

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                d = self.sock.recv(1 << 18)
            except socket.timeout:
                continue
            magic, ver, fmt, ch, rate, sid, idx = HEADER.unpack_from(d)
            if magic != b"AVTP":
                continue
            payload = d[HEADER.size:]
            if sid != self._sid:
                self._sid = sid
                self.streams += 1
                self._expected = idx
                if self.info is None:
                    self.info = (FORMATS.get(fmt, "?"), ch, rate)
            if idx > self._expected:
                self.lost += idx - self._expected
            width = {1: 1, 2: 2, 3: 3, 4: 4, 5: 4}[fmt]
            self._expected = idx + len(payload) // (width * ch)
            if self.streams == 1:
                self.data += payload

    def close(self) -> None:
        self.stop.set()
        self.join(timeout=1)
        self.sock.close()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


def hw_params(card: str) -> str:
    try:
        with open(f"/proc/asound/{card}/pcm0p/sub0/hw_params") as f:
            return f.read().strip()
    except OSError:
        return "?"


def parse_hw(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def run_case(name: str, rate: int, sample_fmt: str, card: str, device: str,
             workdir: str, seconds: float, mpv_args: list[str]) -> bool:
    flac = os.path.join(workdir, f"{name}.flac")
    # Ruido blanco a -40 dBFS + un tono suave: contenido real en los bits bajos.
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"anoisesrc=r={rate}:a=0.01:c=white:s=7:d={seconds}",
         "-f", "lavfi", "-i", f"sine=f=997:r={rate}:d={seconds}",
         "-filter_complex", "[1]volume=0.005[s];[0][s]amix=inputs=2:normalize=0,"
                            "pan=stereo|c0=c0|c1=-1*c0",
         "-ar", str(rate), "-sample_fmt", sample_fmt,
         *(["-bits_per_raw_sample", "24"] if sample_fmt == "s32" else []),
         flac],
        check=True,
    )

    rx = Receiver(os.path.join(runtime_dir(), "audioviz-tap.sock"))
    rx.start()
    mpv = subprocess.Popen(
        ["flatpak", "run", f"--command=/app/bin/mpv", APP_ID,
         "--no-config", "--really-quiet", "--volume=100", "--replaygain=no",
         f"--audio-device=alsa/{device}", *mpv_args, flac],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )
    params = "closed"
    deadline = time.monotonic() + seconds + 10
    while mpv.poll() is None and time.monotonic() < deadline:
        p = hw_params(card)
        if p not in ("closed", "?"):
            params = p
        time.sleep(0.2)
    if mpv.poll() is None:
        mpv.kill()
    err = mpv.stderr.read() if mpv.stderr else ""
    time.sleep(0.3)
    rx.close()

    hw = parse_hw(params)
    print(f"\n== {name}: FLAC {sample_fmt} {rate} Hz")
    print(f"   DAC (hw_params): format={hw.get('format', '?')} rate={hw.get('rate', '?')} "
          f"access={hw.get('access', '?')}")
    if err.strip():
        print(f"   mpv stderr: {err.strip()[:300]}")
    if rx.info is None:
        print("   FALLA: no llego nada por el tap")
        return False
    tap_fmt, tap_ch, tap_rate = rx.info
    print(f"   tap: {tap_fmt} {tap_ch} ch {tap_rate} Hz, streams={rx.streams}, "
          f"perdidos={rx.lost}, bytes={len(rx.data)}")

    ok = True
    if hw.get("format") != tap_fmt or not hw.get("rate", "").startswith(str(rate)):
        print("   FALLA: el DAC no corre en el formato/tasa del tap y del archivo")
        ok = False
    if tap_rate != rate:
        print(f"   FALLA: hubo remuestreo ({rate} -> {tap_rate})")
        ok = False
    if tap_fmt not in FFMPEG_FMT:
        print(f"   FALLA: formato {tap_fmt} sin referencia para comparar")
        return False

    raw_fmt, ff_sample = FFMPEG_FMT[tap_fmt]
    ref = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", flac, "-f", raw_fmt, "-acodec", f"pcm_{raw_fmt}", "-"],
        check=True, capture_output=True,
    ).stdout
    got = bytes(rx.data)
    # MPV puede agregar silencio antes/despues (arranque del AO, drain al final):
    # buscar el inicio de la referencia dentro de lo recibido.
    probe = ref[:4096]
    off = got.find(probe)
    if off < 0:
        print("   FALLA: el inicio del FLAC no aparece tal cual en el tap")
        return False
    lead = got[:off]
    body = got[off:off + len(ref)]
    tail = got[off + len(ref):]
    same = body == ref
    silent_pad = not lead.strip(b"\x00") and not tail.strip(b"\x00")
    frame = {"S16_LE": 2, "S32_LE": 4}[tap_fmt] * tap_ch
    print(f"   comparacion: {len(ref) // frame} frames de referencia, "
          f"identicos={same}, relleno antes={len(lead) // frame} despues={len(tail) // frame} "
          f"frames (solo ceros={silent_pad})")
    if not same:
        diff = next(i for i in range(min(len(body), len(ref))) if body[i] != ref[i]) \
            if len(body) == len(ref) else None
        print(f"   FALLA: difiere (largo recibido={len(body)} vs {len(ref)}, primer byte distinto={diff})")
        ok = False
    if rx.lost:
        print("   FALLA: se perdieron paquetes")
        ok = False
    print("   OK bit-perfect" if ok else "   NO bit-perfect")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--card", default="KA11", help="id de la tarjeta en /proc/asound")
    ap.add_argument("--device", default="ka11_tap", help="PCM del tap (sin 'alsa/')")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--mpv-arg", action="append", default=[], metavar="OPCION",
                    help="parametro extra para MPV, repetible (p. ej. --mpv-arg=--audio-stream-silence=yes)")
    args = ap.parse_args()

    if shutil.which("ffmpeg") is None or shutil.which("flatpak") is None:
        print("hace falta ffmpeg y flatpak en el host", file=sys.stderr)
        return 2
    if hw_params(args.card) not in ("closed",):
        print(f"la tarjeta {args.card} esta en uso o no existe:\n{hw_params(args.card)}\n"
              "libérala (p. ej. pactl set-card-profile <tarjeta> off) y reintenta",
              file=sys.stderr)
        return 2

    # Los FLAC van a la carpeta compartida con el sandbox, para que el MPV del
    # flatpak pueda abrirlos.
    os.makedirs(runtime_dir(), exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="avtap-test-", dir=runtime_dir())
    try:
        results = [run_case(n, r, f, args.card, args.device, workdir, args.seconds,
                            args.mpv_arg)
                   for n, r, f in CASES]
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print("\nRESULTADO:", "todo bit-perfect" if all(results) else "hay fallas")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
