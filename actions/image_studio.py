"""
image_studio.py — Lumi crea y edita imágenes (Gemini «Nano Banana»)

  · Crear:  "Lumi, hazme una imagen de un Lamborghini en Aberdeen de noche"
  · Editar: "quítale el fondo", "ponla en estilo anime", "añade un sombrero"…
            sobre la última imagen, una foto tuya, lo que hay en pantalla o la webcam.
  · Guarda en  Imágenes\\Lumi , la abre y, si quieres, te la manda a Telegram.

Usa tu misma clave de Gemini (config/api_keys.json). La generación de imágenes se cobra
aparte en Gemini (unos céntimos por imagen).
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from actions import documents

# Orden de preferencia. Solo se usan los que tu clave tiene de verdad (se consulta a Google).
IMAGE_MODELS = ["gemini-nano-banana-2.1", "gemini-3.1-flash-image", "gemini-3.1-flash-lite-image",
                "gemini-2.5-flash-image", "gemini-3-pro-image", "gemini-3.1-flash-image-preview",
                "gemini-3-pro-image-preview"]
_available: list[str] | None = None
_no_quota_until = 0.0


_img_client = None


def _image_client():
    """A separate Gemini key just for images (config/api_keys.json -> gemini_image_key), else the normal one."""
    global _img_client
    if _img_client is None:
        try:
            cfg = json.loads((documents._base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8-sig"))
            k = (cfg.get("gemini_image_key") or "").strip()
            if k:
                from google import genai
                _img_client = genai.Client(api_key=k)
        except Exception:
            _img_client = None
    return _img_client or documents._gemini()


def _models(client) -> list[str]:
    """Modelos de imagen disponibles para tu clave, en orden de preferencia."""
    global _available
    if _available is None:
        try:
            names = [m.name.split("/")[-1] for m in client.models.list() if "image" in m.name]
            pref = [m for m in IMAGE_MODELS if m in names]
            extra = [m for m in names if m not in pref and "gemini" in m]
            _available = pref + extra or list(IMAGE_MODELS)
        except Exception:
            _available = list(IMAGE_MODELS)
    return _available


def _explain(errors: list[tuple[str, str]]) -> str:
    """Convierte los errores de Google en algo que se entienda."""
    joined = " ".join(e for _, e in errors).lower()
    if "resource_exhausted" in joined or "429" in joined or "quota" in joined:
        import re as _re
        m = _re.search(r"retrydelay'?\"?:\s*'?\"?(\d+)s", joined)
        wait = ""
        if m:
            h = int(m.group(1)) / 3600
            wait = f" Google dice que reintentes en {h:.0f} horas." if h >= 1 else " Reintenta en unos minutos."
        limit0 = "limit: 0" in joined or "limit\": 0" in joined or "free_tier" in joined
        return ("Tu clave de Gemini no tiene cupo para generar imágenes"
                + (" (en el plan gratuito de la API el límite de imágenes es 0)" if limit0 else "")
                + "." + wait + " Para usarlo hay que activar la facturación de la API en aistudio.google.com "
                "(la suscripción de la app de Gemini no cuenta para la API).")
    if "permission" in joined or "403" in joined or "billing" in joined:
        return "Tu clave no tiene permiso para los modelos de imagen: activa la facturación en aistudio.google.com."
    return "Ningún modelo de imagen respondió: " + " | ".join(f"{m}: {e[:150]}" for m, e in errors[-3:])
ASPECTS = {"1:1", "3:2", "2:3", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"}
ASPECT_WORDS = {"cuadrada": "1:1", "cuadrado": "1:1", "horizontal": "16:9", "panoramica": "21:9",
                "vertical": "9:16", "movil": "9:16", "story": "9:16", "historia": "9:16",
                "fondo de pantalla": "16:9", "wallpaper": "16:9", "retrato": "3:4", "instagram": "4:5"}
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

_last: Path | None = None          # última imagen creada o editada (para "cámbiale…")


# ═══════════════════════════ CARPETAS ═══════════════════════════
def pictures_dir() -> Path:
    base = None
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                base = Path(os.path.expandvars(winreg.QueryValueEx(k, "My Pictures")[0]))
        except Exception:
            base = None
    base = base or (Path.home() / "Pictures")
    d = base / "Lumi"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_image(query: str = "") -> Path | None:
    """Ruta exacta, 'la última', o búsqueda por palabras en Imágenes, Escritorio y Descargas."""
    q = (query or "").strip().strip('"')
    if q and Path(q).expanduser().exists():
        return Path(q).expanduser()
    roots = [pictures_dir(), pictures_dir().parent, documents.known_folder("desktop"),
             documents.known_folder("downloads")]
    files = []
    for r in roots:
        try:
            files += [f for f in r.iterdir() if f.is_file() and f.suffix.lower() in IMG_EXTS]
        except Exception:
            pass
    if not files:
        return None
    words = [w for w in documents._norm(q).split() if len(w) > 2 and w not in
             {"imagen", "foto", "la", "el", "de", "mi", "que", "esta", "esa", "ultima", "ultimo", "reciente"}]
    if not words:
        return max(files, key=lambda f: f.stat().st_mtime)
    scored = [(sum(w in documents._norm(f.stem) for w in words), f.stat().st_mtime, f) for f in files]
    scored = [s for s in scored if s[0]]
    return max(scored)[2] if scored else None


# ═══════════════════════════ GEMINI ═══════════════════════════
def _aspect(value: str, prompt: str = "") -> str:
    v = (value or "").strip()
    if v in ASPECTS:
        return v
    text = documents._norm(f"{value} {prompt}")
    for word, ar in ASPECT_WORDS.items():
        if word in text:
            return ar
    return "1:1"


def _config(aspect: str | None):
    from google.genai import types
    if not aspect:                                      # editar: conservar el formato de la original
        return types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]), True
    try:
        return types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"],
                                           image_config=types.ImageConfig(aspect_ratio=aspect)), True
    except Exception:                                   # SDK antiguo sin image_config
        return types.GenerateContentConfig(response_modalities=["TEXT", "IMAGE"]), False


def _extract(resp) -> tuple[bytes | None, str]:
    import base64
    img, text = None, []
    try:
        for part in resp.candidates[0].content.parts or []:
            data = getattr(getattr(part, "inline_data", None), "data", None)
            if data and img is None:
                img = base64.b64decode(data) if isinstance(data, str) else bytes(data)
            elif getattr(part, "text", None):
                text.append(part.text.strip())
    except Exception:
        pass
    return img, " ".join(t for t in text if t)


# ═══════════════════════════ OPENAI (ChatGPT) ═══════════════════════════
OPENAI_MODELS = ["gpt-image-2.6-sunburst", "gpt-image-2.5-sunburst", "gpt-image-2.5-flare", "gpt-image-2"]
OPENAI_QUALITY = "high"
_openai_ok: str | None = None


def _openai_key() -> str:
    try:
        cfg = json.loads((documents._base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8-sig"))
        return (cfg.get("openai_api_key") or "").strip()
    except Exception:
        return ""


def _openai_size(aspect: str | None) -> str:
    a = aspect or "1:1"
    try:
        w, h = (float(x) for x in a.split(":"))
    except Exception:
        w, h = 1, 1
    return "1536x1024" if w / h > 1.15 else ("1024x1536" if h / w > 1.15 else "1024x1024")


def openai_image(prompt: str, aspect: str | None = "1:1", source: bytes | None = None,
                 source_mime: str = "image/png") -> tuple[bytes, str, str]:
    """Same image engine as ChatGPT (OpenAI Images API). Needs an OpenAI API key with credit."""
    import base64
    import requests
    global _openai_ok
    key = _openai_key()
    if not key:
        raise RuntimeError("sin clave de OpenAI")
    hdr = {"Authorization": f"Bearer {key}"}
    models = ([_openai_ok] if _openai_ok else []) + [m for m in OPENAI_MODELS if m != _openai_ok]
    last = ""
    for model in models:
        try:
            if source:
                ext = "jpg" if "jpeg" in source_mime else "png"
                r = requests.post("https://api.openai.com/v1/images/edits", headers=hdr, timeout=240,
                                  data={"model": model, "prompt": prompt, "size": _openai_size(aspect), "quality": OPENAI_QUALITY},
                                  files={"image[]": (f"foto.{ext}", source, source_mime)})
            else:
                r = requests.post("https://api.openai.com/v1/images/generations", headers=hdr, timeout=240,
                                  json={"model": model, "prompt": prompt, "size": _openai_size(aspect),
                                        "quality": OPENAI_QUALITY, "n": 1})
        except requests.RequestException as e:
            last = f"sin conexión con OpenAI ({type(e).__name__})"
            continue
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 200 and data.get("data"):
            item = data["data"][0]
            if item.get("b64_json"):
                _openai_ok = model
                return base64.b64decode(item["b64_json"]), "", model
            if item.get("url"):
                _openai_ok = model
                return requests.get(item["url"], timeout=60).content, "", model
        err = (data.get("error") or {}) if isinstance(data, dict) else {}
        msg = err.get("message") or f"HTTP {r.status_code}"
        code = (err.get("code") or "") + " " + (err.get("type") or "")
        if r.status_code in (401, 403) and "model" not in msg.lower():
            raise RuntimeError("la clave de OpenAI no es válida o no tiene permiso")
        if "billing" in code or "insufficient_quota" in code or r.status_code == 429 and "quota" in msg.lower():
            raise RuntimeError("la cuenta de OpenAI no tiene saldo (añade crédito en platform.openai.com)")
        if "safety" in code or "moderation" in msg.lower() or "safety" in msg.lower():
            raise RuntimeError("OpenAI ha rechazado esa imagen por sus normas")
        last = f"{model}: {msg[:160]}"
        if r.status_code in (400, 404) and ("model" in msg.lower() or "does not exist" in msg.lower()):
            continue                     # model name not available: try the next one
        if r.status_code >= 500:
            continue
        break
    raise RuntimeError(f"OpenAI no pudo: {last}")


def generate_image(prompt: str, aspect: str | None = "1:1", source: bytes | None = None,
                   source_mime: str = "image/png", client=None) -> tuple[bytes, str, str]:
    """OpenAI (ChatGPT) first if there is a key, then Gemini."""
    if _openai_key():
        try:
            return openai_image(prompt, aspect, source, source_mime)
        except Exception as e:
            print(f"[Lumi] Imagen: OpenAI no pudo ({e}); pruebo Gemini")
    return _gemini_image(prompt, aspect, source, source_mime, client)


def _gemini_image(prompt: str, aspect: str | None = "1:1", source: bytes | None = None,
                  source_mime: str = "image/png", client=None) -> tuple[bytes, str, str]:
    """Devuelve (imagen, comentario del modelo, modelo usado)."""
    from google.genai import types
    client = client or _image_client()
    cfg, has_ar = _config(aspect)
    text = prompt if has_ar or aspect in (None, "1:1") else f"{prompt}\n(Formato {aspect}.)"
    contents = [types.Part.from_bytes(data=source, mime_type=source_mime), text] if source else [text]
    global _no_quota_until
    if not source and time.time() < _no_quota_until:
        raise RuntimeError("Gemini sin cupo de imágenes (recordado).")
    errors, refusal = [], ""
    for model in _models(client):
        try:
            r = client.models.generate_content(model=model, contents=contents, config=cfg)
        except Exception as e:
            errors.append((model, str(e)))
            continue
        img, comment = _extract(r)
        if img:
            return img, comment, model
        refusal = comment or "no devolvió ninguna imagen"
        break                                           # el modelo respondió pero sin imagen: no insistir
    if refusal:
        raise RuntimeError(f"Gemini no ha generado la imagen ({refusal[:200]}).")
    msg = _explain(errors)
    if "cupo" in msg or "permiso" in msg:
        _no_quota_until = time.time() + 3600          # no volver a intentarlo durante una hora
    print(f"[Lumi] Imagen: Gemini falló -> {msg[:300]}")
    raise RuntimeError(msg)


# ═══════════════════════════ PLAN B GRATIS (Pollinations) ═══════════════════════════
FREE_FALLBACK = True      # si Gemini no puede (sin cupo), crear con Pollinations.ai (gratis, sin clave)
_SIZES = {"1:1": (1024, 1024), "16:9": (1344, 768), "9:16": (768, 1344), "4:3": (1152, 864),
          "3:4": (864, 1152), "3:2": (1216, 816), "2:3": (816, 1216), "4:5": (896, 1120),
          "5:4": (1120, 896), "21:9": (1536, 656)}


_NOT_PHOTO = re.compile(r"\b(dibuj|ilustra|cartoon|caricatur|logo|anime|manga|acuarel|pintura|óleo|oleo|3d|render|icono|"
                        r"vector|pixel|c[oó]mic|animad|infantil|boceto|sketch|poster|póster|cartel|flyer|tarjeta|"
                        r"illustration|drawing|painting|watercolor)", re.I)


def wants_photo(prompt: str) -> bool:
    """True unless the person asked for a drawing, logo, poster, cartoon…"""
    return not _NOT_PHOTO.search(prompt or "")


REALISM_ES = ("\n\nEstilo: fotografía REAL, no ilustración. Como una foto hecha con cámara réflex profesional "
              "(objetivo 50-85 mm, f/1.8), luz natural suave, colores naturales, piel con textura real y poros, pelo con "
              "mechones y brillo naturales, proporciones reales, fondo con desenfoque natural. Sin aspecto de IA, sin "
              "piel de plástico, sin texto ni marcas de agua.")


def _photo_prompt_en(prompt: str) -> str:
    """English prompt for the free models; for photos, rewritten as a detailed photorealistic photo description."""
    if not wants_photo(prompt):
        return _english(prompt)
    try:
        out = documents.generate(
            "Rewrite this image request as ONE English prompt for a photorealistic image generator. Keep every detail the "
            "person asked for. Describe it as a real photograph: subject, setting, natural lighting, camera and lens "
            "(e.g. 'shot on Canon EOS R5, 85mm f/1.8'), realistic skin texture with pores, natural hair strands, true-to-life "
            "colors, shallow depth of field. End with: 'photorealistic, ultra detailed, 8k, RAW photo'. No text in the "
            "image. Reply ONLY with the prompt.\nRequest: " + prompt)
        out = out.strip().strip('"')
        if out:
            return out
    except Exception:
        pass
    return _english(prompt) + ", photorealistic RAW photo, shot on DSLR 85mm f/1.8, natural light, realistic skin texture, ultra detailed"


def _english(prompt: str) -> str:
    """Los modelos gratuitos entienden mejor el inglés: se traduce con Gemini (texto, gratis)."""
    try:
        out = documents.generate("Translate this image description to English. Keep every detail. "
                                 "Reply ONLY with the translation:\n" + prompt)
        return out.strip().strip('"') or prompt
    except Exception:
        return prompt


def _hf_token() -> str:
    try:
        cfg = json.loads((documents._base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8"))
        return (cfg.get("huggingface_token") or cfg.get("hf_token") or "").strip()
    except Exception:
        return ""


def _huggingface(prompt: str, w: int, h: int) -> bytes:
    """FLUX.1-schnell on Hugging Face (free account token in config/api_keys.json -> huggingface_token)."""
    import requests
    tok = _hf_token()
    if not tok:
        raise RuntimeError("sin token de Hugging Face")
    last = ""
    for model, extra in (("black-forest-labs/FLUX.1-dev", {"num_inference_steps": 28, "guidance_scale": 3.5}),
                         ("black-forest-labs/FLUX.1-schnell", {})):
        url = f"https://router.huggingface.co/hf-inference/models/{model}"
        try:
            r = requests.post(url, headers={"Authorization": f"Bearer {tok}", "Accept": "image/png"},
                              json={"inputs": prompt, "parameters": {"width": w, "height": h, **extra}}, timeout=180)
        except Exception as e:
            last = str(e)[:120]
            continue
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image"):
            return r.content
        last = f"{model.split('/')[-1]} HTTP {r.status_code}: {r.text[:120]}"
    raise RuntimeError(f"Hugging Face: {last}")


CF_MODELS = [  # (model, kind) - best looking first; any that isn't available is skipped
    ("@cf/black-forest-labs/flux-2-dev", "multipart"),
    ("@cf/leonardo/lucid-origin", "json"),
    ("@cf/black-forest-labs/flux-2-klein-9b", "multipart"),
    ("@cf/black-forest-labs/flux-1-schnell", "json"),
]
_cf_ok: str | None = None


def _cf_creds() -> tuple[str, str]:
    try:
        cfg = json.loads((documents._base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8-sig"))
        return (cfg.get("cloudflare_account_id") or "").strip(), (cfg.get("cloudflare_token") or "").strip()
    except Exception:
        return "", ""


def _cloudflare(prompt: str, w: int, h: int) -> bytes:
    """Cloudflare Workers AI: free daily allowance (no card), FLUX and Lucid Origin models."""
    import base64
    import requests
    global _cf_ok
    acc, tok = _cf_creds()
    if not (acc and tok):
        raise RuntimeError("sin cuenta de Cloudflare")
    sc = min(1.0, 1024 / max(w, h))
    w, h = int(w * sc) // 16 * 16, int(h * sc) // 16 * 16
    hdr = {"Authorization": f"Bearer {tok}"}
    order = sorted(CF_MODELS, key=lambda m: m[0] != _cf_ok)
    last = ""
    for model, kind in order:
        url = f"https://api.cloudflare.com/client/v4/accounts/{acc}/ai/run/{model}"
        try:
            if kind == "multipart":
                r = requests.post(url, headers=hdr, timeout=150, files={
                    "prompt": (None, prompt), "width": (None, str(w)), "height": (None, str(h)),
                    "steps": (None, "28" if "dev" in model else "8")})
            elif "schnell" in model:
                r = requests.post(url, headers=hdr, timeout=150, json={"prompt": prompt[:2000], "steps": 8})
            else:
                r = requests.post(url, headers=hdr, timeout=150, json={"prompt": prompt, "width": w, "height": h,
                                                                        "num_steps": 30, "guidance": 4.5})
        except requests.RequestException as e:
            last = f"sin conexión con Cloudflare ({type(e).__name__})"
            continue
        ct = r.headers.get("content-type", "")
        if r.status_code == 200 and ct.startswith("image"):
            _cf_ok = model
            return r.content
        try:
            data = r.json()
        except ValueError:
            data = {}
        res = data.get("result") if isinstance(data, dict) else None
        img = (res or {}).get("image") if isinstance(res, dict) else None
        if r.status_code == 200 and img:
            _cf_ok = model
            return base64.b64decode(img)
        errs = (data.get("errors") or [{}]) if isinstance(data, dict) else [{}]
        msg = (errs[0] or {}).get("message", "") or f"HTTP {r.status_code}"
        if r.status_code in (401, 403) and "model" not in msg.lower():
            raise RuntimeError("el token de Cloudflare no vale (necesita permiso «Workers AI»)")
        if r.status_code == 429 or "neuron" in msg.lower() or "limit" in msg.lower():
            raise RuntimeError("se ha gastado el cupo gratis de hoy de Cloudflare (se renueva a la 1:00)")
        last = f"{model.split('/')[-1]}: {msg[:140]}"
    raise RuntimeError(f"Cloudflare: {last}")


def _pollinations(prompt: str, w: int, h: int) -> bytes:
    """Pollinations.ai: free, no key. Anonymous limit: one image every ~45 s per connection."""
    import random
    import urllib.parse
    import requests
    url = "https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
    last = ""
    for attempt in range(3):
        params = {"width": w, "height": h, "seed": random.randint(1, 10**9), "nologo": "true",
                  "model": "flux", "referrer": "lumi-salon"}
        try:
            r = requests.get(url, params=params, timeout=150, headers={"User-Agent": "Lumi/1.0"})
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image") and len(r.content) > 5000:
                return r.content
            last = f"HTTP {r.status_code}"
            if r.status_code in (402, 429):                     # free limit: wait and retry
                wait = min(int(r.headers.get("Retry-After", "45") or 45), 60)
                time.sleep(wait)
                continue
        except Exception as e:
            last = str(e)
        time.sleep(3)
    raise RuntimeError(f"Pollinations no respondió ({last})")


def _horde(prompt: str, w: int, h: int) -> bytes:
    """AI Horde (stablehorde.net): free community service, anonymous key. Slower, but a last resort."""
    import requests
    sc = min(1.0, 768 / max(w, h))
    w, h = max(64, int(w * sc) // 64 * 64), max(64, int(h * sc) // 64 * 64)
    base = "https://stablehorde.net/api/v2"
    hdr = {"apikey": "0000000000", "Client-Agent": "Lumi:1.0:salon"}
    r = requests.post(f"{base}/generate/async", headers=hdr, timeout=30, json={
        "prompt": prompt, "nsfw": False, "censor_nsfw": True, "r2": True,
        "params": {"width": w, "height": h, "steps": 25, "n": 1, "sampler_name": "k_euler_a"}})
    if r.status_code not in (200, 202):
        raise RuntimeError(f"AI Horde HTTP {r.status_code}: {r.text[:150]}")
    jid = r.json().get("id")
    t0 = time.time()
    while time.time() - t0 < 240:
        time.sleep(5)
        st = requests.get(f"{base}/generate/check/{jid}", headers=hdr, timeout=20).json()
        if st.get("faulted"):
            raise RuntimeError("AI Horde falló")
        if st.get("done"):
            res = requests.get(f"{base}/generate/status/{jid}", headers=hdr, timeout=30).json()
            gens = res.get("generations") or []
            if gens and gens[0].get("img"):
                img = gens[0]["img"]
                if img.startswith("http"):
                    return requests.get(img, timeout=60).content
                import base64
                return base64.b64decode(img)
            raise RuntimeError("AI Horde no devolvió imagen")
    raise RuntimeError("AI Horde tardó demasiado")


def free_image(prompt: str, aspect: str | None = "1:1") -> bytes:
    w, h = _SIZES.get(aspect or "1:1", (1024, 1024))
    en = _photo_prompt_en(prompt)
    errors = []
    for name, fn in (("Cloudflare", _cloudflare), ("Hugging Face", _huggingface), ("Pollinations", _pollinations), ("AI Horde", _horde)):
        try:
            return fn(en, w, h)
        except Exception as e:
            errors.append(f"{name}: {e}")
            print(f"[Lumi] Imagen: {name} falló -> {e}")
    raise RuntimeError("los servicios gratuitos tampoco respondieron (" + " | ".join(errors) + ")")


def _to_png(data: bytes) -> tuple[bytes, str]:
    """Normaliza a PNG (o JPG si es muy grande) para guardar y reenviar."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue(), ".png"
    except Exception:
        return data, ".png"


