#!/bin/bash
# Puente ElevenLabs <-> Lumi (Mac)
cd "$(dirname "$0")" || exit 1
clear
echo "Arrancando el puente ElevenLabs <-> Lumi..."
echo "Recuerda: Lumi tiene que estar arrancado."
echo
PY="$HOME/Library/Application Support/Lumi/venv/bin/python"
if [ -x "$PY" ]; then
  "$PY" actions/elevenlabs_bridge.py
else
  python3 actions/elevenlabs_bridge.py
fi
echo
read -r -p "Pulsa Enter para cerrar..."
