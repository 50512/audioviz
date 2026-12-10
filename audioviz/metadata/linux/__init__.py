"""Extractor de metadata para Linux (MPRIS2 por D-Bus).

El monitor vive en mpris_monitor.py y se importa perezosamente desde
`create_media_monitor()` del paquete padre, para no exigir dbus-fast fuera de
Linux.
"""