def save_image(data: bytes, prompt: str) -> Path:
    global _last
    data, ext = _to_png(data)
    stem = documents.safe_name(" ".join(prompt.split()[:8]), "imagen")
    path = documents.unique_path(pictures_dir(), f"{time.strftime('%Y%m%d')}_{stem}", ext)
    path.write_bytes(data)
    _last = path
    return path


# ═══════════════════════════ ABRIR EN FOTOS ═══════════════════════════
def open_in_photos(path: Path) -> str:
    """Abre la imagen en la app Fotos (Mac: la importa y la muestra; Windows: visor Fotos).
    Si Fotos no puede, la abre en Vista Previa / el visor predeterminado."""
    path = Path(path)
    try:
        if sys.platform == "darwin":
            pth = str(path).replace("\\", "\\\\").replace('"', '\\"')
            script = f'''
tell application "Photos"
    activate
    set imgs to import {{POSIX file "{pth}"}} skip check duplicates true
    if imgs is not missing value and (count of imgs) > 0 then
        spotlight (item 1 of imgs)
    end if
end tell'''
            r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=90)
            if r.returncode == 0:
                return "Fotos"
            print(f"[Lumi] Fotos no pudo abrirla ({(r.stderr or '').strip()[:200]}): uso Vista Previa")
            subprocess.Popen(["open", "-a", "Preview", str(path)])
            return "Vista Previa"
        if os.name == "nt":
            try:
                os.startfile(str(path))           # Windows: Fotos es el visor predeterminado
            except Exception:
                subprocess.Popen(["explorer", str(path)])
            return "Fotos"
        subprocess.Popen(["xdg-open", str(path)])
        return "el visor"
    except Exception as e:
        print(f"[Lumi] No pude abrir la imagen: {e}")
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
                return "Vista Previa"
        except Exception:
            pass
        return ""


