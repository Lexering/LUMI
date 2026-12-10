"""
elevenlabs_bridge.py — Puente seguro entre ElevenLabs y Lumi.

ElevenLabs (en la nube) llama a este puente mediante una herramienta webhook.
El puente reenvía el mensaje al panel móvil local de Lumi (puerto 5057),
espera la respuesta de Lumi en el historial de conversación y la devuelve
como JSON para que el agente de ElevenLabs la diga en voz alta.

Seguridad:
  · Escucha solo en 127.0.0.1 (nadie de la red local puede llamarlo).
  · Exige un token largo:  Authorization: Bearer <token>
    El token se genera solo y se guarda en config/elevenlabs_bridge.json
    (esa carpeta está en .gitignore: el token nunca sube a GitHub).
  · Para llegar desde ElevenLabs hay que exponer SOLO este puerto con un
    túnel HTTPS (p. ej. Cloudflare Tunnel). Nunca expongas el puerto 5000
    de server.py: no tiene autenticación.

Uso:
  1. Arranca Lumi como siempre.
  2. Ejecuta:  python actions/elevenlabs_bridge.py
     (o doble clic en Iniciar_puente_elevenlabs.bat)
  3. Copia el token que muestra la consola en la herramienta webhook de
     ElevenLabs como cabecera secreta Authorization: Bearer <token>.

Endpoints:
  POST /ask          {"message": "qué tengo hoy en la agenda"}
                     -> {"ok": true, "response": "..."}
  POST /voice-audio  audio grabado -> {"transcript": "...", "response": "..."}
  GET  /voice        página móvil gratuita de Lumi (pide el token una vez)
  GET  /health       -> {"ok": true, "lumi_online": true}
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import uuid
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _base_dir()
MOBILE_CONFIG = BASE_DIR / "config" / "mobile.json"
BRIDGE_CONFIG = BASE_DIR / "config" / "elevenlabs_bridge.json"
HISTORY_DIR = BASE_DIR / "memory" / "history"

HOST = os.environ.get("LUMI_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("LUMI_BRIDGE_PORT", "5059"))
MAX_BODY = 16 * 1024
MAX_AUDIO = 8 * 1024 * 1024
MAX_MESSAGE = 4000
DEFAULT_TIMEOUT = 100          # ElevenLabs permite hasta 120 s por herramienta
_lock = threading.Lock()       # una petición cada vez: Lumi tiene una sola sesión
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _token() -> str:
    env = os.environ.get("LUMI_ELEVENLABS_TOKEN", "").strip()
    if env:
        return env
    cfg = _load_json(BRIDGE_CONFIG)
    tok = str(cfg.get("token") or "").strip()
    if len(tok) >= 24:
        return tok
    tok = secrets.token_urlsafe(32)
    cfg["token"] = tok
    cfg.setdefault("port", PORT)
    try:
        BRIDGE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        BRIDGE_CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[Puente] No pude guardar el token en {BRIDGE_CONFIG}: {e}")
    return tok


def _mobile_base() -> tuple[str, str]:
    """(url_base, pin) del panel móvil local de Lumi."""
    cfg = _load_json(MOBILE_CONFIG)
    port = int(cfg.get("port", 5057))
    scheme = "https" if cfg.get("https", True) else "http"
    return f"{scheme}://127.0.0.1:{port}", str(cfg.get("pin") or "")


def _mobile_request(path: str, pin: str, body: bytes | None = None, timeout: float = 10,
                    content_type: str | None = None) -> bytes:
    base, _ = _mobile_base()
    sep = "&" if "?" in path else "?"
    url = f"{base}{path}{sep}pin={urllib.parse.quote(pin)}"
    headers = {"Content-Type": content_type} if content_type else {}
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method="POST" if body is not None else "GET")
    ctx = None
    if base.startswith("https://"):
        # Certificado autofirmado de Lumi en localhost: no se puede verificar,
        # pero la conexión nunca sale de este ordenador.
        ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read()


def _history_counts() -> dict[str, int]:
    """Cuántos mensajes hay hoy (y ayer, por si cambia el día esperando)."""
    counts = {}
    for d in (date.today() - timedelta(days=1), date.today()):
        path = HISTORY_DIR / f"{d.isoformat()}.json"
        try:
            counts[d.isoformat()] = len(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            counts[d.isoformat()] = 0
    return counts


def _wait_response(before: dict[str, int], timeout: float) -> str:
    """Espera la primera respuesta nueva de Lumi en el historial."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for day, seen in list(before.items()):
            path = HISTORY_DIR / f"{day}.json"
            try:
                history = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            for entry in history[seen:]:
                if entry.get("role") in ("alberto", "ai", "lumi") and entry.get("text"):
                    return str(entry["text"]).strip()
            before[day] = len(history)
        # Si cambia el día mientras esperamos, vigila también el archivo nuevo.
        today = date.today().isoformat()
        before.setdefault(today, 0)
        time.sleep(0.5)
    return ""



