"""
Reservas online: una página pública (Cloudflare Workers, plan gratis) donde las clientas ven los huecos libres
reales del salón y reservan solas. Lumi publica los huecos y recoge las reservas cada minuto.

Funciona aunque el Mac esté apagado: la página sigue aceptando reservas y Lumi las mete en la agenda
en cuanto vuelve a estar encendida.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WORKER_FILE = BASE_DIR / "web" / "booking_worker.js"
API = "https://api.cloudflare.com/client/v4"
DAYS_AHEAD = 30
_started = False
_last = {"hash": "", "pushed": 0.0, "error": "", "checked": 0.0}


# ───────────────────────── config ─────────────────────────
def _keys_path() -> Path:
    return BASE_DIR / "config" / "api_keys.json"


def _keys() -> dict:
    try:
        return json.loads(_keys_path().read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _save_keys(upd: dict):
    k = _keys()
    k.update(upd)
    _keys_path().parent.mkdir(parents=True, exist_ok=True)
    _keys_path().write_text(json.dumps(k, indent=2, ensure_ascii=False), encoding="utf-8")


def cfg() -> dict:
    from actions import salon
    return {"on": False, "url": "", "script": "", "name": "", "address": "", "phone": "", "notice_h": 2, "step": 30,
            **(salon.get_setting("web_booking", {}) or {})}


def _set_cfg(**kw):
    from actions import salon
    c = cfg()
    c.update(kw)
    salon.set_setting("web_booking", c)


def _cloud_secrets() -> dict:
    """Telegram + Gemini keys the cloud copy of Lumi needs (they live as Cloudflare secrets, never in the page)."""
    out = {}
    try:
        from actions import telegram_link
        t = telegram_link._cfg()
        if t.get("token") and t.get("chat_id"):
            out.update(TG_TOKEN=str(t["token"]), TG_CHAT=str(t["chat_id"]))
    except Exception:
        pass
    if out and _keys().get("gemini_api_key"):
        out["GEMINI_KEY"] = str(_keys()["gemini_api_key"])
    return out


def _worker_hash() -> str:
    """Changes when the page's code OR the Telegram/Gemini keys change → Lumi re-publishes it by itself."""
    h = hashlib.sha1(WORKER_FILE.read_bytes())
    h.update(json.dumps(_cloud_secrets(), sort_keys=True).encode())
    return h.hexdigest()


def status() -> dict:
    c = cfg()
    k = _keys()
    return {"on": bool(c.get("on")), "url": c.get("url", ""), "name": c.get("name", ""), "address": c.get("address", ""),
            "phone": c.get("phone", ""), "notice_h": c.get("notice_h", 2),
            "has_token": bool(k.get("cloudflare_workers_token")), "account": bool(k.get("cloudflare_account_id")),
            "error": _last.get("error", ""), "last_sync": _last.get("pushed", 0),
            "tg_cloud": bool(c.get("url") and _cloud_secrets())}


# ───────────────────────── Cloudflare API ─────────────────────────
def _cf(method: str, path: str, token: str, **kw):
    import requests
    try:
        r = requests.request(method, API + path, headers={"Authorization": f"Bearer {token}", **kw.pop("headers", {})},
                             timeout=60, **kw)
        data = r.json()
    except Exception as e:
        raise RuntimeError(f"sin conexión con Cloudflare ({type(e).__name__})") from None
    if not data.get("success"):
        errs = data.get("errors") or [{}]
        msg = "; ".join(str(x.get("message", "")) for x in errs) or f"HTTP {r.status_code}"
        raise RuntimeError(msg)
    return data.get("result")