# ═══════════════════════════ FUENTES PARA EDITAR ═══════════════════════════
def _source(which: str, current_file: str | None = None) -> tuple[bytes, str, str] | None:
    """(bytes, mime, descripción) de la imagen a editar."""
    w = documents._norm(which or "")
    if w in ("", "ultima", "last", "anterior", "esa", "esta"):
        if _last and _last.exists():
            return _last.read_bytes(), "image/png", _last.name
        if current_file and Path(current_file).suffix.lower() in IMG_EXTS and Path(current_file).exists():
            p = Path(current_file)
            return p.read_bytes(), _mime(p), p.name
        return None
    if w in ("pantalla", "screen", "captura"):
        from actions import security
        shot = security.screenshot_jpeg()
        return (shot, "image/jpeg", "la pantalla") if shot else None
    if w in ("webcam", "camara", "foto mia", "selfie", "yo"):
        from actions import security
        cam = security.Camera()
        try:
            f = cam.frame()
            return (cam.jpeg(f), "image/jpeg", "la webcam") if f is not None else None
        finally:
            cam.close()
    if w in ("documento", "actual", "current") and current_file:
        p = Path(current_file)
        return (p.read_bytes(), _mime(p), p.name) if p.exists() and p.suffix.lower() in IMG_EXTS else None
    p = find_image(which)
    return (p.read_bytes(), _mime(p), p.name) if p else None


