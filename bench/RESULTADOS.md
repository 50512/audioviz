# Registro de rendimiento

Todas las mediciones con `bench/bench.py` (ver su docstring), en la misma máquina:

- CPU: AMD Ryzen 5 5600H (Cezanne), 12 hilos · Python 3.14.10 · numpy 2.5.1 ·
  pygame-ce 2.5.7 (SDL 2.32.10)
- Headless (SDL dummy), `--source tone --no-config --fps 60`, vista por defecto
  (disco girando + carátula + barras + círculo + HUD + atajos), sin D-Bus/MPRIS.
- **CPU**: % de un núcleo (user+sys / pared), 3 corridas de 20 s, se toma la
  mediana. Incluye el arranque (~1 s de los 20).
- **spectra**: µs por llamada a `analysis.spectra` (4800 muestras × 2 canales),
  mejor de 5 × 2000 llamadas.

Ojo: sin ventana real no se mide la composición ni el envío a pantalla, así que
los valores absolutos son menores que el ~85 % visto en la laptop con ventana.
Sirven para comparar versiones entre sí.

| Fecha | Estado | CPU corridas (%) | CPU mediana (%) | spectra (µs) | Notas |
|---|---|---|---|---|---|
| 2026-12-13 | Base (commit `0e16358`, sin cambios) | 23.0 / 22.8 / 22.7 | **22.8** | 239.5 | Línea base |
| 2026-12-13 | + 2.2 caché de HUD y atajos | 22.7 / 22.8 / 22.8 | **22.8** | 240.5 | Sin diferencia medible en headless |
| 2026-12-13 | + 2.3 ventana de Hann en caché | 22.4 / 22.3 / 22.3 | **22.3** | 186.1 | spectra −22 %; CPU total −0,5 pp |