def deploy(account: str = "", token: str = "", name: str = "", address: str = "", phone: str = "") -> dict:
    """Creates (or updates) the booking page on the user's free Cloudflare account."""
    k = _keys()
    account = (account or k.get("cloudflare_account_id") or "").strip()
    token = (token or k.get("cloudflare_workers_token") or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", account):
        return {"ok": False, "msg": "Falta el Account ID de Cloudflare (32 letras y números)."}
    if len(token) < 20:
        return {"ok": False, "msg": "Falta el token de Cloudflare con la plantilla «Edit Cloudflare Workers»."}
    c = cfg()
    script = c.get("script") or ("reservas-" + secrets.token_hex(3))
    admin = k.get("web_booking_admin") or secrets.token_urlsafe(24)
    try:
        # 1. subdomain *.workers.dev of the account (created if it doesn't exist yet)
        try:
            sub = (_cf("GET", f"/accounts/{account}/workers/subdomain", token) or {}).get("subdomain")
        except RuntimeError:
            sub = None
        if not sub:
            base = re.sub(r"[^a-z0-9]+", "-", (name or "salon").lower()).strip("-")[:20] or "salon"
            for attempt in range(4):
                cand = base if attempt == 0 else f"{base}-{secrets.token_hex(2)}"
                try:
                    sub = _cf("PUT", f"/accounts/{account}/workers/subdomain", token, json={"subdomain": cand})["subdomain"]
                    break
                except RuntimeError as e:
                    if attempt == 3:
                        raise RuntimeError(f"no pude crear la dirección workers.dev ({e})")
        # 2. storage (KV) for the agenda and the requests
        kv = k.get("web_booking_kv") or ""
        if kv:
            try:
                _cf("GET", f"/accounts/{account}/storage/kv/namespaces/{kv}", token)
            except RuntimeError:
                kv = ""
        if not kv:
            existing = _cf("GET", f"/accounts/{account}/storage/kv/namespaces?per_page=100", token) or []
            kv = next((n["id"] for n in existing if n.get("title") == "lumi-reservas"), "")
            if not kv:
                kv = _cf("POST", f"/accounts/{account}/storage/kv/namespaces", token, json={"title": "lumi-reservas"})["id"]
        # 3. the page itself
        bindings = [{"type": "kv_namespace", "name": "BOOK", "namespace_id": kv},
                    {"type": "secret_text", "name": "ADMIN_KEY", "text": admin}]
        for name_, val in _cloud_secrets().items():          # Lumi en la nube: Telegram with the Mac off
            bindings.append({"type": "secret_text", "name": name_, "text": val})
        meta = {"main_module": "worker.js", "compatibility_date": "2025-01-01", "bindings": bindings}
        files = {"metadata": (None, json.dumps(meta), "application/json"),
                 "worker.js": ("worker.js", WORKER_FILE.read_bytes(), "application/javascript+module")}
        _cf("PUT", f"/accounts/{account}/workers/scripts/{script}", token, files=files)
        # 4. every minute the page checks whether the Mac is off, and then answers Telegram itself
        try:
            _cf("PUT", f"/accounts/{account}/workers/scripts/{script}/schedules", token,
                json=[{"cron": "* * * * *"}] if _cloud_secrets() else [])
        except RuntimeError as e:
            print(f"[Lumi] Telegram en la nube: no pude programar la comprobación ({e})")
        # 5. publish it on workers.dev
        _cf("POST", f"/accounts/{account}/workers/scripts/{script}/subdomain", token,
            json={"enabled": True, "previews_enabled": False})
    except Exception as e:
        _last["error"] = str(e)
        return {"ok": False, "msg": f"Cloudflare no me deja crear la página: {e}"}
    url = f"https://{script}.{sub}.workers.dev"
    _save_keys({"cloudflare_account_id": account, "cloudflare_workers_token": token, "web_booking_admin": admin,
                "web_booking_kv": kv})
    _set_cfg(worker_hash=_worker_hash())
    _set_cfg(on=True, url=url, script=script, name=name or c.get("name") or "", address=address or c.get("address", ""),
             phone=phone or c.get("phone", ""))
    _last.update(hash="", error="")
    threading.Thread(target=lambda: (time.sleep(3), sync_once(force=True)), daemon=True).start()
    start()
    return {"ok": True, "msg": "Página de reservas creada. Puede tardar un minuto en funcionar la primera vez.", "url": url}


# ───────────────────────── sync ─────────────────────────
def availability() -> dict:
    """Free start times for the next DAYS_AHEAD days, per service duration (any professional)."""
    from actions import salon
    c = cfg()
    step = max(10, int(c.get("step") or 30))
    notice = datetime.now() + timedelta(hours=float(c.get("notice_h") or 2))
    services = salon.q("SELECT id, name, category, duration_min, price FROM services WHERE active=1 ORDER BY category, name")
    durations = sorted({int(s["duration_min"]) for s in services})
    staff = salon.q("SELECT id FROM staff WHERE active=1") or [{"id": None}]
    start_d = date.today()
    end_d = start_d + timedelta(days=DAYS_AHEAD)
    busy: dict[tuple, list] = {}
    for r in salon.q("""SELECT staff_id, start, "end" FROM appointments WHERE status IN ('booked','confirmed','done')
                        AND start>=? AND start<?""", (start_d.isoformat(), end_d.isoformat())):
        s, e = datetime.fromisoformat(r["start"]), datetime.fromisoformat(r["end"])
        busy.setdefault((r["staff_id"], s.date()), []).append((s, e))
    slots = {}
    for i in range(DAYS_AHEAD):
        d = start_d + timedelta(days=i)
        hours = salon._hours_for(d)
        if not hours:
            continue
        day = {}
        for dur in durations:
            times, t = [], hours[0]
            while t + timedelta(minutes=dur) <= hours[1]:
                if t >= notice:
                    e = t + timedelta(minutes=dur)
                    for s in staff:
                        if not any(a < e and b > t for a, b in busy.get((s["id"], d), [])):
                            times.append(t.strftime("%H:%M"))
                            break
                t += timedelta(minutes=step)
            day[str(dur)] = times
        slots[d.isoformat()] = day
    return {"salon": {"name": c.get("name") or "Reservas", "address": c.get("address", ""), "phone": c.get("phone", "")},
            "staff_count": len(staff),
            "services": [{"id": s["id"], "name": s["name"], "cat": s["category"] or "", "min": int(s["duration_min"])}
                         for s in services],          # no prices on the public page: it's only for booking
            "slots": slots}


def _kv(method: str, key: str, value: str | None = None, ttl: int | None = None):
    """Reads/writes the page's storage through api.cloudflare.com (not through the *.workers.dev address:
    some Macs can't open a TLS connection to new workers.dev names from Python)."""
    import requests
    k = _keys()
    acc, tok, kv = k.get("cloudflare_account_id"), k.get("cloudflare_workers_token"), k.get("web_booking_kv")
    if not (acc and tok and kv):
        raise RuntimeError("la página no está creada")
    url = f"{API}/accounts/{acc}/storage/kv/namespaces/{kv}/values/{requests.utils.quote(key, safe='')}"
    try:
        if method == "GET":
            r = requests.get(url, headers={"Authorization": f"Bearer {tok}"}, timeout=30)
            if r.status_code == 404:
                return None
        else:
            r = requests.put(url, headers={"Authorization": f"Bearer {tok}", "Content-Type": "text/plain"},
                             params={"expiration_ttl": ttl} if ttl else None, data=(value or "").encode("utf-8"), timeout=30)
    except Exception as e:
        raise RuntimeError(f"sin conexión con Cloudflare ({type(e).__name__})") from None
    if r.status_code in (401, 403):
        raise RuntimeError("el token de Cloudflare no tiene permiso (vuelva a crear el token con la plantilla «Edit Cloudflare Workers»)")
    if r.status_code >= 400:
        raise RuntimeError(f"Cloudflare respondió {r.status_code}: {r.text[:120]}")
    return r.text if method == "GET" else True


def _admin(method: str, path: str, body=None):
    """Same operations the page offers to Lumi, done directly on its storage."""
    if path == "/api/admin/sync":
        _kv("PUT", "data", json.dumps({**(body or {}), "synced": int(time.time() * 1000)}, ensure_ascii=False))
        return {"ok": True}
    if path == "/api/admin/pending":
        raw = _kv("GET", "queue")
        return {"ok": True, "items": json.loads(raw) if raw else []}
    if path == "/api/admin/ack":
        results = (body or {}).get("results") or []
        for r in results:
            _kv("PUT", "res:" + r["id"], json.dumps(r, ensure_ascii=False), ttl=7 * 86400)
        done = {r["id"] for r in results}
        raw = _kv("GET", "queue")                      # read again just before writing: keep anything new
        q = [x for x in (json.loads(raw) if raw else []) if x.get("id") not in done]
        _kv("PUT", "queue", json.dumps(q, ensure_ascii=False))
        return {"ok": True, "left": len(q)}
    raise RuntimeError("operación desconocida")


def _process(items: list[dict]) -> list[dict]:
    from actions import salon
    results = []
    for it in items:
        svc = salon.q1("SELECT * FROM services WHERE id=?", (int(it.get("service") or 0),))
        notes = "🌐 Reserva online" + (f". {it['notes']}" if it.get("notes") else "") + (f" · {it['email']}" if it.get("email") else "")
        if not svc:
            msg = "Ese servicio ya no existe."
        else:
            msg = salon.book(it.get("name", ""), svc["name"], f"{it.get('date')} {it.get('time')}", "", it.get("phone", ""), notes)
        ok = msg.startswith("Cita #")
        if ok and it.get("email"):
            c = salon.find_client(it.get("phone") or it.get("name"))
            if c and not c.get("email"):
                salon.run("UPDATE clients SET email=? WHERE id=?", (it["email"], c["id"]))
        results.append({"id": it["id"], "status": "ok" if ok else "error",
                        "msg": "" if ok else "Esa hora ya no está libre. Elija otra, por favor."})
        _notify(it, ok, msg)
    return results


def _notify(it: dict, ok: bool, msg: str):
    try:
        d = datetime.fromisoformat(f"{it['date']}T{it['time']}")
        from actions import salon
        when = f"{salon.fday(d.date())} a las {it['time']}"
    except Exception:
        when = f"{it.get('date')} {it.get('time')}"
    if it.get("source") == "telegram":
        txt = (f"📅 Cita apuntada desde Telegram (Lumi en la nube) ya en la agenda: {it.get('name')} — {it.get('service_name')}, {when}."
               if ok else f"⚠️ La cita que apuntó por Telegram no cabe en la agenda: {it.get('name')}, {it.get('service_name')}, "
                          f"{when}. Motivo: {msg[:160]}")
        try:
            from actions import telegram_link
            telegram_link.send(txt)
        except Exception:
            pass
        print(f"[Lumi] {txt}")
        return
    txt = (f"🌐 Nueva reserva online: {it.get('name')} ({it.get('phone')}) — {it.get('service_name')}, {when}."
           if ok else f"🌐 Reserva online que no pude meter en la agenda: {it.get('name')} ({it.get('phone')}), "
                      f"{it.get('service_name')}, {when}. Motivo: {msg[:160]}")
    try:
        from actions import telegram_link
        if telegram_link.configured():
            telegram_link.send(txt)
    except Exception:
        pass
    try:
        from actions import notify
        notify._log("AVISO: " + txt)
        notify.say(f"Nueva reserva online de {it.get('name')} para {it.get('service_name')}." if ok else
                   f"Ha llegado una reserva online de {it.get('name')} que no cabe en la agenda. Te lo he mandado por Telegram.")
    except Exception:
        pass
    print(f"[Lumi] {txt}")


def sync_once(force: bool = False) -> dict:
    """Collect new bookings, then publish the free slots if they changed."""
    tg_cloud = bool(cfg().get("url") and _cloud_secrets())
    if not cfg().get("on") and not tg_cloud:
        return {"ok": False, "msg": "Las reservas online están apagadas."}
    got = 0
    if tg_cloud:
        heartbeat()
    try:                                   # Lumi updated the page's code (or the keys): publish the new version
        wh = _worker_hash()
        if cfg().get("worker_hash") and cfg().get("worker_hash") != wh and _keys().get("cloudflare_workers_token"):
            r = deploy(name=cfg().get("name", ""), address=cfg().get("address", ""), phone=cfg().get("phone", ""))
            print(f"[Lumi] Reservas online: página actualizada ({r.get('msg')})")
    except Exception:
        pass
    try:
        from actions import salon
        pend = _admin("GET", "/api/admin/pending").get("items") or []
        done_ids = salon.get_setting("web_done_ids", []) or []
        new = [x for x in pend if x.get("id") not in done_ids]       # storage can be a few seconds behind
        stale = [x for x in pend if x.get("id") in done_ids]
        if new or stale:
            res = _process(new) if new else []
            salon.set_setting("web_done_ids", (done_ids + [r["id"] for r in res])[-500:])
            if res:
                _admin("POST", "/api/admin/ack", {"results": res})
            elif stale:                                              # only old ones left: just clean the queue
                raw = _kv("GET", "queue")
                q = [x for x in (json.loads(raw) if raw else []) if x.get("id") not in set(done_ids)]
                _kv("PUT", "queue", json.dumps(q, ensure_ascii=False))
            got = len(res)
            force = True
        data = availability()
        if cfg().get("on"):
            h = hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()
            if force or h != _last["hash"] or time.time() - _last["pushed"] > 6 * 3600:
                _admin("POST", "/api/admin/sync", data)
                _last.update(hash=h, pushed=time.time())
        if tg_cloud:
            _cloud_sync(data, force)
        _last["error"] = ""
        return {"ok": True, "msg": f"Sincronizado. Reservas nuevas: {got}."}
    except Exception as e:
        _last["error"] = str(e)
        print(f"[Lumi] Reservas online: {e}")
        return {"ok": False, "msg": f"No pude sincronizar: {e}"}


def heartbeat(force: bool = False):
    """«The Mac is on»: written before anything else, so the cloud never answers Telegram while Lumi is here."""
    if time.time() - _last.get("snap_t", 0) < 240 and not force:
        return
    try:
        data = availability()
    except Exception:
        data = {}
    try:
        _cloud_sync(data, force=True, state=False)
    except Exception as e:
        print(f"[Lumi] Telegram en la nube: no pude avisar de que estoy encendida ({e})")


def _snapshot(data: dict) -> dict:
    """What the cloud Lumi may know while the Mac is off. No phones, allergies or client files: only the agenda."""
    from actions import salon
    start_d = date.today() - timedelta(days=1)
    rows = salon.q("""SELECT a.start, a.status, c.name client, s.name service, st.name staff FROM appointments a
                      LEFT JOIN clients c ON c.id=a.client_id LEFT JOIN services s ON s.id=a.service_id
                      LEFT JOIN staff st ON st.id=a.staff_id
                      WHERE a.status IN ('booked','confirmed','done') AND a.start>=? AND a.start<? ORDER BY a.start""",
                   (start_d.isoformat(), (start_d + timedelta(days=DAYS_AHEAD + 1)).isoformat()))
    texts = {}
    for key, fn in (("caja", lambda: salon.report("today")), ("cierre", salon.closing_summary),
                    ("resumen", salon.week_report), ("informe", lambda: salon.report_text("month")),
                    ("stock", lambda: salon.stock_text("all")), ("falta", lambda: salon.stock_text("missing"))):
        try:
            texts[key] = str(fn())[:3500]
        except Exception:
            pass
    return {"appts": [{"d": r["start"][:10], "t": r["start"][11:16], "client": r["client"] or "", "service": r["service"] or "",
                       "staff": r["staff"] or ""} for r in rows],
            "services": data.get("services", []), "slots": data.get("slots", {}), "texts": texts}


def _cloud_sync(data: dict, force: bool = False, state: bool = True):
    """Every 5 min (or when something changes) Lumi tells the cloud copy «I'm on» and what the agenda looks like.
    When the Mac comes back after the cloud has been answering, Lumi says so and reads the notes left for it."""
    try:
        snap = _snapshot(data)
    except Exception as e:                       # even if something fails, the cloud must know the Mac is on
        print(f"[Lumi] Telegram en la nube: resumen incompleto ({e})")
        snap = {"appts": [], "services": data.get("services", []), "slots": data.get("slots", {}), "texts": {}}
    h = hashlib.sha1(json.dumps(snap, sort_keys=True, default=str).encode()).hexdigest()
    dt = time.time() - _last.get("snap_t", 0)
    # every 5 min (sooner if the agenda changed, but never more than every 2 min: Cloudflare's free plan allows 1000 writes/day)
    if force or dt > 300 or (h != _last.get("snap_hash") and dt > 120):
        _kv("PUT", "tg_snap", json.dumps({**snap, "ts": int(time.time() * 1000)}, ensure_ascii=False))
        _last.update(snap_hash=h, snap_t=time.time())
    if not state or (time.time() - _last.get("state_t", 0) < 120 and not force):
        return
    _last["state_t"] = time.time()
    raw = _kv("GET", "tg_state")
    st = json.loads(raw) if raw else {}
    if st.get("mode") != "cloud":
        return
    _kv("PUT", "tg_state", json.dumps({**st, "mode": "mac"}))
    notes = json.loads(_kv("GET", "tg_notes") or "[]")
    if notes:
        _kv("PUT", "tg_notes", "[]")
    msg = (f"✅ Lumi vuelve a estar encendida en el salón. Mientras estaba apagada le contesté {st.get('handled', 0)} "
           f"mensaje(s) desde la nube.")
    if notes:
        msg += "\n\n📝 Recados que me dejó:\n" + "\n".join(
            f"• {datetime.fromtimestamp(n['ts'] / 1000).strftime('%d/%m %H:%M')} — {n['text']}" for n in notes)
    try:
        from actions import telegram_link
        telegram_link.send(msg)
    except Exception:
        pass
    try:
        from actions import notify
        notify._log("AVISO: " + msg)
        if notes:
            notify.say(f"Mirta, mientras estaba apagada me dejó {len(notes)} recado{'s' if len(notes) != 1 else ''} "
                       f"por Telegram. Se los he mandado al móvil.")
    except Exception:
        pass


def _loop():
    while True:
        try:
            if cfg().get("on") or (cfg().get("url") and _cloud_secrets()):
                sync_once()
        except Exception as e:
            print(f"[Lumi] Reservas online: {e}")
        time.sleep(60)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="web-booking").start()
