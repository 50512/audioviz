"""Extractor de metadata para Linux, basado en MPRIS2 (D-Bus) via dbus-fast.

MPRIS es el estandar freedesktop con el que los reproductores publican "que
suena": cada uno toma en el bus de SESION un nombre `org.mpris.MediaPlayer2.*` y
expone en /org/mpris/MediaPlayer2 la interfaz org.mpris.MediaPlayer2.Player
(PlaybackStatus, Metadata con xesam:* / mpris:artUrl, ...). Es lo mismo que leen
el applet multimedia de KDE Plasma, GNOME Shell, playerctl, etc.

Igual que el monitor de winrt, este NO sondea: reacciona a senales.

    * NameOwnerChanged  -> aparecio / se fue un reproductor
    * PropertiesChanged -> cambio la metadata o el estado de un reproductor

Todo corre en un loop de asyncio dentro de un hilo propio; dbus-fast despacha
las senales en ese mismo loop, asi que el estado interno se toca desde un solo
hilo y no necesita locks. Lo unico que sale del loop son las descargas de
caratula (hilos daemon) que devuelven su resultado al loop.

Solo LECTURA: no se usan los metodos de control (PlayPause, Next, ...).

Multiplexado (al estilo de KDE): pueden coexistir varios reproductores (Feishin,
el navegador, mpv...). Se muestra uno solo:
    1. entre los que estan en Playing, el que empezo a reproducir mas tarde;
    2. si ninguno reproduce, el que ya se mostraba (si sigue vivo y tiene pista);
    3. si no, el que tuvo actividad mas reciente y tiene pista.
Un reproductor sin pista (p.ej. Chromium en Stopped con Metadata vacia) nunca se
elige: no tiene nada que mostrar.

La caratula llega como URL (mpris:artUrl): file://, http(s):// o data:. Se
descarga solo cuando cambia la URL y, como en winrt, se publica deduplicada por
hash para no forzar a la GUI a redecodificar la misma imagen.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from ..base import NO_ART, MediaInfo, _LatestBox

_MPRIS_PREFIX = "org.mpris.MediaPlayer2."
_MPRIS_PATH = "/org/mpris/MediaPlayer2"
_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
_PROPS_IFACE = "org.freedesktop.DBus.Properties"
_DBUS_NAME = "org.freedesktop.DBus"
_DBUS_PATH = "/org/freedesktop/DBus"

# Reglas de match: sin ellas el bus no nos reenvia senales ajenas.
_MATCH_RULES = (
    f"type='signal',sender='{_DBUS_NAME}',interface='{_DBUS_NAME}',"
    f"member='NameOwnerChanged',arg0namespace='org.mpris.MediaPlayer2'",
    f"type='signal',interface='{_PROPS_IFACE}',member='PropertiesChanged',"
    f"path='{_MPRIS_PATH}',arg0='{_PLAYER_IFACE}'",
)

# PlaybackStatus de MPRIS -> nombre estable que consume el visualizador.
# MediaInfo.is_playing compara contra "PLAYING", asi que es parte del contrato.
_STATUS_NAMES = {"Playing": "PLAYING", "Paused": "PAUSED", "Stopped": "STOPPED"}

_ART_TIMEOUT = 5.0                   # segundos por descarga de caratula
_ART_MAX_BYTES = 16 * 1024 * 1024    # tope defensivo: una caratula no pesa esto
_ART_SCHEMES = ("file", "http", "https", "data")


def _unwrap(value):
    return value.value if isinstance(value, Variant) else value


def _text(value) -> str:
    """xesam:artist es una LISTA de strings; title/album son string. Cualquier
    otra cosa (ausente, tipo raro) se trata como vacio."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return ", ".join(v for v in value if isinstance(v, str) and v)
    return ""


def _download_art(url: str) -> bytes | None:
    """Bytes crudos de la caratula, o None si no se pudo. Bloqueante: corre en
    un hilo aparte, nunca en el loop."""
    if url.startswith("/"):  # algunos reproductores mandan una ruta sin esquema
        url = "file://" + urllib.parse.quote(url)
    if urllib.parse.urlsplit(url).scheme not in _ART_SCHEMES:
        return None
    try:
        with urllib.request.urlopen(url, timeout=_ART_TIMEOUT) as resp:
            data = resp.read(_ART_MAX_BYTES + 1)
    except Exception:
        return None
    if not data or len(data) > _ART_MAX_BYTES:
        return None
    return data


@dataclass
class _Player:
    name: str                    # nombre conocido: org.mpris.MediaPlayer2.Xxx
    owner: str                   # nombre unico (:1.234), el que firma las senales
    status: str = ""             # PlaybackStatus crudo de MPRIS
    metadata: dict = field(default_factory=dict)  # ya sin Variants
    playing_since: float = 0.0   # monotonic del ultimo paso a Playing
    last_active: float = 0.0     # monotonic del ultimo cambio de estado/pista

    def title(self) -> str:
        title = _text(self.metadata.get("xesam:title"))
        if title:
            return title
        # Sin tags (p.ej. mpv con un archivo suelto): como KDE, caemos al nombre
        # del archivo de xesam:url.
        url = _text(self.metadata.get("xesam:url"))
        if url:
            path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
            return os.path.basename(path.rstrip("/"))
        return ""

    def has_track(self) -> bool:
        return bool(self.title())


