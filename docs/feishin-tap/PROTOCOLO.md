# Protocolo del tap (versión 1)

Lo envía `tools/feishin-tap/audioviz_tap.py` y lo recibe audioviz (o
`tap_probe.py`).

## Transporte

- Socket Unix de **datagramas** (`SOCK_DGRAM`).
- Ruta: `$XDG_RUNTIME_DIR/app/org.jeffvli.feishin/audioviz-tap.sock`
  (`/run/user/UID/...`, igual dentro y fuera del sandbox). Se puede forzar con
  `AUDIOVIZ_TAP_SOCKET` en el entorno del helper.
- **El receptor hace `bind`**; el helper solo hace `sendto`, con `MSG_DONTWAIT`.
  - Sin receptor (`ENOENT`/`ECONNREFUSED`): el helper descarta y vuelve a
    intentar cada 0,5 s.
  - Cola del receptor llena (`EAGAIN`): se descarta ese paquete.
- Conviene que el receptor borre un socket viejo antes del `bind` y suba
  `SO_RCVBUF` (`tap_probe.py` usa 4 MiB).
- Elegimos datagramas porque cada paquete es atómico y autocontenido: no hay
  conexión que mantener, un paquete perdido no desalinea el stream, y el
  receptor puede reiniciarse cuando quiera.

## Datagrama

```
offset  tipo   campo
0       4s     magic        b"AVTP"
4       u8     version      1
5       u8     format       ver tabla
6       u16    channels
8       u32    rate         Hz
12      u32    stream_id    cambia cada vez que MPV abre el dispositivo
16      u64    frame_index  frames del stream anteriores a este paquete
24      ...    payload      PCM intercalado, en el formato nativo del DAC
```

Little-endian, sin relleno: `struct.Struct("<4sBBHIIQ")`, 24 bytes.

| format | ALSA | bytes/muestra | a float32 |
|---|---|---|---|
| 1 | U8 | 1 | `(x - 128) / 128` |
| 2 | S16_LE | 2 | `x / 2**15` |
| 3 | S24_3LE | 3 | ampliar a int32 (`<< 8`) y `/ 2**31` |
| 4 | S32_LE | 4 | `x / 2**31` (24 bit de MPV vienen alineados a la izquierda) |
| 5 | FLOAT_LE | 4 | tal cual |

- El payload tiene siempre frames completos, como máximo 32 KiB por paquete.
- **Pérdidas**: si `frame_index` es mayor que el esperado (el anterior +
  frames del anterior), faltan esos frames. Para un visualizador basta con
  seguir; no hay retransmisión.
- **Nuevo `stream_id`**: MPV cerró y reabrió el dispositivo (otra tasa u otro
  formato, stop/seek según el caso). Hay que reconfigurar el buffer.
- **Pausa**: no llegan paquetes (MPV pausa el hw y deja de escribir).

## Cambios de versión

Cualquier cambio en la cabecera sube `version`. El receptor descarta las
versiones que no conoce.
