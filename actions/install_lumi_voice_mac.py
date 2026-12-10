"""Instala Lumi Voice en segundo plano en Mac: puente + túnel, sin Terminal.

Uso:  python actions/install_lumi_voice_mac.py
      python actions/install_lumi_voice_mac.py --uninstall
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ROOT = BASE_DIR.parent
PYTHON = ROOT / "venv" / "bin" / "python"
AGENTS = Path.home() / "Library" / "LaunchAgents"
LOGS = BASE_DIR / "logs"


def _plist(label: str, script: str, log_name: str) -> dict:
    return {
        "Label": label,
        "ProgramArguments": [str(PYTHON), str(BASE_DIR / "actions" / script)],
        "WorkingDirectory": str(BASE_DIR),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOGS / log_name),
        "StandardErrorPath": str(LOGS / log_name),
    }


SERVICES = [
    ("com.lumi.voice.bridge", "elevenlabs_bridge.py", "lumi_bridge.log"),
    ("com.lumi.voice.tunnel", "run_lumi_tunnel.py", "lumi_tunnel_service.log"),
]


def _launchctl(*args: str) -> None:
    subprocess.run(["launchctl", *args], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)


def install() -> None:
    if sys.platform != "darwin":
        raise SystemExit("Este instalador es solo para Mac.")
    if not PYTHON.exists():
        raise SystemExit(f"No encuentro el Python de Lumi en {PYTHON}")
    tailscale = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    use_tailscale = tailscale.exists()
    if not use_tailscale and not (Path.home() / "bin" / "cloudflared").exists():
        raise SystemExit("Instala Tailscale o cloudflared antes de seguir.")
    AGENTS.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    uid = os.getuid()
    services = SERVICES[:1] if use_tailscale else SERVICES
    for label, script, log_name in services:
        path = AGENTS / f"{label}.plist"
        with path.open("wb") as f:
            plistlib.dump(_plist(label, script, log_name), f)
        _launchctl("bootout", f"gui/{uid}/{label}")
        _launchctl("bootstrap", f"gui/{uid}", str(path))
        _launchctl("kickstart", "-k", f"gui/{uid}/{label}")
        print(f"✓ {label} instalado y arrancado")
    if use_tailscale:
        # Dirección estable https://<mac>.<tailnet>.ts.net/voice
        _launchctl("bootout", f"gui/{uid}/com.lumi.voice.tunnel")
        result = subprocess.run(
            [str(tailscale), "funnel", "--bg", "5059"],
            capture_output=True, text=True, timeout=120)
        output = (result.stdout or "") + (result.stderr or "")
        print(output.strip())
        match = re.search(r"https://[a-z0-9.-]+\.ts\.net", output)
        if match:
            url = match.group(0) + "/voice"
            (BASE_DIR / "config").mkdir(parents=True, exist_ok=True)
            (BASE_DIR / "config" / "lumi_voice_url.txt").write_text(
                url + "\n", encoding="utf-8")
            print(f"Dirección estable de Lumi Voice: {url}")
        else:
            print("Tailscale Funnel aún no está activado: sigue el enlace que "
                  "muestre Tailscale y vuelve a ejecutar este instalador.")
    print()
    print("Lumi Voice ya funciona en segundo plano y arrancará sola al iniciar sesión.")
    print("Ya no necesitas dejar Terminal abierta.")


def uninstall() -> None:
    uid = os.getuid()
    for label, _, _ in SERVICES:
        _launchctl("bootout", f"gui/{uid}/{label}")
        (AGENTS / f"{label}.plist").unlink(missing_ok=True)
        print(f"✓ {label} desinstalado")


if __name__ == "__main__":
    uninstall() if "--uninstall" in sys.argv else install()
