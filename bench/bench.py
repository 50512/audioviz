"""Benchmark reproducible de audioviz.

Lanza el visualizador en headless (SDL dummy, sin ventana real) con la fuente
sintetica `tone`, sin archivo de configuracion (vista por defecto: disco +
caratula + barras + circulo + HUD + atajos) y sin D-Bus (asi MPRIS no engancha
lo que este sonando en el escritorio). Mide el CPU del proceso hijo
(user + sys) / tiempo de pared, en % de UN nucleo.

Ademas cronometra `analysis.spectra` aislado (microbenchmark del analisis).

Con --display abre una ventana real (driver de video por defecto del
escritorio): es la medicion que vale para comparar el dibujo por CPU con el
dibujo por GPU (4.1).

Limitacion: con el driver dummy no hay composicion ni envio real a pantalla;
mide el trabajo de dibujo por software y el analisis, que es lo que se optimiza.
Los numeros absolutos no son los de la laptop con ventana real: sirven para
comparar versiones entre si en la misma maquina.

Uso:
    .venv/bin/python bench/bench.py [--tree DIR] [--seconds 20] [--reps 3] [--fps 60]
                                    [--viz circle | bars,circle]
--viz elige las visualizaciones activas con un config temporal (el circulo viene
apagado por defecto y solo se activa por config); sin --viz: --no-config.
--tree permite medir otra copia del repo (p. ej. un `git worktree` de un commit).
"""

import argparse
import os
import resource
import statistics
import subprocess
import sys
import tempfile
import time
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_viz(tree: Path, seconds: float, fps: float, viz: str, display: bool) -> float:
    env = dict(os.environ,
               SDL_AUDIODRIVER="dummy",
               DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent",
               PYGAME_HIDE_SUPPORT_PROMPT="1")
    if not display:
        env["SDL_VIDEODRIVER"] = "dummy"
    cmd = [sys.executable, str(tree / "run_visualizer.py"),
           "--source", "tone", "--seconds", str(seconds), "--fps", str(fps)]
    tmp = None
    if viz == "default":
        cmd.append("--no-config")
    else:
        # Las visualizaciones activas solo se eligen por archivo de config: se
        # arma uno temporal (XDG_CONFIG_HOME aparte) para no tocar el del usuario.
        tmp = tempfile.TemporaryDirectory()
        on = set(viz.split(","))
        cfg_dir = Path(tmp.name) / "audioviz"
        cfg_dir.mkdir()
        (cfg_dir / "config.json").write_text(json.dumps(
            {"enabled_viz": {"bars": "bars" in on, "circle": "circle" in on}}))
        env["XDG_CONFIG_HOME"] = tmp.name
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.monotonic()
    subprocess.run(cmd, cwd=tree, env=env, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wall = time.monotonic() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if tmp is not None:
        tmp.cleanup()
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    return 100.0 * cpu / wall


def bench_spectra(tree: Path) -> float:
    """us por llamada a analysis.spectra con una ventana de 100 ms estereo a 48 kHz."""
    code = r"""
import timeit, numpy as np
from audioviz import analysis
from audioviz.sources import Frame
n, sr = 4800, 48000
audio = np.random.default_rng(0).standard_normal((n, 2)).astype(np.float32) * 0.1
frame = Frame(sample_rate=sr, audio=audio)
for _ in range(200): analysis.spectra(frame)
t = min(timeit.repeat(lambda: analysis.spectra(frame), number=2000, repeat=5)) / 2000
print(t * 1e6)
"""
    out = subprocess.run([sys.executable, "-c", code], cwd=tree, check=True,
                         capture_output=True, text=True)
    return float(out.stdout.strip().splitlines()[-1])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", type=Path, default=ROOT)
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--display", action="store_true",
                    help="ventana real en el escritorio en vez de headless (necesario "
                         "para medir el dibujo por GPU: en headless SDL usa su renderer "
                         "por software)")
    ap.add_argument("--viz", default="default",
                    help="default (sin config: solo barras) o lista de visualizaciones "
                         "activas, p. ej. circle o bars,circle")
    args = ap.parse_args()

    cpus = [run_viz(args.tree, args.seconds, args.fps, args.viz, args.display) for _ in range(args.reps)]
    spec = bench_spectra(args.tree)
    print(f"cpu_pct_runs={' '.join(f'{c:.1f}' for c in cpus)}")
    print(f"cpu_pct_median={statistics.median(cpus):.1f}")
    print(f"spectra_us={spec:.1f}")


if __name__ == "__main__":
    main()
