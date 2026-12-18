#!/usr/bin/env python3
"""Prueba sintetica de AlsaTapSource: un emisor falso imita a audioviz_tap.py.

    .venv/bin/python tools/feishin-tap/test_alsatap.py

No necesita Feishin, MPV ni el DAC: usa un socket propio en un directorio
temporal. Cubre los 5 formatos, cambio de stream, paquetes perdidos, retraso con
extrapolacion, silencio en pausa y el reclamo del socket.
"""
import os, socket, struct, sys, tempfile, time
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from audioviz.sources.linux.alsa_tap import AlsaTapSource
H = struct.Struct("<4sBBHIIQ")
path = os.path.join(tempfile.mkdtemp(prefix='alsatap-test-'), 'tap.sock')
ok = True
def check(name, cond):
    global ok; ok &= bool(cond); print(('OK  ' if cond else 'FAIL'), name)

src = AlsaTapSource(socket_path=path, delay_ms=50); src.start()
tx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
def send(fmt, ch, rate, sid, idx, payload):
    tx.sendto(H.pack(b"AVTP", 1, fmt, ch, rate, sid, idx) + payload, path)

# 1) conversiones: una rampa conocida en cada formato
rate = 48000; n = 4800  # 100 ms
ref = np.linspace(-0.9, 0.9, n * 2, dtype=np.float64).reshape(n, 2)
encs = {
 2: (ref * 32768).round().astype('<i2').tobytes(),
 4: (ref * 2**31).round().clip(-2**31, 2**31-1).astype('<i4').tobytes(),
 5: ref.astype('<f4').tobytes(),
 3: b''.join(int(v).to_bytes(4, 'little', signed=True)[:3] for v in (ref * 2**23).round().astype(np.int64).ravel()),
 1: ((ref * 128).round() + 128).clip(0, 255).astype(np.uint8).tobytes(),
}
tol = {2: 1/32768, 4: 1e-6, 5: 1e-7, 3: 1/2**23, 1: 1/128}
for i, (fmt, payload) in enumerate(encs.items()):
    sid = 100 + i
    send(fmt, 2, rate, sid, 0, payload); time.sleep(0.05)
    # ventana completa recien llegada, pedir con skip=0: forzamos idle grande con delay 50ms
    time.sleep(0.06)  # idle 110ms > delay -> skip 0 -> ultimas 4800 = todo
    fr = src.read()
    err = np.abs(fr.audio - ref).max() if fr is not None else 1
    check(f"formato {fmt}: rate={fr.sample_rate if fr else None} err={err:.2e}", fr is not None and fr.sample_rate == rate and err <= tol[fmt] * 1.01)

# 2) cambio de stream con otra tasa/canales
send(2, 1, 44100, 999, 0, (np.zeros(4410) ).astype('<i2').tobytes()); time.sleep(0.15)
fr = src.read()
check(f"stream nuevo 44.1k mono -> rate={fr.sample_rate if fr else None} ch={fr.channels if fr else None} frames={fr.frames if fr else None}",
      fr is not None and fr.sample_rate == 44100 and fr.channels == 1 and fr.frames == 4410)

# 3) paquetes perdidos: hueco de 441 frames se rellena con ceros
ones = (np.full(4410, 16384)).astype('<i2').tobytes()
send(2, 1, 44100, 999, 4410 + 441, ones); time.sleep(0.15)
check(f"perdidos contados = {src.lost_frames}", src.lost_frames == 441)
with src._lock: w = src._written
check(f"linea de tiempo alineada (escritos {w} = 4410+441+4410)", w == 4410 + 441 + 4410)

# 4) retraso + extrapolacion: stream continuo de 'escalones' por paquete (valor = n de paquete)
sid = 5; rate = 48000; per = 960  # 20 ms
t0 = time.monotonic(); seen = []
for k in range(40):
    send(2, 1, rate, sid, k * per, np.full(per, k * 100, '<i2').tobytes())
    target = t0 + (k + 1) * per / rate
    while time.monotonic() < target:
        fr = src.read()
        if fr is not None and fr.sample_rate == rate and k > 10:
            last = int(round(fr.audio[-1, 0] * 32768 / 100))
            seen.append((k, last))
        time.sleep(0.004)
lags = [k - v for k, v in seen]
avg_lag_ms = np.mean(lags) * 20
check(f"retraso medido ~{avg_lag_ms:.0f} ms (pedido 50, +-25)", 25 <= avg_lag_ms <= 75)
uniq = len(set(v for _, v in seen)); 
check(f"la ventana avanza entre paquetes (valores distintos vistos: {uniq} en {len(seen)} lecturas)", uniq >= 25)

# 5) pausa: silencio tras 0.25 s, None tras 3 s
time.sleep(0.4); fr = src.read()
check("pausa >0.25 s -> frame de silencio", fr is not None and not fr.audio.any())
time.sleep(3.0)
check("pausa >3 s -> None", src.read() is None)

# 6) un segundo proceso no puede tomar el socket
other = AlsaTapSource(socket_path=path)
try: other.start(); check("segunda instancia rechazada", False); other.stop()
except RuntimeError as e: check(f"segunda instancia rechazada ({e})", True)
src.stop()
check("socket borrado al parar", not os.path.exists(path))

# 7) socket huerfano se reclama
s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind(path); s.close()
src2 = AlsaTapSource(socket_path=path); src2.start(); check("socket huerfano reclamado", True); src2.stop()
print("RESULTADO:", "todo OK" if ok else "HAY FALLAS")
os.rmdir(os.path.dirname(path))
sys.exit(0 if ok else 1)
