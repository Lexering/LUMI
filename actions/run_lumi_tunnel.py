"""Arranca Cloudflare Tunnel y guarda la dirección actual de Lumi Voice."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
URL_FILE = BASE_DIR / "config" / "lumi_voice_url.txt"
LOG_FILE = BASE_DIR / "logs" / "lumi_tunnel.log"


def main() -> int:
    cloudflared = Path.home() / "bin" / "cloudflared"
    if not cloudflared.exists():
        cloudflared = Path("cloudflared")
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    URL_FILE.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [str(cloudflared), "tunnel", "--protocol", "http2",
         "--url", "http://127.0.0.1:5059"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    assert proc.stdout is not None
    with LOG_FILE.open("a", encoding="utf-8") as log:
        for line in proc.stdout:
            log.write(line)
            log.flush()
            print(line, end="")
            match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if match:
                URL_FILE.write_text(match.group(0) + "/voice\n", encoding="utf-8")
    return proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
