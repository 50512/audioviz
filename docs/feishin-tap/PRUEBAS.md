# Pruebas del tap (2026-12-18)

Equipo: FiiO KA11 por USB (card `KA11`; formatos S16_LE, S24_3LE, S32_LE y
DSD_U32_BE, de 44.1 a 384 kHz). Feishin 1.17.0 en flatpak con su MPV 0.41.0
(`/app/bin/mpv`), alsa-lib 1.2.16.1 y Python 3.14 en el runtime.

Para tener el KA11 libre se pausó Feishin y se apagó su perfil en PipeWire
(`pactl set-card-profile alsa_card.usb-FIIO_FIIO_KA11-01 off`); al terminar se
volvió a `output:analog-stereo`. Las señales de prueba fueron ruido a -40 dBFS,
con el volumen de hardware del KA11 en -49 dB.

## Comprobaciones previas en el sandbox

| Pregunta | Resultado |
|---|---|
| ¿El ALSA del flatpak trae el plugin `file` / `pcm.tee`? | Sí (`/usr/share/alsa/alsa-flatpak.conf`) |
| ¿Lee un asoundrc propio? | Sí: `$XDG_CONFIG_HOME/alsa/asoundrc` = `~/.var/app/org.jeffvli.feishin/config/alsa/asoundrc` |
| ¿Acepta `@func concat`/`getenv` en `file`? | Sí |
| ¿Un PCM con `hint { show on }` aparece en `--audio-device=help`? | Sí: `'alsa/ka11_tap' (KA11 + tap audioviz (bit-perfect))` |
| ¿El sandbox ve `/dev/snd`? | Sí |
| ¿Copia a un FIFO sin lector? | **MPV se bloquea**: por eso se usa `|programa` + datagramas, nunca un FIFO |

## Bit-perfect (`verify_bitperfect.py`)

| Caso | DAC (`hw_params`) | Tap | Comparación con el FLAC |
|---|---|---|---|
| 16 bit / 44.1 kHz | S16_LE, 44100 | S16_LE 2 ch 44100 | 132 300 frames idénticos, 0 perdidos |
| 24 bit / 96 kHz | S32_LE, 96000 | S32_LE 2 ch 96000 | 288 000 frames idénticos, 0 perdidos |
| 24 bit / 192 kHz | S32_LE, 192000 | S32_LE 2 ch 192000 | 576 000 frames idénticos, 0 perdidos |

- Con `alsa/hw:CARD=KA11,DEV=0` directo, el mismo archivo 24/96 negocia lo
  mismo: `S32_LE`, 96000, `RW_INTERLEAVED`. El tap no cambia la negociación.
- 24 bit va como S32_LE: es lo que hace MPV con `hw:` también (sus muestras
  internas de 24 bit son s32). Se envían los 24 bit sin tocar, alineados a la
  izquierda.
- No hubo relleno de silencio antes ni después en la copia.

## Robustez

| Prueba | Resultado |
|---|---|
| Sin audioviz escuchando (8 s) | Reproducción normal, 8,17 s de reloj, sin cortes |
| Receptor que nunca lee: cola llena (8 s) | Reproducción normal, 8,14 s, sin cortes |
| Dos pistas 44.1k/16 → 96k/24 en una sesión | 2 streams (`stream_id` distinto) con formato correcto, 0 perdidos |
| Receptor que aparece a los 3 s, se cierra y vuelve | Retoma solo, 0 perdidos mientras escucha |
| CPU / memoria del helper a 192 kHz/S32 | 0,3 % de CPU, 12,8 MB de RSS |

El único "underrun" que reporta MPV es al final de cada archivo, y con `hw:`
directo aparece igual: es el vaciado normal al terminar, no un corte.

## Buffer del dispositivo (sincronía)

| Tasa | period | buffer | duración |
|---|---|---|---|
| 44.1 kHz | 882 | 4410 | 100 ms |
| 96 kHz | 2400 | 9600 | 100 ms |
| 192 kHz | 4800 | 19200 | 100 ms |

La copia sale cuando MPV escribe en ese buffer, así que va hasta ~100 ms por
delante de lo que suena. Lo corregirá `AlsaTapSource` leyendo con retraso (ver
README).

## Sin probar todavía

- Feishin real con `alsa/ka11_tap` elegido en su menú: gapless, seek,
  pausa/reanudar y cambio de pista desde la interfaz.
- Tasas de 352.8/384 kHz y archivos de 32 bit o float.
- DSD: MPV no manda DSD nativo por ALSA (sin DoP), así que no aplica.

## "Fade-in" al empezar canciones (2026-12-18)

Síntoma reportado: con `hw:`/`ka11_tap`, el primer ~segundo de algunas
canciones suena como si entrara con fade-in. Con PipeWire no pasaba.

