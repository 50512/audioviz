"""Fuentes exclusivas de Linux.

La captura del sistema aca va por PipeWire/PulseAudio (el monitor del sink de
salida), no por WASAPI: ver pipewire.PipeWireSource. Se apoya en el binario
`parec` (pipewire-pulse / pulseaudio) leyendo PCM crudo por una tuberia, asi que
no arrastra ninguna dependencia de Python -- por eso el registro de sources la
importa de forma perezosa igual que las de Windows.

alsa_tap.AlsaTapSource cubre el caso que PipeWire no ve: MPV (Feishin) escribiendo
directo al DAC por hw:. Recibe una copia del PCM por un socket Unix desde un PCM
`file` de ALSA en el sandbox de Feishin (ver docs/feishin-tap/).
"""
