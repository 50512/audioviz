# Tap ALSA para Feishin + MPV con salida `hw:`

Permite que audioviz reciba el audio cuando Feishin reproduce con MPV directo al
DAC (`hw:`, sin PipeWire), **sin perder el bit-perfect** y sin modificar Feishin
ni MPV.

- [PROTOCOLO.md](PROTOCOLO.md): formato de los datagramas (para la fuente de audioviz).
- [PRUEBAS.md](PRUEBAS.md): pruebas hechas con el FiiO KA11 y sus resultados.
- [WINDOWS.md](WINDOWS.md): **pendiente**, plan para lo mismo en Windows con
  WASAPI exclusivo.

## El problema

Con `hw:` MPV le escribe directamente a la tarjeta: PipeWire nunca ve ese audio,
así que la fuente `pipewire` de audioviz (monitor del sink) no recibe nada.

Feishin no puede ayudar: en modo MPV solo controla el reproductor por el socket
IPC (`src/main/features/core/player/index.ts`) y nunca toca el audio. Su propio
visualizador también captura el audio del sistema y se desactiva con el modo
exclusivo (`visualizer-system-audio-bridge.tsx`). MPV tampoco ofrece una forma
de sacar una copia del audio (ni Lua, ni IPC, ni `--af`).

## La solución

ALSA trae el plugin `file`, un *tee*: pasa al dispositivo esclavo los mismos
bytes que recibe y escribe una copia en un archivo o en un programa. Se define
un PCM `ka11_tap` en el asoundrc **del sandbox de Feishin**, y MPV lo usa como
cualquier otro dispositivo:

```
MPV (dentro del flatpak de Feishin)
  └─ alsa/ka11_tap    (plugin file de ALSA, format wav)
        ├─► hw:CARD=KA11,DEV=0      el DAC recibe los bytes sin conversión
        └─► |python3 audioviz_tap.py
                 └─ datagramas Unix ─► /run/user/UID/app/org.jeffvli.feishin/audioviz-tap.sock
                                          └─► audioviz (o tap_probe.py)
```

- **Quien envía el audio es MPV**, sin saberlo: alsa-lib, dentro del proceso de
  MPV, hace la copia.
- `audioviz_tap.py` corre **dentro del sandbox** (alsa-lib lo lanza con `popen`
  cada vez que MPV abre el dispositivo). Lee la cabecera WAV (formato, canales,
  tasa) y reenvía el PCM por datagramas Unix **sin bloquear nunca**: si
  audioviz no está abierto o va atrasado, descarta. Solo usa stdlib, porque el
  runtime del flatpak trae `python3` y nada más.
- El socket vive en `$XDG_RUNTIME_DIR/app/org.jeffvli.feishin/`, la carpeta que
  flatpak comparte entre el sandbox y el host (la misma ruta en ambos lados).

### ¿Por qué tiene que elegirse en el menú de Feishin?

Feishin siempre agrega `--audio-device=<lo elegido en el menú>` después de los
"parámetros extra" de MPV (`mpv-player-engine.tsx:131`), y en MPV gana la
última. Por eso el tap debe aparecer en la lista de dispositivos: el asoundrc le
pone `hint { show on }`, y MPV lo lista como `alsa/ka11_tap`.

### ¿Sigue siendo bit-perfect?

Sí, verificado (ver [PRUEBAS.md](PRUEBAS.md)):

- El esclavo es `hw:` (no `plughw:`): el plugin `file` no convierte. MPV negocia
  formato y tasa con el DAC igual que con `hw:` directo (mismo `hw_params`).
- La copia recibida es idéntica, byte a byte, al FLAC decodificado, en
  16/44.1, 24/96 y 24/192.
- Lo que MPV haga **antes** sigue igual que hoy con `hw:` a secas: volumen
  distinto de 100, ReplayGain, el EQ/compresor de Feishin o una tasa fija en
  "frecuencia de muestreo" ya rompen el bit-perfect y el tap no cambia eso.

## Instalación

```bash
tools/feishin-tap/install.sh            # tap para la tarjeta KA11 -> alsa/ka11_tap
tools/feishin-tap/install.sh KA11 Otra  # un tap por tarjeta (ids de /proc/asound/cards)
tools/feishin-tap/install.sh --uninstall
```

Copia `audioviz_tap.py` y escribe el bloque en
`~/.var/app/org.jeffvli.feishin/config/alsa/asoundrc` entre marcadores (si el
archivo tiene otras cosas, no se tocan). El ALSA del flatpak carga
`$XDG_CONFIG_HOME/alsa/asoundrc`, y dentro del sandbox `XDG_CONFIG_HOME` es
`~/.var/app/org.jeffvli.feishin/config`. El sistema y PipeWire no ven este
archivo.

**Al cambiar `audioviz_tap.py` en el repo hay que volver a correr `install.sh`**:
el sandbox usa la copia instalada.

## Uso en Feishin

1. Reiniciar Feishin después de instalar.
2. Configuración → Reproducción → Dispositivo de audio: elegir
   **`KA11 + tap audioviz (bit-perfect)`** (`alsa/ka11_tap`) en lugar del `hw:`
   del KA11.
