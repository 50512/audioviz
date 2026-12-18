# Pendiente: tap para Feishin + MPV en Windows (WASAPI exclusivo)

Estado: **pendiente**, a hacer en la PC con Windows. Decidido el 2026-12-18.

## Objetivo

Lo mismo que el tap de Linux (ver [README.md](README.md)), pero en Windows:
Feishin con MPV en **WASAPI exclusivo** (bit-perfect) y audioviz recibiendo una
copia del audio que va al DAC.

Por qué con Feishin y no con foobar2000 + la fuente `fb2k`, que ya funciona en
exclusivo:

1. La interfaz de Feishin es mucho mejor para el usuario.
2. Scrobbles normalizados: cada equipo tiene un Navidrome local que envía el
   mismo formato que el Navidrome principal (el que usa Android). Feishin
   scrobblea a través de Navidrome; un scrobbler de foobar generaría los
   scrobbles por su cuenta (con bugs conocidos en MP3 y dudas con los MBID de
   ID3).

## Por qué no sirve lo de Linux tal cual

- En Windows no hay un equivalente del plugin `file` de ALSA que se configure
  por archivo dentro del proceso del reproductor.
- El loopback de WASAPI solo existe en modo compartido: en exclusivo no hay
  nada que capturar (ver `audioviz/sources/windows/loopback.py`).
- Las APO (efectos de audio de Windows) no se aplican en exclusivo.
- MPV no ofrece forma de sacar una copia del audio (ni Lua, ni IPC, ni `--af`),
  y no tiene salida ASIO.

→ La copia tiene que salir de algo que corra **dentro del proceso de MPV**.

## Plan

### Paso 1: prueba de concepto (define si se sigue por acá)

Un DLL mínimo dentro de `mpv.exe` que intercepte la salida WASAPI y **solo
registre** a un archivo de log:

- el formato que recibe `IAudioClient::Initialize` (`WAVEFORMATEX`/`EXTENSIBLE`,
  y si el modo es `AUDCLNT_SHAREMODE_EXCLUSIVE`);
- cuántos frames pasan por `IAudioRenderClient::GetBuffer`/`ReleaseBuffer`.

Para interceptar: parchear la vtable de `IAudioClient`/`IAudioRenderClient` (o
usar MinHook). Las vtables COM son estables entre versiones.

Para que MPV lo cargue, hay dos caminos (verificar cuál funciona):

1. **C plugin de MPV**: `--script=C:\ruta\tap.dll` en los "Parámetros extra de
   MPV" de Feishin. Feishin pasa `--load-scripts=no`, pero eso solo desactiva la
   carga automática; un `--script` explícito debería cargarse. **Sin
   confirmar**: si la versión de MPV usada soporta C plugins en Windows (creo
   que se agregó en versiones recientes).
2. **DLL proxy**: una DLL junto a `mpv.exe` con el nombre de una que MPV importa
   y que no esté en KnownDLLs (candidata: `avrt.dll`, que MPV usa para MMCSS en
   `ao_wasapi`). Reenvía todo a la real e instala los hooks. Riesgo: algunos
   antivirus lo marcan. Feishin en Windows usa el `mpv.exe` que indique el
   usuario, así que la carpeta es controlable.

Criterio de éxito: con Feishin en exclusivo, el log muestra la tasa y el formato
del archivo (por ejemplo 44100/16 y 96000/24-32) y los frames avanzan al ritmo
de la reproducción, sin cortes ni errores en MPV.

### Paso 2: el tap real

- En `ReleaseBuffer(n, flags)`: copiar los `n` frames del buffer que devolvió
  `GetBuffer` (si `AUDCLNT_BUFFERFLAGS_SILENT`, mandar ceros) y enviarlos **sin
  bloquear nunca**, igual que `tools/feishin-tap/audioviz_tap.py`. Si audioviz
  no escucha, se descarta: este código corre en el hilo de audio de MPV.
- Transporte: UDP a `127.0.0.1` o named pipe en modo no bloqueante.
- Protocolo: el mismo AVTP v1 de [PROTOCOLO.md](PROTOCOLO.md). Mapear el formato
  WASAPI a sus códigos (S16, S24_3LE, S32 —ojo con los 24 bit en contenedor de
  32 de `WAVEFORMATEXTENSIBLE`, que van como S32—, FLOAT). `stream_id` nuevo en
  cada `Initialize`.
- Sigue siendo bit-perfect: solo se leen los bytes que MPV ya escribió. Verificar
  igual que en Linux: comparar la copia contra el archivo decodificado, con el
  volumen de MPV en 100.

### Paso 3: fuente en audioviz

- Fuente de Windows equivalente a `alsatap` (por ejemplo `wasapitap`),
  reutilizando casi todo `audioviz/sources/linux/alsa_tap.py`: conversión,
  ring con `read_last(n, skip)`, silencio en pausa y retraso configurable (en
  Linux quedó en 0 ms por defecto). Cambia solo el socket (UDP/pipe en vez de
  Unix).
- Registrarla en `sources/__init__.py` (plataforma `windows`), `engine.py`,
  `__main__.py` y `visualizer.py`. En Windows la tecla 2 es de fb2k, así que
  habrá que elegir otra.

### Plan B (si el paso 1 falla)

Compilar MPV con la copia integrada en `audio/out/ao_wasapi.c`: pocas líneas y
lo más robusto, pero hay que mantener una versión propia de MPV para Windows
(compilación con MSYS2) en cada actualización.

### Descartado

- **Scrobbler corregido para foobar2000**: duplicaría la normalización que ya
  hace Navidrome. Si algún día se vuelve a foobar, la alternativa preferida es
  scrobblear **a través del Navidrome local**: ver el archivo que suena (por
  ejemplo con beefweb), buscar su id en la base de Navidrome por ruta, y llamar
  a `scrobble.view` (`submission=false` para "sonando ahora", `true` al 50 % o
  a los 4 min).
- **Envoltorio ASIO**: MPV no tiene salida ASIO.
- **Cable virtual + reenvío al DAC**: deriva de reloj entre el cable y el DAC
  (rompe el bit-perfect o produce cortes) y requiere drivers de kernel firmados.
- **Modo compartido a la tasa del archivo + loopback**: solo es bit-perfect si
  la tasa coincide con la del dispositivo; útil como atajo, no como solución.

## Notas de lo aprendido en Linux que aplican

- Pausar o elegir otra canción corta y rearranca el stream del DAC, y el KA11 lo
  hace oír como un fade-in. En Linux se resolvió con `--audio-stream-silence=yes`
  (ver PRUEBAS.md). En Windows con WASAPI exclusivo probablemente pase lo mismo:
  probar la misma opción.
- No poner `--ao=...` en los parámetros extra de Feishin si se elige un
  dispositivo concreto: en Linux, `--ao=pulse` hacía que MPV ignorara el
  dispositivo ALSA.
