#!/bin/bash
cd "$(dirname "$0")" || exit 1
clear
echo "Instalando Lumi Voice en segundo plano..."
echo
PY="$HOME/Library/Application Support/Lumi/venv/bin/python"
if [ -x "$PY" ]; then
  "$PY" actions/install_lumi_voice_mac.py
else
  python3 actions/install_lumi_voice_mac.py
fi
echo
read -r -p "Pulsa Enter para cerrar. Lumi Voice seguirá funcionando sin Terminal."