def ensure_lumi(timeout: float = 60) -> bool:
    """Si Lumi está cerrada pero el Mac encendido, la arranca y espera."""
    if lumi_online():
        return True
    bundle = BASE_DIR.parent / "Lumi.app"
    try:
        if sys.platform == "darwin" and bundle.exists():
            print("[Puente] Lumi está cerrada: la arranco en el Mac")
            subprocess.Popen(["open", "-g", "-j", str(bundle)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif sys.platform == "darwin":
            subprocess.Popen([sys.executable, str(BASE_DIR / "lumi_guardian.pyw")],
                             cwd=str(BASE_DIR), stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"[Puente] No pude arrancar Lumi: {e}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lumi_online():
            return True
        time.sleep(2)
    return lumi_online()


def ask_lumi(message: str, timeout: float = DEFAULT_TIMEOUT, source: str = "ElevenLabs") -> str:
    _, pin = _mobile_base()
    if not pin:
        raise RuntimeError("Falta el PIN del panel móvil (config/mobile.json). Arranca Lumi una vez.")
    if not ensure_lumi():
        raise RuntimeError("Lumi no arrancó en el Mac. Revisa que el Mac esté encendido y despierto.")
    before = _history_counts()
    prompt = (
        f"[Mensaje de voz desde {source} en el móvil. "
        "Responde breve y claro, pensado para ser leído en voz alta] " + message
    )
    _mobile_request("/api/cmd", pin, body=prompt.encode("utf-8"))
    return _wait_response(before, timeout)


def ask_lumi_audio(audio: bytes, mime: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[str, str]:
    """Envía el audio al panel de Lumi: lo transcribe, se lo pasa y espera respuesta."""
    _, pin = _mobile_base()
    if not pin:
        raise RuntimeError("Falta el PIN del panel móvil (config/mobile.json). Arranca Lumi una vez.")
    if not ensure_lumi():
        raise RuntimeError("Lumi no arrancó en el Mac. Revisa que el Mac esté encendido y despierto.")
    before = _history_counts()
    transcript = _mobile_request(
        "/api/audio", pin, body=audio, timeout=60,
        content_type=mime or "audio/webm",
    ).decode("utf-8", "ignore").strip()
    if not transcript:
        return "", ""
    return transcript, _wait_response(before, timeout)



def _new_job(kind: str, payload, mime: str = "") -> str:
    job_id = uuid.uuid4().hex
    with _jobs_lock:
        # Limpia trabajos viejos para no acumular memoria.
        cutoff = time.time() - 900
        for old in [k for k, v in _jobs.items() if v.get("created", 0) < cutoff]:
            _jobs.pop(old, None)
        _jobs[job_id] = {"status": "queued", "created": time.time(),
                         "transcript": "", "response": "", "error": ""}

    def run():
        with _lock:
            with _jobs_lock:
                if job_id in _jobs:
                    _jobs[job_id]["status"] = "working"
            try:
                if kind == "audio":
                    transcript, response = ask_lumi_audio(payload, mime)
                    if not transcript:
                        raise RuntimeError("No pude transcribir el audio. Inténtalo otra vez.")
                else:
                    transcript, response = payload, ask_lumi(
                        payload, source="Lumi Voice gratis")
                if not response:
                    raise RuntimeError("Lumi no respondió a tiempo. Puede seguir trabajando en la tarea.")
                result = {"status": "done", "transcript": transcript, "response": response}
            except Exception as e:
                result = {"status": "error", "error": str(e)}
            with _jobs_lock:
                if job_id in _jobs:
                    _jobs[job_id].update(result)

    threading.Thread(target=run, daemon=True).start()
    return job_id


def lumi_online() -> bool:
    try:
        _, pin = _mobile_base()
        if not pin:
            return False
        data = json.loads(_mobile_request("/api/state", pin, timeout=5))
        return data.get("state") not in (None, "OFFLINE")
    except Exception:
        return False


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # sin ruido en consola
        pass

    def _send_json(self, obj: dict, code: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        given = header[7:].strip() if header.lower().startswith("bearer ") else ""
        if not given:
            given = self.headers.get("X-Lumi-Token", "").strip()
        return bool(given) and secrets.compare_digest(given, _token())

    def _send_html(self, html: str):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        route = self.path.split("?")[0]
        if route in ("/", "/voice"):
            try:
                from lumi_voice_page import VOICE_PAGE
            except ImportError:
                from actions.lumi_voice_page import VOICE_PAGE
            self._send_html(VOICE_PAGE)
            return
        if route.startswith("/job/"):
            if not self._authorized():
                self._send_json({"ok": False, "error": "unauthorized"}, 401)
                return
            job_id = route.rsplit("/", 1)[-1]
            with _jobs_lock:
                job = dict(_jobs.get(job_id) or {})
            if not job:
                self._send_json({"ok": False, "error": "job not found"}, 404)
                return
            self._send_json({"ok": True, **job})
            return
        if route != "/health":
            self._send_json({"ok": False, "error": "not found"}, 404)
            return
        if not self._authorized():
            self._send_json({"ok": False, "error": "unauthorized"}, 401)
            return
        self._send_json({"ok": True, "lumi_online": lumi_online()})

    def do_POST(self):
        route = self.path.split("?")[0]
        if route not in ("/ask", "/ask-async", "/voice-audio", "/voice-tts"):
            self._send_json({"ok": False, "error": "not found"}, 404)
            return
        if not self._authorized():
            self._send_json({"ok": False, "error": "unauthorized"}, 401)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        limit = MAX_AUDIO if route == "/voice-audio" else MAX_BODY
        if length <= 0 or length > limit:
            self._send_json({"ok": False, "error": "bad body"}, 400)
            return
        if route == "/voice-audio":
            self._handle_voice_audio(length)
            return
        if route == "/ask-async":
            self._handle_ask_async(length)
            return
        if route == "/voice-tts":
            self._handle_voice_tts(length)
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json({"ok": False, "error": "invalid json"}, 400)
            return
        params = data.get("parameters") if isinstance(data.get("parameters"), dict) else {}
        message = str(
            data.get("message") or data.get("text")
            or params.get("message") or params.get("text") or ""
        ).strip()[:MAX_MESSAGE]
        if not message:
            self._send_json({"ok": False, "error": "empty message"}, 400)
            return
        try:
            timeout = float(data.get("timeout") or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        timeout = max(10.0, min(timeout, 115.0))

        if not _lock.acquire(blocking=False):
            self._send_json(
                {"ok": False, "error": "Lumi está ocupado con otra petición. Inténtalo en unos segundos."},
                409,
            )
            return
        source = "Lumi Voice gratis" if data.get("source") == "free_voice" else "ElevenLabs"
        try:
            print(f"[Puente] {source} -> Lumi ({len(message)} caracteres)")
            response = ask_lumi(message, timeout=timeout, source=source)
        except urllib.error.URLError:
            self._send_json(
                {"ok": False, "error": "No pude conectar con Lumi. ¿Está arrancado en el ordenador?"},
                502,
            )
            return
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, 502)
            return
        finally:
            _lock.release()

        if not response:
            self._send_json(
                {"ok": False, "error": "Lumi no respondió a tiempo. Puede seguir trabajando en la tarea."},
                504,
            )
            return
        print(f"[Puente] Lumi -> {source} ({len(response)} caracteres)")
        self._send_json({"ok": True, "response": response, "result": response})



    def _handle_voice_audio(self, length: int):
        audio = self.rfile.read(length)
        mime = (self.headers.get("Content-Type") or "audio/webm").split(";")[0].strip()
        job_id = _new_job("audio", audio, mime)
        print(f"[Puente] Lumi Voice gratis -> Lumi (audio {len(audio)} bytes, trabajo {job_id[:8]})")
        self._send_json({"ok": True, "job_id": job_id, "status": "queued"}, 202)

    def _handle_ask_async(self, length: int):
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json({"ok": False, "error": "invalid json"}, 400)
            return
        message = str(data.get("message") or data.get("text") or "").strip()[:MAX_MESSAGE]
        if not message:
            self._send_json({"ok": False, "error": "empty message"}, 400)
            return
        job_id = _new_job("text", message)
        print(f"[Puente] Lumi Voice gratis -> Lumi ({len(message)} caracteres, trabajo {job_id[:8]})")
        self._send_json({"ok": True, "job_id": job_id, "status": "queued"}, 202)



    def _handle_voice_tts(self, length: int):
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json({"ok": False, "error": "invalid json"}, 400)
            return
        text = str(data.get("text") or "").strip()[:2000]
        if not text:
            self._send_json({"ok": False, "error": "empty text"}, 400)
            return
        _, pin = _mobile_base()
        if not pin:
            self._send_json({"ok": False, "error": "Falta el PIN del panel móvil."}, 502)
            return
        try:
            audio = _mobile_request(
                "/api/tts?text=" + urllib.parse.quote(text), pin, timeout=60)
        except Exception:
            audio = b""
        if not audio:
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(audio)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(audio)


def main():
    token = _token()
    server = ThreadingHTTPServer((HOST, PORT), _Handler)
    print("=" * 64)
    print(f"Puente Lumi Voice/ElevenLabs <-> Lumi en http://{HOST}:{PORT}")
    print(f"Lumi Voice gratis: http://{HOST}:{PORT}/voice")
    print(f"Lumi en línea: {'sí' if lumi_online() else 'no (arranca Lumi)'}")
    print()
    print("Token para la herramienta webhook de ElevenLabs")
    print("(cabecera secreta  Authorization: Bearer <token> ):")
    print(token)
    print()
    print("No compartas este token. Ctrl+C para parar el puente.")
    print("=" * 64)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nPuente parado.")


if __name__ == "__main__":
    main()
