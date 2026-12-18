#!/usr/bin/env bash
# Instala el tap ALSA de audioviz en el sandbox de Feishin (flatpak).
#
#   tools/feishin-tap/install.sh              # tap para la tarjeta KA11
#   tools/feishin-tap/install.sh KA11 Otra    # un tap por tarjeta (ids de /proc/asound)
#   tools/feishin-tap/install.sh --uninstall  # quita el bloque y el helper
#
# Que hace:
#   - copia audioviz_tap.py a ~/.var/app/org.jeffvli.feishin/config/alsa/
#   - escribe en ~/.var/app/org.jeffvli.feishin/config/alsa/asoundrc un PCM
#     '<tarjeta>_tap' por tarjeta, entre marcadores (el resto del archivo, si
#     existe, no se toca). Ese asoundrc solo lo lee el ALSA del sandbox de
#     Feishin: el sistema y PipeWire no se enteran.
#
# Despues: reiniciar Feishin y elegir 'alsa/<tarjeta>_tap' como dispositivo de
# audio de MPV. Ver docs/feishin-tap/README.md.
set -euo pipefail

APP_ID="org.jeffvli.feishin"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="$HOME/.var/app/$APP_ID/config/alsa"
RC="$DEST/asoundrc"
BEGIN="# >>> audioviz tap (generado por tools/feishin-tap/install.sh) >>>"
END="# <<< audioviz tap <<<"

strip_block() {
    # Quita el bloque entre marcadores (si existe) y deja el resto intacto.
    [[ -f "$RC" ]] || return 0
    awk -v b="$BEGIN" -v e="$END" '
        $0 == b {skip = 1; next}
        $0 == e {skip = 0; next}
        !skip' "$RC" > "$RC.tmp"
    mv "$RC.tmp" "$RC"
    # Si solo quedaron lineas vacias, el archivo era nuestro: borrarlo.
    if ! grep -q '[^[:space:]]' "$RC"; then rm -f "$RC"; fi
}

if [[ "${1:-}" == "--uninstall" ]]; then
    strip_block
    rm -f "$DEST/audioviz_tap.py"
    echo "Tap desinstalado. Reinicia Feishin y vuelve a elegir el dispositivo hw: de siempre."
    exit 0
fi

if [[ ! -d "$HOME/.var/app/$APP_ID" ]]; then
    echo "No encuentro el flatpak de Feishin ($APP_ID). Lo abriste alguna vez?" >&2
    exit 1
fi

CARDS=("$@")
[[ ${#CARDS[@]} -eq 0 ]] && CARDS=("KA11")

mkdir -p "$DEST"
install -m 0644 "$HERE/audioviz_tap.py" "$DEST/audioviz_tap.py"

block="$BEGIN"$'\n'
for card in "${CARDS[@]}"; do
    if [[ ! -e "/proc/asound/$card" ]]; then
        echo "Aviso: la tarjeta '$card' no esta conectada ahora (ids en /proc/asound/cards)." >&2
    fi
    name="$(tr '[:upper:]' '[:lower:]' <<<"$card" | tr -c 'a-z0-9\n' '_')_tap"
    block+="
# Tee hacia hw:CARD=$card: el DAC recibe los bytes de MPV sin conversion
# (slave hw, no plughw) y una copia va a audioviz por audioviz_tap.py.
pcm.$name {
    type file
    slave.pcm \"hw:CARD=$card,DEV=0\"
    file {
        @func concat
        strings [
            \"|exec python3 -I \"
            { @func getenv vars [ XDG_CONFIG_HOME ] default \"~/.config\" }
            \"/alsa/audioviz_tap.py\"
        ]
    }
    format \"wav\"
    hint {
        show on
        description \"$card + tap audioviz (bit-perfect)\"
    }
}
"
done
block+="$END"

strip_block
{ [[ -f "$RC" ]] && cat "$RC" && echo; printf '%s\n' "$block"; } > "$RC.tmp"
mv "$RC.tmp" "$RC"

echo "Instalado en $DEST"
for card in "${CARDS[@]}"; do
    echo "  dispositivo: alsa/$(tr '[:upper:]' '[:lower:]' <<<"$card" | tr -c 'a-z0-9\n' '_')_tap"
done
echo "Reinicia Feishin y eligelo en Configuracion > Reproduccion > Dispositivo de audio."