3. Recomendado: en "Parámetros extra de MPV" agregar `--audio-stream-silence=yes`
   (y **no** `--ao=...`, que ignora el dispositivo ALSA). Evita que el KA11
   corte y rearranque el stream al pausar o elegir otra canción, que se oye como
   un fade-in en el primer segundo. Sigue siendo bit-perfect (ver PRUEBAS.md).
4. Se puede dejar elegido siempre: sin audioviz abierto, el helper descarta la
   copia (0,3 % de CPU a 192 kHz). No hace falta volver a `hw:`.

Mismas condiciones que `hw:` directo: si PipeWire (u otro programa) tiene el
KA11 abierto, MPV no lo puede abrir ("Device or resource busy"). Si el KA11 no
está conectado, el tap falla igual que `hw:`.

## Diagnóstico

```bash
.venv/bin/python tools/feishin-tap/tap_probe.py               # estadísticas por segundo
.venv/bin/python tools/feishin-tap/tap_probe.py --dump x.raw  # y guarda el PCM recibido
.venv/bin/python tools/feishin-tap/verify_bitperfect.py       # prueba bit-perfect completa
```

`verify_bitperfect.py` necesita el KA11 **libre** (por ejemplo
`pactl set-card-profile alsa_card.usb-FIIO_FIIO_KA11-01 off`, y después volver a
`output:analog-stereo`). Reproduce ruido a -40 dBFS: casi inaudible, pero mejor
con el volumen del DAC bajo.

Solo un proceso puede escuchar el socket a la vez: `tap_probe.py` o audioviz.

## En audioviz: fuente `alsatap`

`audioviz/sources/linux/alsa_tap.py` (`AlsaTapSource`), solo en Linux.

- **Cómo elegirla:** tecla **2**, el panel (TAB → Fuente) o `--source alsatap`.
  En Linux la 2 estaba libre porque fb2k es de Windows; comparten tecla igual que
  `loopback`/`pipewire` comparten la 1.
- **Orden de fallback:** `pipewire` → `alsatap` → `tone`. PipeWire sigue siendo
  la predeterminada. Si otro proceso ya escucha el socket (otra instancia de
  audioviz o `tap_probe.py`), `alsatap` no arranca y el motor cae a `tone`, con
  el aviso rojo de siempre.
- **Sin audio en el tap:** muestra "esperando audio…". Si los paquetes dejan de
  llegar (pausa sin `--audio-stream-silence`, fin de la cola), entrega silencio
  durante 3 s para que las barras caigan, y después deja de analizar.
- **Cambio de tasa entre pistas:** cada `stream_id` nuevo recrea el buffer con la
  tasa y los canales nuevos.
- **Paquetes perdidos:** se rellenan con ceros si el hueco es de menos de 0,5 s,
  para que la línea de tiempo siga alineada con el reloj. Se cuentan en
  `lost_frames`.
- **Sincronía:** por defecto **sin retraso** (0 ms). En teoría la copia llega
  ~75–100 ms antes de sonar, pero probado a ojo con Feishin, 90 ms se veía
  claramente atrasado y 0 sincronizado. El resto de la cadena (ventana de
  análisis de 100 ms, suavizado, render) ya atrasa lo que se ve más o menos lo
  mismo. Se puede ajustar con `AUDIOVIZ_TAP_DELAY_MS=<ms>` en el entorno (o en el
  `Exec=` del lanzador). Con ~25 ms o más, entre paquetes (~20–25 ms) la
  posición además avanza con el reloj: el movimiento queda más suave, a cambio
  de ese retraso.
- **Volumen:** las barras no cambian con el volumen de hardware del KA11
  (`ka11-vol`): llega la señal digital, como en fb2k. El volumen de Feishin sí
  se nota, porque MPV lo aplica antes de la copia.
- `RingBuffer.read_last(n, skip=0)` ganó el parámetro `skip` para leer con
  retraso. Las demás fuentes no cambian.

## Estado

| Parte | Estado |
|---|---|
| `tools/feishin-tap/audioviz_tap.py` (helper, dentro del sandbox) | ✅ hecho y probado |
| `tools/feishin-tap/install.sh` (asoundrc + helper) | ✅ hecho, instalado para el KA11 |
| `tools/feishin-tap/tap_probe.py` (receptor de diagnóstico) | ✅ hecho |
| `tools/feishin-tap/verify_bitperfect.py` | ✅ hecho, 3/3 bit-perfect (también con `--audio-stream-silence`) |
| Feishin real con `alsa/ka11_tap` + `--audio-stream-silence=yes` | ✅ en uso, confirmado por el usuario |
| Fuente `alsatap` en audioviz | ✅ hecha, probada con datos sintéticos y con Feishin real |
| `tools/feishin-tap/test_alsatap.py` (prueba sintética de la fuente) | ✅ 15/15 |

### Pendiente

- Si a 0 ms se notara movimiento a saltos (la ventana avanza de a un paquete
  de ~20–25 ms), probar `AUDIOVIZ_TAP_DELAY_MS=25`.
- Opcional: una fuente "auto" que use `alsatap` cuando haya datos del tap y
  `pipewire` cuando no, para no cambiar a mano entre Feishin en `hw:` y el resto
  del sistema.
- Opcional: retraso y ruta del socket en el panel o en la config, en vez de solo
  la variable de entorno.
- **Windows (Feishin + MPV en WASAPI exclusivo):** plan completo en
  [WINDOWS.md](WINDOWS.md). Se hará en la PC con Windows.