def _mime(p: Path) -> str:
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".bmp": "image/bmp"}.get(
        p.suffix.lower(), "image/png")


# ═══════════════════════════ HERRAMIENTA ═══════════════════════════
def image_tool(parameters: dict, player=None, speak=None) -> str:
    p = parameters or {}
    action = (p.get("action") or "create").lower()
    prompt = (p.get("prompt") or "").strip()
    current = getattr(player, "current_file", None) if player is not None else None

    if action == "send":
        if not (_last and _last.exists()):
            return "Todavía no he creado ninguna imagen en esta sesión."
        from actions import telegram_link
        return ("Enviada a tu Telegram." if telegram_link.send(f"🖼 {_last.name}", photo=_last.read_bytes())
                else "No pude enviarla: Telegram no está configurado.")

    if action == "open":
        img = _last if (_last and _last.exists()) else find_image("")
        if img:
            app = open_in_photos(img)
            return f"Abierta en {app or 'el visor'}: {img.name}."
        return "No hay ninguna imagen reciente."

    if not prompt:
        return "Dime qué imagen quieres." if action == "create" else "Dime qué cambio quieres hacerle."

    src = None
    if action == "edit":
        src = _source(p.get("source", ""), current)
        if src is None:
            return ("No encuentro la imagen que quieres editar. Dime su nombre, pásamela con «Enviar a → Lumi», "
                    "o di «la pantalla» o «la webcam».")

    aspect = _aspect(p.get("aspect_ratio", ""), prompt) if action == "create" else (p.get("aspect_ratio") if p.get("aspect_ratio") in ASPECTS else None)
    free_note = ""
    try:
        gprompt = prompt + (REALISM_ES if (wants_photo(prompt) and src is None) else "")
        img, comment, model = generate_image(gprompt, aspect, src[0] if src else None, src[1] if src else "image/png")
    except Exception as e:
        print(f"[Lumi] Imagen: Gemini no pudo ({e}); pruebo los servicios gratuitos")
        if src is not None or not FREE_FALLBACK:
            extra = (" (Editar fotos necesita la clave de OpenAI o la de Gemini; crear imágenes nuevas sí funciona gratis.)"
                     if src is not None else "")
            return f"No pude crear la imagen: {e}{extra}"
        try:
            img, comment, model = free_image(prompt, aspect), "", "pollinations"
            free_note = " (Hecha con el servicio gratuito porque Gemini no tiene cupo de imágenes.)"
        except Exception as e2:
            return f"No pude crear la imagen: {e} Y {e2}."
    path = save_image(img, prompt)
    opened = ""
    if p.get("open", True):
        app = open_in_photos(path)
        opened = f" La he abierto en {app}." if app else " No pude abrirla automáticamente."
    sent = ""
    if p.get("telegram"):
        from actions import telegram_link
        sent = " Y te la he mandado a Telegram." if telegram_link.send(f"🖼 {prompt[:200]}", photo=path.read_bytes()) else ""
    what = f"Editada «{src[2]}»" if src else "Imagen creada"
    return f"{what} y guardada en Imágenes/Lumi como {path.name}.{opened}{sent}{free_note}" + (f" Nota del modelo: {comment[:200]}" if comment else "")


# Para Telegram: crear/editar y devolver los bytes
def make_for_telegram(prompt: str, source: bytes | None = None) -> tuple[bytes, Path]:
    aspect = None if source else _aspect("", prompt)
    try:
        img, _, _ = generate_image(prompt + (REALISM_ES if (wants_photo(prompt) and source is None) else ""), aspect, source, "image/jpeg")
    except Exception:
        if source is not None or not FREE_FALLBACK:
            raise
        img = free_image(prompt, aspect)
    path = save_image(img, prompt)
    return path.read_bytes(), path