**No es Feishin ni MPV.** Consultando en vivo el MPV de Feishin por su socket
IPC: `af = []` (sin EQ ni compresor), `volume = 100`, `replaygain = no`, y
`audio-params` = `audio-out-params` (S16/44.1k sin conversión). El crossfade de
Feishin solo existe en el reproductor web (`player-config.tsx` lo deshabilita
fuera de `PlayerType.WEB`). Además, la copia del tap es idéntica al FLAC desde
la primera muestra: los datos digitales no traen fade.

**Causa probable: el DAC.** Cada vez que el stream USB se detiene y vuelve a
arrancar, el KA11 lo engancha de nuevo (reloj y anti-pop) y silencia o sube
gradualmente los primeros instantes. Con PipeWire el DAC quedaba corriendo
siempre a 48 kHz, así que nunca se notaba. Estado del stream
(`/proc/asound/KA11/pcm0p/sub0/status`, muestreado cada 5 ms):

| Situación | Sin opciones | `--audio-stream-silence=yes` |
|---|---|---|
| Pista siguiente, mismo formato (gapless weak) | continuo | continuo |
| Elegir otra canción (`loadfile replace`) | se detiene y rearranca (`PREPARED` → `RUNNING`) | **continuo** |
| Pausar / reanudar | se detiene (`PAUSED`) | **continuo** (manda silencio) |
| Cambio de tasa o formato | se cierra y reabre | se cierra y reabre (inevitable: el DAC cambia de reloj) |

- `--audio-stream-silence=yes` sigue siendo **bit-perfect**:
  `verify_bitperfect.py --mpv-arg=--audio-stream-silence=yes` da 3/3 idénticos.
  Solo agrega ceros antes y después.
- `--audio-wait-open` (pensado para "DACs que se comen el inicio") **no hace
  nada** con el ALSA de MPV 0.41: no agrega silencio previo, con o sin
  `--audio-stream-silence`.
- **Confirmado de oído por el usuario** con `--audio-stream-silence=yes` puesta
  en Feishin: desapareció el fade al elegir canciones, al reanudar y al saltar
  a otra parte de la canción (seek). También desapareció en transiciones entre
  pistas con la **misma tasa** que antes sí lo tenían. Por ejemplo, "Omae Wa Mou
  (Already Dead)" → su instrumental, que deben empalmar exacto: antes se oía el
  fade y ahora empalman. En la prueba con `--no-config` esa transición era
  continua; dentro de Feishin no lo era, probablemente porque Feishin cambia de
  pista con `loadfile`/seek y eso detiene el stream. Con la opción, todo queda
  continuo.

## Fuente `alsatap` de audioviz (2026-12-18)

Prueba sintética (`tools/feishin-tap/test_alsatap.py`, un emisor falso que imita
al helper): **15/15 OK**.

| Prueba | Resultado |
|---|---|
| Conversión S16 / S32 / FLOAT / S24_3LE / U8 | Error máximo dentro de 1 LSB de cada formato |
| Stream nuevo con otra tasa y canales (48k estéreo → 44.1k mono) | Se reconfigura, ventana de 4410 frames |
| Hueco de 441 frames | Contado en `lost_frames` y rellenado: línea de tiempo alineada |
| Retraso + extrapolación (paquetes de 20 ms en tiempo real) | La ventana avanza entre paquetes: 30 posiciones distintas en 141 lecturas |
| Sin paquetes > 0,25 s / > 3 s | Silencio / `None` |
| Segunda instancia con el socket ocupado | `RuntimeError` → el motor cae a `tone` |
| Socket huérfano de un proceso muerto | Se reclama |

Con Feishin real (KA11, `alsa/ka11_tap`, 44.1 kHz S16 sonando):

- `Engine(source="alsatap")`: primer cuadro a los 0,56 s (el helper reintenta
  cada 0,5 s cuando no hay receptor), 44100 Hz, picos de -0,1 dBFS, 0 frames
  perdidos en 5 s.
- Cambio en caliente `pipewire` → `alsatap` (con `tap_probe` ocupando el
  socket: cae a `tone`) → `alsatap` (socket libre: toma el audio) →
  `pipewire`. Al soltar `alsatap` borra el socket.
- Visualizador completo sin ventana (`SDL_VIDEODRIVER=dummy`, `--no-config
  --source alsatap --seconds 6`): sale sin errores.

### Retraso: de 90 ms a 0 ms

Con el default inicial de 90 ms, el usuario vio las barras claramente
atrasadas respecto de la música. Con 0 ms se ven sincronizadas. Se dejó 0 como
default y la variable `AUDIOVIZ_TAP_DELAY_MS` para ajustarlo.