class MprisMediaMonitor:
    """Monitor de metadata/caratula por senales MPRIS. Cumple el contrato
    `MediaMonitor`: start/stop/read/read_thumbnail."""

    def __init__(self) -> None:
        self._info_box = _LatestBox()   # MediaInfo | None
        self._thumb_box = _LatestBox()  # bytes | NO_ART | None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_future: asyncio.Future | None = None

        # --- estado que SOLO se toca desde el hilo del loop (sin locks) --------
        self._bus: MessageBus | None = None
        self._players: dict[str, _Player] = {}   # nombre conocido -> reproductor
        self._owners: dict[str, set[str]] = {}   # nombre unico -> nombres conocidos
        self._active: str | None = None          # nombre del reproductor mostrado
        self._last_info: MediaInfo | None = None
        self._art_url: str | None = None         # URL de la caratula pedida/mostrada
        self._thumb_hash: str | None = None      # hash de la ultima caratula publicada

    # --- API publica (contrato MediaMonitor) ---------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._call_on_loop(self._shutdown)
        if self._thread:
            self._thread.join(timeout=2.0)

    def read(self) -> MediaInfo | None:
        return self._info_box.get()

    def read_thumbnail(self):
        return self._thumb_box.get()

    # --- el loop de asyncio vive en su propio hilo ---------------------------

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except Exception:
            pass
        finally:
            try:
                self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            except Exception:
                pass
            self._loop.close()

    async def _serve(self) -> None:
        self._stop_future = self._loop.create_future()
        try:
            self._bus = await MessageBus(bus_type=BusType.SESSION).connect()
        except Exception:
            return  # sin bus de sesion no hay MPRIS; el visualizador corre sin barra
        bus = self._bus
        bus.add_message_handler(self._on_message)
        try:
            # Primero las reglas de match y DESPUES el listado: asi no se pierde
            # un reproductor que aparezca entre medio.
            for rule in _MATCH_RULES:
                await self._dbus_call("AddMatch", "s", [rule])
            names = await self._dbus_call("ListNames") or [[]]
            for name in names[0]:
                if name.startswith(_MPRIS_PREFIX) and name not in self._players:
                    owner = await self._dbus_call("GetNameOwner", "s", [name])
                    if owner:
                        await self._add_player(name, owner[0])
        except Exception:
            pass
        self._update()

        # Vivo hasta que stop() resuelva el future o se caiga el bus.
        disconnected = self._loop.create_task(bus.wait_for_disconnect())
        try:
            await asyncio.wait({self._stop_future, disconnected},
                               return_when=asyncio.FIRST_COMPLETED)
        finally:
            disconnected.cancel()
            try:
                bus.disconnect()
            except Exception:
                pass

    def _shutdown(self) -> None:
        if self._stop_future is not None and not self._stop_future.done():
            self._stop_future.set_result(None)

    def _call_on_loop(self, fn, *args) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:
                pass  # el loop se cerro justo entre el chequeo y la llamada

    # --- llamadas D-Bus ------------------------------------------------------

    async def _call(self, msg: Message) -> list | None:
        """Body de la respuesta, o None si el destino respondio con error (p.ej.
        el reproductor se cerro en el medio)."""
        reply = await self._bus.call(msg)
        if reply is None or reply.message_type != MessageType.METHOD_RETURN:
            return None
        return reply.body

    async def _dbus_call(self, member: str, signature: str = "", body=None):
        return await self._call(Message(
            destination=_DBUS_NAME, path=_DBUS_PATH, interface=_DBUS_NAME,
            member=member, signature=signature, body=body or []))

    async def _get_all(self, player: _Player) -> dict | None:
        body = await self._call(Message(
            destination=player.owner, path=_MPRIS_PATH, interface=_PROPS_IFACE,
            member="GetAll", signature="s", body=[_PLAYER_IFACE]))
        return body[0] if body else None

    # --- registro de reproductores -------------------------------------------

    async def _add_player(self, name: str, owner: str) -> None:
        player = _Player(name=name, owner=owner)
        self._players[name] = player
        self._owners.setdefault(owner, set()).add(name)
        await self._refresh_player(player)

    async def _refresh_player(self, player: _Player) -> None:
        try:
            props = await self._get_all(player)
        except Exception:
            props = None
        # Si mientras esperabamos el reproductor se fue (o lo reemplazo otro
        # dueno), esta respuesta ya no aplica.
        if props is None or self._players.get(player.name) is not player:
            return
        self._apply(player, props)
        self._update()

    def _remove_player(self, name: str) -> None:
        player = self._players.pop(name, None)
        if player is None:
            return
        names = self._owners.get(player.owner)
        if names is not None:
            names.discard(name)
            if not names:
                del self._owners[player.owner]

    # --- senales (despachadas por dbus-fast en el hilo del loop) -------------

    def _on_message(self, msg: Message):
        if msg.message_type != MessageType.SIGNAL:
            return None
        try:
            if msg.member == "NameOwnerChanged" and msg.interface == _DBUS_NAME:
                self._on_name_owner_changed(*msg.body)
            elif (msg.member == "PropertiesChanged" and msg.interface == _PROPS_IFACE
                  and msg.path == _MPRIS_PATH):
                self._on_properties_changed(msg.sender, *msg.body)
        except Exception:
            pass  # una senal malformada no debe tumbar el monitor
        return None  # no consumimos el mensaje: que otros handlers lo vean

    def _on_name_owner_changed(self, name: str, old: str, new: str) -> None:
        if not name.startswith(_MPRIS_PREFIX):
            return
        if old:
            self._remove_player(name)
        if new:
            self._loop.create_task(self._add_player(name, new))
        self._update()

    def _on_properties_changed(self, sender: str, iface: str, changed: dict,
                               invalidated: list) -> None:
        if iface != _PLAYER_IFACE:
            return
        for name in list(self._owners.get(sender, ())):
            player = self._players[name]
            self._apply(player, changed)
            # Propiedades invalidadas: el reproductor avisa que cambiaron pero no
            # manda el valor. Hay que pedirlas de nuevo.
            if {"PlaybackStatus", "Metadata"} & set(invalidated):
                self._loop.create_task(self._refresh_player(player))
        self._update()

    # --- estado --------------------------------------------------------------

    @staticmethod
    def _apply(player: _Player, props: dict) -> None:
        now = time.monotonic()
        if "PlaybackStatus" in props:
            status = _unwrap(props["PlaybackStatus"])
            status = status if isinstance(status, str) else ""
            if status != player.status:
                if status == "Playing":
                    player.playing_since = now
                player.status = status
                player.last_active = now
        if "Metadata" in props:
            raw = _unwrap(props["Metadata"])
            metadata = ({k: _unwrap(v) for k, v in raw.items()}
                        if isinstance(raw, dict) else {})
            if metadata != player.metadata:
                player.metadata = metadata
                player.last_active = now

    def _pick(self) -> _Player | None:
        """Elige el reproductor a mostrar (ver docstring del modulo)."""
        candidates = [p for p in self._players.values() if p.has_track()]
        playing = [p for p in candidates if p.status == "Playing"]
        if playing:
            return max(playing, key=lambda p: p.playing_since)
        current = self._players.get(self._active) if self._active else None
        if current is not None and current.has_track():
            return current
        if candidates:
            return max(candidates, key=lambda p: p.last_active)
        return None

    def _update(self) -> None:
        """Recalcula el reproductor activo y publica metadata/caratula si
        cambiaron."""
        player = self._pick()
        self._active = player.name if player else None
        if player is None:
            # Nada reproduciendo: limpiamos para no dejar datos viejos.
            info = MediaInfo()
            art_url = ""
        else:
            md = player.metadata
            info = MediaInfo(
                title=player.title(),
                artist=_text(md.get("xesam:artist")),
                album_title=_text(md.get("xesam:album")),
                playback_status=_STATUS_NAMES.get(player.status, ""),
            )
            art_url = _text(md.get("mpris:artUrl"))
        if info != self._last_info:
            self._last_info = info
            self._info_box.put(info)
        self._request_art(art_url)

    # --- caratula ------------------------------------------------------------

    def _request_art(self, url: str) -> None:
        if url == self._art_url:
            return  # misma URL: ya esta pedida o publicada
        self._art_url = url
        if not url:
            self._set_thumb(NO_ART)   # la pista actual no tiene caratula
            return

        def work() -> None:
            data = _download_art(url)
            self._call_on_loop(self._on_art_downloaded, url, data)

        threading.Thread(target=work, daemon=True).start()

    def _on_art_downloaded(self, url: str, data: bytes | None) -> None:
        if url != self._art_url:
            return  # llego tarde: ya cambio la pista, no pisamos la nueva
        # La URL nueva identifica OTRA imagen: si no se pudo bajar, es mas
        # honesto no mostrar nada que dejar pegada la caratula anterior.
        self._set_thumb(data if data else NO_ART)

    def _set_thumb(self, value) -> None:
        """Publica la caratula deduplicando por hash: solo cuando los bytes
        cambian de verdad (algunos reproductores rotan tokens en la URL sin que
        cambie la imagen)."""
        if value is NO_ART:
            if self._thumb_hash is not None:
                self._thumb_hash = None
                self._thumb_box.put(NO_ART)
            return
        digest = hashlib.md5(value).hexdigest()
        if digest != self._thumb_hash:
            self._thumb_hash = digest
            self._thumb_box.put(value)
