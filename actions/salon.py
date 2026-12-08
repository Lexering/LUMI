"""
Lumi - salon management (hairdresser): one SQLite database for the whole business.

  clients · staff · services · appointments · products / stock · suppliers · sales · photos · settings

Used by the voice tool "salon", the desktop wallpaper (today's summary) and, later, the web panel.
Data: memory/salon.db  (never sent in updates, never uploaded). A daily backup goes to memory/backups/.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "memory" / "salon.db"
BACKUP_DIR = BASE_DIR / "memory" / "backups"
PHOTOS_DIR = BASE_DIR / "memory" / "client_photos"
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS staff (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT DEFAULT 'Peluquero/a', phone TEXT DEFAULT '',
  color TEXT DEFAULT '#d9a6a1', commission_pct REAL DEFAULT 0, active INTEGER DEFAULT 1,
  schedule TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS services (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT DEFAULT '', duration_min INTEGER DEFAULT 30,
  price REAL DEFAULT 0, active INTEGER DEFAULT 1, products TEXT DEFAULT '[]');
CREATE TABLE IF NOT EXISTS clients (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '', email TEXT DEFAULT '', birthday TEXT DEFAULT '',
  allergies TEXT DEFAULT '', color_formula TEXT DEFAULT '', preferences TEXT DEFAULT '', notes TEXT DEFAULT '',
  consent_photos INTEGER DEFAULT 0, consent_marketing INTEGER DEFAULT 0, created TEXT, last_visit TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS appointments (
  id INTEGER PRIMARY KEY, client_id INTEGER, staff_id INTEGER, service_id INTEGER, start TEXT NOT NULL, "end" TEXT NOT NULL,
  status TEXT DEFAULT 'booked', price REAL DEFAULT 0, notes TEXT DEFAULT '', reminded INTEGER DEFAULT 0, created TEXT);
CREATE INDEX IF NOT EXISTS idx_app_start ON appointments(start);
CREATE TABLE IF NOT EXISTS suppliers (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '', email TEXT DEFAULT '', notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, brand TEXT DEFAULT '', category TEXT DEFAULT '', unit TEXT DEFAULT 'ud',
  stock REAL DEFAULT 0, min_stock REAL DEFAULT 0, cost REAL DEFAULT 0, price REAL DEFAULT 0, retail INTEGER DEFAULT 0,
  supplier_id INTEGER, barcode TEXT DEFAULT '', active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS stock_moves (
  id INTEGER PRIMARY KEY, product_id INTEGER, qty REAL, reason TEXT, ref TEXT DEFAULT '', ts TEXT);
CREATE TABLE IF NOT EXISTS sales (
  id INTEGER PRIMARY KEY, ts TEXT, client_id INTEGER, staff_id INTEGER, appointment_id INTEGER,
  total REAL, tip REAL DEFAULT 0, method TEXT DEFAULT 'efectivo', items TEXT DEFAULT '[]', notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS photos (
  id INTEGER PRIMARY KEY, client_id INTEGER, path TEXT, kind TEXT, note TEXT DEFAULT '', ts TEXT);
CREATE TABLE IF NOT EXISTS formulas (
  id INTEGER PRIMARY KEY, client_id INTEGER, ts TEXT, formula TEXT, service TEXT DEFAULT '', staff TEXT DEFAULT '',
  notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS recipes (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT DEFAULT '', ingredients TEXT DEFAULT '',
  steps TEXT DEFAULT '', notes TEXT DEFAULT '', created TEXT, updated TEXT);
"""

DEFAULT_SERVICES = [
    ("Corte mujer", "Corte", 45, 25), ("Corte hombre", "Corte", 30, 15), ("Corte niño/a", "Corte", 25, 12),
    ("Lavado y secado", "Peinado", 30, 15), ("Peinado / recogido", "Peinado", 60, 35), ("Barba", "Barbería", 20, 10),
    ("Tinte raíz", "Color", 75, 35), ("Tinte completo", "Color", 90, 45), ("Mechas", "Color", 120, 70),
    ("Balayage", "Color", 150, 95), ("Matiz / baño de color", "Color", 30, 18),
    ("Tratamiento hidratante", "Tratamiento", 30, 20), ("Keratina / alisado", "Tratamiento", 150, 120),
]
# Women's cuts (added once to existing salons too; prices/durations are a starting point, editable)
WOMEN_CUTS = [
    ("Corte bob", 45, 28), ("Corte long bob (lob)", 45, 28), ("Corte bob francés", 45, 30), ("Corte bob asimétrico", 50, 30),
    ("Corte bob en capas", 50, 30), ("Corte pixie", 40, 25), ("Corte bixie", 45, 28), ("Corte garçon", 40, 25),
    ("Corte melena recta", 40, 25), ("Corte melena en capas", 50, 30), ("Corte en capas largas", 50, 30),
    ("Corte butterfly", 55, 32), ("Corte shag", 55, 32), ("Corte wolf cut", 55, 32), ("Corte mullet", 50, 30),
    ("Corte en V", 45, 28), ("Corte en U", 45, 28), ("Corte recto (blunt)", 40, 25), ("Corte desfilado", 45, 28),
    ("Corte degradado mujer", 45, 28), ("Corte undercut mujer", 45, 28), ("Corte rapado / buzz mujer", 30, 18),
    ("Corte hime", 50, 30), ("Corte jellyfish", 55, 32), ("Corte octopus", 55, 32), ("Corte hush cut", 55, 32),
    ("Corte Rachel", 50, 30), ("Corte rizado (método curly)", 60, 38), ("Corte en seco (rizos)", 60, 38),
    ("Corte flequillo", 15, 8), ("Corte flequillo cortina", 15, 8), ("Saneado de puntas", 25, 15),
    ("Corte + lavado + secado", 60, 35), ("Corte + peinado", 75, 42), ("Corte novia / evento", 60, 40),
]
DEFAULT_HOURS = {  # weekday (0=Monday) -> [open, close]; missing = closed
    "0": ["08:00", "18:00"], "1": ["08:00", "18:00"], "2": ["08:00", "18:00"],
    "3": ["08:00", "18:00"], "4": ["08:00", "18:00"], "5": ["08:00", "18:00"],
}
CURRENCY = "£"
DEFAULT_METHODS = ["efectivo", "tarjeta", "transferencia"]
PAY_METHODS = {"efectivo": "efectivo", "cash": "efectivo", "tarjeta": "tarjeta", "card": "tarjeta",
               "bizum": "bizum", "transferencia": "transferencia", "transfer": "transferencia"}


def pay_methods() -> list[str]:
    return get_setting("pay_methods", DEFAULT_METHODS) or DEFAULT_METHODS


DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def fday(d) -> str:
    """'miércoles 03/12' (Spanish, independent of the PC locale)."""
    return f"{DIAS[d.weekday()]} {d:%d/%m}"


# ───────────────────────── db ─────────────────────────
def db() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA foreign_keys=ON")
            _conn.executescript(SCHEMA)
            if not _conn.execute("SELECT 1 FROM services LIMIT 1").fetchone():
                _conn.executemany("INSERT INTO services(name, category, duration_min, price) VALUES (?,?,?,?)",
                                  DEFAULT_SERVICES)
            if not get_setting("women_cuts_v1", False, _conn):
                have = {r[0].lower() for r in _conn.execute("SELECT name FROM services").fetchall()}
                _conn.executemany("INSERT INTO services(name, category, duration_min, price) VALUES (?,?,?,?)",
                                  [(n, "Corte mujer", m, p) for n, m, p in WOMEN_CUTS if n.lower() not in have])
                set_setting("women_cuts_v1", True, _conn)
            if not get_setting("hours_8_18_gbp", False, _conn):     # salon in the UK: 8:00-18:00
                set_setting("hours", DEFAULT_HOURS, _conn)
                set_setting("hours_8_18_gbp", True, _conn)
            pcols = {r[1] for r in _conn.execute("PRAGMA table_info(products)").fetchall()}
            if "size" not in pcols:          # contents per unit (e.g. a 1000 ml bottle) to count what's left in ml/g
                _conn.execute("ALTER TABLE products ADD COLUMN size REAL DEFAULT 0")
            if "size_unit" not in pcols:
                _conn.execute("ALTER TABLE products ADD COLUMN size_unit TEXT DEFAULT 'ml'")
            if get_setting("hours", None, _conn) is None:
                set_setting("hours", DEFAULT_HOURS, _conn)
                set_setting("slot_min", 15, _conn)
                set_setting("salon_name", "", _conn)
        return _conn


def q(sql: str, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in db().execute(sql, args).fetchall()]


def q1(sql: str, args=()) -> dict | None:
    r = q(sql, args)
    return r[0] if r else None


def run(sql: str, args=()) -> int:
    with _lock:
        cur = db().execute(sql, args)
        return cur.lastrowid


def get_setting(key, default=None, conn=None):
    c = conn or db()
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def set_setting(key, value, conn=None):
    (conn or db()).execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           (key, json.dumps(value, ensure_ascii=False)))


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def backup_dirs() -> list[Path]:
    """Where copies go: inside Lumi, in Documents (outside the app) and in iCloud Drive if the Mac has it."""
    out = [BACKUP_DIR]
    home = Path.home()
    docs = home / "Documents"
    if docs.exists():
        out.append(docs / "Lumi - Copias de seguridad")
    icloud = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    if icloud.exists():
        out.append(icloud / "Lumi - Copias de seguridad")
    od = Path(os.environ.get("OneDrive", "")) if os.environ.get("OneDrive") else None
    if od and od.exists():
        out.append(od / "Lumi - Copias de seguridad")
    return out


def backup(force: bool = False, tag: str = "") -> dict:
    """A zip with the whole salon (agenda, clients, cash, stock, recipes, formulas) + client photos.
    One per day (or on demand), copied to every backup folder; keeps the last 30."""
    import zipfile
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M") if force else date.today().isoformat()
    name = f"lumi_{stamp}{('_' + tag) if tag else ''}.zip"
    made, errors = [], []
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        main = BACKUP_DIR / name
        if force or not main.exists():
            snap = BACKUP_DIR / "_snapshot.db"
            snap.unlink(missing_ok=True)
            with _lock:
                b = sqlite3.connect(str(snap))
                db().backup(b)
                b.close()
            tmp = main.with_suffix(".tmp")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(snap, "salon.db")
                if PHOTOS_DIR.exists():
                    for f in PHOTOS_DIR.rglob("*"):
                        if f.is_file():
                            z.write(f, "client_photos/" + f.relative_to(PHOTOS_DIR).as_posix())
            tmp.replace(main)
            snap.unlink(missing_ok=True)
        made.append(str(main))
        for d in backup_dirs()[1:]:
            try:
                d.mkdir(parents=True, exist_ok=True)
                dst = d / name
                if force or not dst.exists():
                    shutil.copy2(main, dst)
                made.append(str(dst))
            except Exception as e:
                errors.append(f"{d}: {e}")
        for d in backup_dirs():
            try:
                for old in sorted(d.glob("lumi_*.zip"))[:-30]:
                    old.unlink(missing_ok=True)
                for old in sorted(d.glob("salon_*.db"))[:-5]:      # old style copies
                    old.unlink(missing_ok=True)
            except Exception:
                pass
        set_setting("last_backup", now_iso())
    except Exception as e:
        errors.append(str(e))
        print(f"[Lumi] Copia de seguridad fallida: {e}")
    return {"ok": not errors or bool(made), "files": made, "errors": errors, "name": name}


def backups_list() -> list[dict]:
    out = []
    for f in sorted(BACKUP_DIR.glob("lumi_*.zip"), reverse=True)[:15]:
        st = f.stat()
        out.append({"name": f.name, "size_kb": round(st.st_size / 1024), "when": datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M")})
    return out


def restore_backup(name: str) -> dict:
    """Puts a copy back. Saves the current state first, so a restore can always be undone."""
    import zipfile
    global _conn
    src = BACKUP_DIR / Path(name).name
    if not src.exists() or not src.name.startswith("lumi_"):
        return {"ok": False, "msg": "No encuentro esa copia."}
    backup(force=True, tag="antes-de-restaurar")
    with zipfile.ZipFile(src) as z:
        data = z.read("salon.db")
        with _lock:
            try:
                if _conn is not None:
                    _conn.close()
            finally:
                _conn = None
            for ext in ("-wal", "-shm"):
                Path(str(DB_PATH) + ext).unlink(missing_ok=True)
            DB_PATH.write_bytes(data)
        for n in z.namelist():
            if n.startswith("client_photos/") and not n.endswith("/"):
                dst = PHOTOS_DIR / n[len("client_photos/"):]
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(z.read(n))
    db()
    return {"ok": True, "msg": f"Copia restaurada ({src.name}). Lo de antes está guardado como copia «antes de restaurar»."}


# ───────────────────────── fuzzy finding ─────────────────────────
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s@+]", " ", s)).strip()


def _score(query: str, text: str) -> float:
    a, b = norm(query), norm(text)
    if not a or not b:
        return 0
    if a == b:
        return 100
    if a in b:
        return 85 - (len(b) - len(a)) * .2
    aw, bw = set(a.split()), set(b.split())
    common = sum(1 for w in aw if any(x.startswith(w) or w.startswith(x) for x in bw))
    return common * 30 / max(len(aw), 1)


def _best(rows: list[dict], query: str, field="name", minimum=25):
    if not query:
        return None
    digits = re.sub(r"\D", "", query)
    if len(digits) >= 6:
        for r in rows:
            if digits[-9:] and re.sub(r"\D", "", r.get("phone") or "").endswith(digits[-9:]):
                return r
    best = max(rows, key=lambda r: _score(query, r.get(field, "")), default=None)
    return best if best and _score(query, best.get(field, "")) >= minimum else None


def find_client(query: str):
    return _best(q("SELECT * FROM clients"), query)


def find_staff(query: str):
    return _best(q("SELECT * FROM staff WHERE active=1"), query)


def find_service(query: str):
    return _best(q("SELECT * FROM services WHERE active=1"), query, minimum=20)


def find_product(query: str):
    rows = q("SELECT * FROM products WHERE active=1")
    for r in rows:
        if query and r.get("barcode") and r["barcode"] == query.strip():
            return r
    for r in rows:
        r["_full"] = f"{r['brand']} {r['name']}"
    return _best(rows, query, field="_full", minimum=20)


_WD = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3, "viernes": 4, "sabado": 5, "domingo": 6,
       "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
_MES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
        "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12, "january": 1, "february": 2,
        "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8, "september": 9, "october": 10,
        "november": 11, "december": 12, "ene": 1, "feb": 2, "mar": 3, "abr": 4, "jun": 6, "jul": 7, "ago": 8, "sep": 9,
        "oct": 10, "nov": 11, "dic": 12, "jan": 1, "apr": 4, "aug": 8, "sept": 9, "dec": 12}
_NUM = {"una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9,
        "diez": 10, "once": 11, "doce": 12}
_WORDNUM = {
    "un": 1, "una": 1, "uno": 1, "primero": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
    "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
    "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20, "veintiuno": 21, "veintiuna": 21,
    "veintiun": 21, "veintidos": 22, "veintitres": 23, "veinticuatro": 24, "veinticinco": 25, "veintiseis": 26,
    "veintisiete": 27, "veintiocho": 28, "veintinueve": 29, "treinta": 30, "cuarenta": 40, "cincuenta": 50,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
}
_UNITS = r"(un[oa]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|one|two|three|four|five|six|seven|eight|nine)"
_WN = r"(" + "|".join(sorted(_WORDNUM, key=len, reverse=True)) + r")"
_MES_RE = r"(" + "|".join(sorted(_MES, key=len, reverse=True)) + r")"
_WD_RE = r"(" + "|".join(_WD) + r")"
_PM_RE = r"\b(de la tarde|de la noche|por la tarde|por la noche|esta tarde|esta noche|pm|p\.m\.?|p m|this afternoon|this evening|tonight|in the afternoon|in the evening)\b"
_AM_RE = r"\b(de la manana|por la manana|esta manana|de la madrugada|am|a\.m\.?|this morning|in the morning)\b"


def _fix_year(d: date) -> date:
    """«2025-12-13» when we are in 2026: the assistant used the wrong year — take the next date with that day."""
    today = date.today()
    if d < today - timedelta(days=2):
        for y in (today.year, today.year + 1):
            try:
                c = d.replace(year=y)
            except ValueError:
                continue
            if c >= today - timedelta(days=1):
                return c
    return d


def _canon_text(text: str) -> str:
    """Lowercase, accents out, number words → digits where they are a time, a day or an amount of days."""
    import unicodedata
    n = "".join(c for c in unicodedata.normalize("NFD", str(text).replace("T", " ").lower()) if unicodedata.category(c) != "Mn")
    n = re.sub(r"[¿?¡!,;\"«»()]", " ", n).replace("’", "'")
    n = re.sub(r"\b(\d{1,2})\s*(?:º|ª|o|a|st|nd|rd|th|ro|er|do|to)\b", r"\1", n)          # 1º, 1st, 2nd, 3ro
    n = re.sub(r"\b(veinte|treinta|cuarenta|cincuenta|twenty|thirty|forty|fifty)(?:\s+y\s+|[\s-]+)" + _UNITS + r"\b",
               lambda m: str(_WORDNUM[m.group(1)] + _WORDNUM[m.group(2)]), n)
    n = re.sub(r"\bun par de\b", "2", n)
    n = re.sub(r"\b(medio dia|mediodia|noon|midday)\b", " 12:00 ", n)
    n = re.sub(r"\bo\s*'?\s*clock\b", " h", n)
    def wn(m):
        w = m.group(1)
        pre = n[max(0, m.start() - 16):m.start()]
        post = n[m.end():m.end() + 24]
        timey = re.search(r"\b(las|la|at|around|about|y|menos|past|to|half|quarter)\s+$", pre) or \
                re.match(r"\s+(y\s|menos\s|en punto|de la\s|horas?\b|pm\b|am\b|h\b|p\.m|a\.m|thirty\b|fifteen\b|forty\b|o'clock|\d)", post)
        dayish = re.search(r"\b(dia|el)\s+$", pre) or re.match(r"\s+de\s+" + _MES_RE + r"\b", post) or \
                 re.match(r"\s+(dias?|semanas?|days?|weeks?|meses?|months?)\b", post) or re.search(r"\b(en|in|dentro de|de aqui a|de hoy en)\s+$", pre)
        if w in ("un", "una", "uno") and not (timey or dayish):
            return w
        return str(_WORDNUM[w]) if (timey or dayish) else w
    n = re.sub(r"\b" + _WN + r"\b", wn, n)
    return re.sub(r"\s+", " ", n).strip()


def _find_time(n: str):
    """(hour, minute, span) or None. Understands 10:30, 10.30, 10h30, 17 horas, 5pm, 5 y 20, 5 menos 10, las 5 y media,
    las 5 menos cuarto, a eso de las 4, half past 5, quarter to 6, ten past 4, 5 o'clock, mediodía."""
    pats = [
        (r"\b(\d{1,2})\s*[:h]\s*(\d{2})(?!\d)", "hm"),
        (r"\b(\d{1,2})\.(\d{2})(?![\d.])", "hm"),
        (r"\bhalf past (\d{1,2})\b", "half"),
        (r"\bquarter past (\d{1,2})\b", "qpast"),
        (r"\bquarter to (\d{1,2})\b", "qto"),
        (r"\b(\d{1,2}) (?:minutes )?past (\d{1,2})\b", "past"),
        (r"\b(\d{1,2}) (?:minutes )?to (\d{1,2})\b", "to"),
        (r"\b(\d{1,2})\s*y\s*(media|cuarto|\d{1,2})\b(?!\s*(?:de\s+" + _MES_RE + r"|dias?|/))", "y"),
        (r"\b(\d{1,2})\s*menos\s*(cuarto|\d{1,2})\b", "menos"),
        (r"\b(\d{1,2})\s+(\d{2})\s*(?:pm|am|p\.m|a\.m)\b", "hm"),
        (r"\b(\d{1,2})\s*(?:h|hs|hrs|horas?|pm|am|p\.m\.?|a\.m\.?|en punto)(?![a-z])", "h"),
        (r"\b(?:a las|a la|las|la|at|around|about|sobre|hacia|tipo)\s+(\d{1,2})\b(?!\s*(?:de\s+" + _MES_RE + r"|/|dias?))", "h"),
    ]
    for rx, kind in pats:
        m = re.search(rx, n)
        if not m:
            continue
        g = m.groups()
        h = int(g[0]) if g[0].isdigit() else 0
        mi = 0
        if kind == "hm":
            mi = int(g[1])
        elif kind == "half":
            mi = 30
        elif kind == "qpast":
            mi = 15
        elif kind == "qto":
            h, mi = h - 1, 45
        elif kind == "past":
            h, mi = int(g[1]), int(g[0])
        elif kind == "to":
            h, mi = int(g[1]) - 1, 60 - int(g[0])
        elif kind == "y":
            mi = 30 if g[1] == "media" else 15 if g[1] == "cuarto" else int(g[1])
        elif kind == "menos":
            mi = 45 if g[1] == "cuarto" else 60 - int(g[1])
            h -= 1
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return h, mi, m.span()
    return None


def _nth_day(num: int, start: date) -> date | None:
    for k in range(0, 70):
        c = start + timedelta(days=k)
        if c.day == num:
            return c
    return None


def day_part(text: str | None) -> str | None:
    """«por la mañana», «a primera hora», «por la tarde», «a última hora» → morning / first / afternoon / last."""
    n = _canon_text(text or "")
    if re.search(r"\b(primera hora|first thing|lo antes posible|cuanto antes|asap|lo mas pronto|temprano|early)\b", n):
        return "first"
    if re.search(r"\b(ultima hora|last thing|lo mas tarde|late)\b", n):
        return "last"
    if re.search(_PM_RE, n) or re.search(r"\b(tarde|afternoon|evening|noche)\b", re.sub(r"\bmas tarde\b", "", n)):
        return "afternoon"
    if re.search(_AM_RE, n) or re.search(r"\b(morning)\b", n) or re.search(r"(de|por|esta|la) manana\b", n):
        return "morning"
    return None


def parse_when(text: str | None) -> tuple[date | None, "time_cls | None"]:
    """Understands Spanish/English dates and times however people say them, e.g.:
    '2026-12-13 10:00', '13/12 10:30', 'domingo 13 a las 10', 'el jueves a las 5 de la tarde', 'mañana 10 y media',
    'pasado mañana', '13 de diciembre', 'primero de enero de 2027', 'el próximo lunes', 'el lunes que viene',
    'el martes de la semana que viene', 'este viernes', 'el finde', 'dentro de 3 días', 'en una semana', 'de hoy en ocho',
    'el 5 del mes que viene', 'las cinco y veinte', '5 menos 10', '17 horas', 'a eso de las 4', 'a mediodía',
    'tomorrow at 5pm', 'next tuesday', 'in 2 days', 'half past five', 'quarter to six', 'jan 5th'.
    Returns (date or None, time or None)."""
    from datetime import time as time_cls
    if not text:
        return None, None
    n = " " + _canon_text(text) + " "
    today = date.today()
    d = None
    tm = None
    # ── «en una hora», «dentro de 2 horas y media», «en media hora», «in 30 minutes»
    m = re.search(r"\b(?:dentro de|en|in|de aqui a)\s+(\d{1,3}|media|half an?|an?)\s*(horas?|hours?|h|minutos?|minutes?|mins?)\b(\s*y\s*media)?", n)
    if m:
        v = m.group(1)
        k = 0.5 if v.startswith(("media", "half")) else 1 if v in ("a", "an") else int(v)
        mins = k * 60 if m.group(2).startswith(("h", "hour")) else k
        mins += 30 if m.group(3) else 0
        t = datetime.now() + timedelta(minutes=mins)
        t += timedelta(minutes=(5 - t.minute % 5) % 5)
        return t.date(), time_cls(t.hour, t.minute)
    # ── explicit numeric dates
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", n)
    if m:
        try:
            d = _fix_year(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            d = None
        n = n.replace(m.group(0), " ")
    if d is None:
        m = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", n)
        if m:
            y = int(m.group(3)) if m.group(3) else today.year
            y = y + 2000 if y < 100 else y
            try:
                d = date(y, int(m.group(2)), int(m.group(1)))
                if not m.group(3) and d < today - timedelta(days=1):
                    d = d.replace(year=y + 1)
                d = _fix_year(d)
            except ValueError:
                d = None
            n = n.replace(m.group(0), " ")
    # ── time (taken out of the text before reading the day, so «jueves 17:30» isn't «the 17th»)
    pm = bool(re.search(_PM_RE, n))
    am = bool(re.search(_AM_RE, n))
    ft = _find_time(n)
    hh = mm = None
    if ft:
        hh, mm, (s0, s1) = ft
        n = n[:s0] + " " + n[s1:]
    n = re.sub(r"\b(?:a las|a la|sobre las|hacia las|a eso de las|alrededor de las)\b", " ", n)
    # ── day words
    yr = re.search(r"\b(?:de|del|of)?\s*(20\d{2})\b", n)
    year = int(yr.group(1)) if yr else None
    if yr:
        n = n.replace(yr.group(0), " ")
    nm = re.search(r"\b(mes que viene|proximo mes|siguiente mes|next month)\b", n)
    if d is None:
        m = re.search(r"\b(?:dentro de|en|in|de aqui a)\s+(\d{1,3})\s+(dias?|semanas?|meses?|days?|weeks?|months?)\b", n) \
            or re.search(r"\b(\d{1,3})\s+(days?|weeks?)\s+from (?:now|today)\b", n)
        m2 = re.search(r"\bde hoy en (\d{1,2})\b", n)
        if m:
            k, unit = int(m.group(1)), m.group(2)
            d = today + (timedelta(weeks=k) if unit.startswith(("seman", "week")) else
                         timedelta(days=30 * k) if unit.startswith(("mes", "month")) else timedelta(days=k))
        elif m2:
            k = int(m2.group(1))
            d = today + timedelta(days=7 if k == 8 else 14 if k == 15 else k)
        elif re.search(r"\b(pasado manana|day after tomorrow)\b", n):
            d = today + timedelta(days=2)
        elif re.search(r"\bmanana\b", re.sub(r"\b(de|por|esta|la|en la|in the) manana\b", "", n)) or "tomorrow" in n:
            d = today + timedelta(days=1)
        elif re.search(r"\b(hoy|today|esta tarde|esta manana|esta noche|tonight|this (?:afternoon|morning|evening))\b", n):
            d = today
    if d is None:
        mon = None
        mm_ = re.search(r"\b" + _MES_RE + r"\b", n)
        if mm_:
            mon = _MES[mm_.group(1)]
        wd = next((v for k, v in _WD.items() if re.search(rf"\b{k}\b", n)), None)
        nextweek = re.search(r"\b(semana que viene|proxima semana|siguiente semana|next week)\b", n)
        dm = re.search(r"\b(\d{1,2})\s+(?:de\s+|of\s+)?" + _MES_RE + r"\b", n) or \
             re.search(r"\b" + _MES_RE + r"\s+(?:the\s+)?(\d{1,2})\b", n)
        if mon and dm:
            num = int(dm.group(1)) if dm.group(1).isdigit() else int(dm.group(2))
            try:
                d = date(year or today.year, mon, num)
                if not year and d < today - timedelta(days=1):
                    d = d.replace(year=today.year + 1)
            except ValueError:
                d = None
        elif mon:                                            # «en enero» → the 1st of that month
            try:
                d = date(year or today.year, mon, 1)
                if d < today:
                    d = today if (not year and mon == today.month) else d.replace(year=d.year + (0 if year else 1))
            except ValueError:
                d = None
        elif wd is not None and re.search(r"\b" + _WD_RE + r"\s+(?:dia\s+|the\s+)?(\d{1,2})\b", n):
            # «domingo 13»: the next date that is that day number (trust the number; the weekday is checked later)
            d = _nth_day(int(re.search(r"\b" + _WD_RE + r"\s+(?:dia\s+|the\s+)?(\d{1,2})\b", n).group(2)), today)
        elif wd is not None:
            if nextweek:
                monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
                d = monday + timedelta(days=wd)
            else:
                k = (wd - today.weekday()) % 7
                if re.search(r"\b(proximo|que viene|next|siguiente)\b", n) and k == 0:
                    k = 7
                d = today + timedelta(days=k)
        elif re.search(r"\b(fin de semana|finde|weekend)\b", n):
            k = (5 - today.weekday()) % 7 if today.weekday() < 5 else 0
            if nextweek or re.search(r"\b(proximo|que viene|next|siguiente)\b", n):
                k += 7 if today.weekday() < 5 else (12 - today.weekday())
            d = today + timedelta(days=k)
        elif nm:
            first = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            dn = re.search(r"\b(?:el\s+dia|dia|el|the|on the)\s+(\d{1,2})\b", n)
            try:
                d = first.replace(day=int(dn.group(1))) if dn else first
            except ValueError:
                d = first
        elif nextweek:
            d = today - timedelta(days=today.weekday()) + timedelta(days=7)
        elif re.search(r"\b(?:el\s+dia|dia|el|the|on the|on)\s+(\d{1,2})\b", n):
            d = _nth_day(int(re.search(r"\b(?:el\s+dia|dia|el|the|on the|on)\s+(\d{1,2})\b", n).group(1)), today)
    # ── time: morning/afternoon
    if hh is not None:
        if pm and hh < 12:
            hh += 12
        elif am and hh == 12:
            hh = 12
        elif not am and 1 <= hh <= 7:          # the salon opens at 8: «a las 5» means 17:00
            hh += 12
        if 0 <= hh <= 23 and 0 <= (mm or 0) <= 59:
            tm = time_cls(hh, mm or 0)
    return d, tm


def part_near(d: date, part: str | None):
    """A target time for «por la mañana / por la tarde / a primera hora / a última hora» (to sort the free slots)."""
    if not part:
        return None
    oc = _hours_for(d)
    base = datetime.combine(d, datetime.min.time())
    op, cl = oc if oc else (base.replace(hour=9), base.replace(hour=20))
    return {"first": op, "morning": op.replace(hour=max(op.hour, 10)), "afternoon": datetime.combine(d, datetime.min.time()).replace(hour=17),
            "last": cl - timedelta(minutes=60)}.get(part)


def parse_dt(text: str | None) -> datetime | None:
    """Date + time from free text (see parse_when). Without a day, today."""
    d, tm = parse_when(text)
    if tm is None:
        return None
    return datetime.combine(d or date.today(), tm)


def parse_day(text: str | None) -> date:
    if not text:
        return date.today()
    d, _ = parse_when(text)
    return d or date.today()


def calendar_hint(days: int = 14) -> str:
    """The next days with their weekday (and whether the salon opens), so the assistant never mixes up dates."""
    out = []
    for k in range(days):
        d = date.today() + timedelta(days=k)
        out.append(f"{DIAS[d.weekday()][:3]} {d:%d/%m}={d.isoformat()}" + ("" if _hours_for(d) else " (cerrado)"))
    return "; ".join(out)


def next_slots_text(start_day: date, svc: dict, staff_id=None, days: int = 3, near=None) -> str:
    """Free times on the next open days, starting from start_day (the ones closest to the wanted time first)."""
    parts, d = [], start_day
    for _ in range(21):
        if len(parts) >= days:
            break
        if _hours_for(d):
            sl = free_slots(d, int(svc["duration_min"]), staff_id, limit=60)
            if near is not None and sl:
                want = near.hour * 60 + near.minute
                sl = sorted(sorted(sl, key=lambda x: abs(x[0].hour * 60 + x[0].minute - want))[:8], key=lambda x: x[0])
            else:
                sl = sl[:8]
            if sl:
                parts.append(f"{fday(d)}: " + ", ".join(f"{t:%H:%M}" for t, _ in sl))
        d += timedelta(days=1)
    return ("Huecos libres para " + svc["name"] + " → " + " | ".join(parts) + ".") if parts else f"No hay huecos libres en las próximas 3 semanas para {svc['name']}."


# ───────────────────────── clients ─────────────────────────
CLIENT_FIELDS = ("name", "phone", "email", "birthday", "allergies", "color_formula", "preferences", "notes",
                 "consent_photos", "consent_marketing")


def add_client(name: str, **fields) -> dict:
    existing = find_client(fields.get("phone") or "") if fields.get("phone") else None
    if existing:
        update_client(existing["id"], **{"name": name, **fields})
        return q1("SELECT * FROM clients WHERE id=?", (existing["id"],))
    cid = run("INSERT INTO clients(name, created) VALUES(?, ?)", (name.strip(), now_iso()))
    update_client(cid, **fields)
    return q1("SELECT * FROM clients WHERE id=?", (cid,))


def update_client(cid: int, **fields):
    for k, v in fields.items():
        if k in CLIENT_FIELDS and v not in (None, ""):
            if k in ("notes", "preferences", "allergies", "color_formula") and k != "name":
                old = (q1(f"SELECT {k} FROM clients WHERE id=?", (cid,)) or {}).get(k) or ""
                if old and str(v) not in old and k == "notes":
                    v = f"{old}\n{date.today():%d/%m/%Y}: {v}"
            run(f"UPDATE clients SET {k}=? WHERE id=?", (v, cid))


def client_card(c: dict) -> str:
    visits = q("""SELECT a.start, s.name service, st.name staff FROM appointments a
                  LEFT JOIN services s ON s.id=a.service_id LEFT JOIN staff st ON st.id=a.staff_id
                  WHERE a.client_id=? AND a.status='done' ORDER BY a.start DESC LIMIT 5""", (c["id"],))
    spent = q1("SELECT COALESCE(SUM(total),0) t, COUNT(*) n FROM sales WHERE client_id=?", (c["id"],))
    nxt = q1("""SELECT a.start, s.name service FROM appointments a LEFT JOIN services s ON s.id=a.service_id
                WHERE a.client_id=? AND a.status IN ('booked','confirmed') AND a.start>=? ORDER BY a.start LIMIT 1""",
             (c["id"], now_iso()))
    parts = [f"{c['name']}" + (f" · {c['phone']}" if c["phone"] else "")]
    if c["allergies"]:
        parts.append(f"⚠ ALERGIAS: {c['allergies']}")
    if c["color_formula"]:
        parts.append(f"Fórmula de color: {c['color_formula']}")
    if c["preferences"]:
        parts.append(f"Preferencias: {c['preferences']}")
    if visits:
        parts.append("Últimas visitas: " + "; ".join(f"{v['start'][:10]} {v['service'] or ''} ({v['staff'] or '-'})" for v in visits))
    if spent and spent["n"]:
        parts.append(f"Ha gastado £{spent['t']:.2f} en {spent['n']} compra(s).")
    if nxt:
        parts.append(f"Próxima cita: {nxt['start'][:16].replace('T', ' ')} ({nxt['service']}).")
    if c["notes"]:
        parts.append(f"Notas: {c['notes'][-300:]}")
    return "\n".join(parts)


def client_detail(cid: int) -> dict:
    c = q1("SELECT * FROM clients WHERE id=?", (int(cid),))
    if not c:
        return {"ok": False, "msg": "No encuentro esa clienta."}
    visits = q("""SELECT a.id, a.start, a.status, a.price, a.notes, s.name service, st.name staff FROM appointments a
                  LEFT JOIN services s ON s.id=a.service_id LEFT JOIN staff st ON st.id=a.staff_id
                  WHERE a.client_id=? ORDER BY a.start DESC LIMIT 60""", (c["id"],))
    spent = q1("SELECT COALESCE(SUM(total),0) t, COUNT(*) n FROM sales WHERE client_id=?", (c["id"],))
    forms = q("SELECT * FROM formulas WHERE client_id=? ORDER BY ts DESC", (c["id"],))
    photos = q("SELECT id, kind, note, ts FROM photos WHERE client_id=? ORDER BY ts DESC", (c["id"],))
    now = now_iso()
    done = [v for v in visits if v["status"] == "done"]
    nxt = next((v for v in reversed(visits) if v["start"] >= now and v["status"] in ("booked", "confirmed")), None)
    gaps = []
    ds = sorted(datetime.fromisoformat(v["start"]).date() for v in done)
    for a_, b_ in zip(ds, ds[1:]):
        gaps.append((b_ - a_).days)
    return {"ok": True, "client": c, "visits": [{**v, "d": v["start"][:16].replace("T", " ")} for v in visits],
            "formulas": forms, "photos": photos, "spent": round(spent["t"], 2), "tickets": spent["n"],
            "n_done": len(done), "noshows": sum(v["status"] == "noshow" for v in visits),
            "every_days": round(sum(gaps) / len(gaps)) if gaps else None,
            "next": nxt and {"d": nxt["start"][:16].replace("T", " "), "service": nxt["service"]}}


def clients_list() -> list[dict]:
    rows = q("""SELECT c.id, c.name, c.phone, c.birthday, c.allergies, c.last_visit, c.color_formula,
                       (SELECT COUNT(*) FROM appointments a WHERE a.client_id=c.id AND a.status='done') visits,
                       (SELECT COALESCE(SUM(total),0) FROM sales sa WHERE sa.client_id=c.id) spent,
                       (SELECT MIN(start) FROM appointments a WHERE a.client_id=c.id AND a.status IN ('booked','confirmed') AND a.start>=?) nxt
                FROM clients c ORDER BY c.name COLLATE NOCASE""", (now_iso(),))
    m = date.today().strftime("%m")
    return [{**r, "bday_month": (r["birthday"] or "")[5:7] == m, "allergy": bool((r["allergies"] or "").strip()),
             "spent": round(r["spent"] or 0, 2)} for r in rows]


def add_formula(client_q: str, formula: str, service: str = "", staff: str = "", notes: str = "", cid=None) -> str:
    c = q1("SELECT * FROM clients WHERE id=?", (int(cid),)) if cid else find_client(client_q)
    if not c:
        return f"No tengo a «{client_q}» como clienta."
    if not (formula or "").strip():
        return "¿Qué fórmula apunto?"
    run("INSERT INTO formulas(client_id, ts, formula, service, staff, notes) VALUES(?,?,?,?,?,?)",
        (c["id"], now_iso(), formula.strip(), service.strip(), staff.strip(), notes.strip()))
    run("UPDATE clients SET color_formula=? WHERE id=?", (formula.strip(), c["id"]))
    return f"Fórmula guardada en la ficha de {c['name']}."


def save_client_photo(cid: int, data: bytes, kind: str = "antes", note: str = "") -> dict:
    c = q1("SELECT * FROM clients WHERE id=?", (int(cid),))
    if not c:
        return {"ok": False, "msg": "No encuentro esa clienta."}
    if not c["consent_photos"]:
        return {"ok": False, "msg": "Primero marque que la clienta da su permiso para guardar fotos."}
    d = PHOTOS_DIR / str(c["id"])
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^a-z]', '', kind.lower())[:10] or 'foto'}.jpg"
    f.write_bytes(data)
    run("INSERT INTO photos(client_id, path, kind, note, ts) VALUES(?,?,?,?,?)",
        (c["id"], str(f.relative_to(PHOTOS_DIR)), kind, note, now_iso()))
    return {"ok": True, "msg": "Foto guardada en la ficha."}


def photo_bytes(pid: int) -> bytes | None:
    r = q1("SELECT path FROM photos WHERE id=?", (int(pid),))
    if not r:
        return None
    f = (PHOTOS_DIR / r["path"]).resolve()
    if PHOTOS_DIR.resolve() not in f.parents or not f.exists():
        return None
    return f.read_bytes()


# ───────────────────────── staff & services ─────────────────────────
def add_staff(name: str, role: str = "", commission_pct=None, phone: str = "") -> dict:
    ex = find_staff(name)
    if ex and norm(ex["name"]) == norm(name):
        return ex
    colors = ["#d9a6a1", "#9fc9b8", "#c9b3e6", "#f0c987", "#8fb8de", "#e8a0bf", "#b5c99a"]
    n = q1("SELECT COUNT(*) n FROM staff")["n"]
    sid = run("INSERT INTO staff(name, role, phone, color, commission_pct) VALUES(?,?,?,?,?)",
              (name.strip(), role or "Peluquero/a", phone, colors[n % len(colors)], float(commission_pct or 0)))
    return q1("SELECT * FROM staff WHERE id=?", (sid,))


def set_service(name: str, duration_min=None, price=None, category: str = "") -> dict:
    s = find_service(name)
    if s and _score(name, s["name"]) >= 85:
        if duration_min:
            run("UPDATE services SET duration_min=? WHERE id=?", (int(duration_min), s["id"]))
        if price is not None:
            run("UPDATE services SET price=? WHERE id=?", (float(price), s["id"]))
        return q1("SELECT * FROM services WHERE id=?", (s["id"],))
    sid = run("INSERT INTO services(name, category, duration_min, price) VALUES(?,?,?,?)",
              (name.strip(), category, int(duration_min or 30), float(price or 0)))
    return q1("SELECT * FROM services WHERE id=?", (sid,))


def link_product_to_service(service: dict, product: dict, qty: float):
    items = json.loads(service.get("products") or "[]")
    items = [i for i in items if i["product_id"] != product["id"]] + [{"product_id": product["id"], "qty": float(qty)}]
    run("UPDATE services SET products=? WHERE id=?", (json.dumps(items), service["id"]))


# ───────────────────────── agenda ─────────────────────────
def _hours_for(day: date):
    h = get_setting("hours", DEFAULT_HOURS).get(str(day.weekday()))
    if not h:
        return None
    o = datetime.combine(day, datetime.strptime(h[0], "%H:%M").time())
    c = datetime.combine(day, datetime.strptime(h[1], "%H:%M").time())
    return o, c


def appointments_on(day: date, staff_id=None) -> list[dict]:
    a, b = datetime.combine(day, datetime.min.time()).isoformat(), datetime.combine(day + timedelta(days=1), datetime.min.time()).isoformat()
    sql = """SELECT a.*, c.name client, c.phone client_phone, c.allergies, s.name service, st.name staff, st.color staff_color
             FROM appointments a LEFT JOIN clients c ON c.id=a.client_id LEFT JOIN services s ON s.id=a.service_id
             LEFT JOIN staff st ON st.id=a.staff_id
             WHERE a.start>=? AND a.start<? AND a.status!='cancelled'"""
    args = [a, b]
    if staff_id:
        sql += " AND a.staff_id=?"
        args.append(staff_id)
    return q(sql + " ORDER BY a.start", args)


def _busy(staff_id, start: datetime, end: datetime, ignore_id=None) -> bool:
    rows = q("""SELECT id FROM appointments WHERE status IN ('booked','confirmed','done') AND staff_id IS ?
                AND start < ? AND "end" > ?""", (staff_id, end.isoformat(), start.isoformat()))
    return any(r["id"] != ignore_id for r in rows)


def free_slots(day: date, duration_min: int, staff_id=None, limit: int = 12) -> list[tuple[datetime, dict | None]]:
    hours = _hours_for(day)
    if not hours:
        return []
    step = int(get_setting("slot_min", 15))
    staff = [q1("SELECT * FROM staff WHERE id=?", (staff_id,))] if staff_id else (q("SELECT * FROM staff WHERE active=1") or [None])
    out, t = [], hours[0]
    now = datetime.now()
    while t + timedelta(minutes=duration_min) <= hours[1] and len(out) < limit:
        if t > now:
            for s in staff:
                if not _busy(s["id"] if s else None, t, t + timedelta(minutes=duration_min)):
                    out.append((t, s))
                    break
        t += timedelta(minutes=step)
    return out


def book(client_q: str, service_q: str, when: str, staff_q: str = "", phone: str = "", notes: str = "") -> str:
    svc = find_service(service_q)
    if not svc:
        return f"No tengo el servicio «{service_q}». Servicios: " + ", ".join(s["name"] for s in q("SELECT name FROM services WHERE active=1"))
    dd, tm = parse_when(when)
    if tm is None and dd and day_part(when) in ("first", "last"):
        st0 = find_staff(staff_q) if staff_q else None
        sl0 = free_slots(dd, int(svc["duration_min"]), st0["id"] if st0 else None, limit=200) if _hours_for(dd) else []
        if sl0:                                  # «a primera / última hora»: the first / last free slot of that day
            tm = (sl0[0] if day_part(when) == "first" else sl0[-1])[0].time()
    if tm is None:
        base = dd or date.today()
        part = day_part(when)
        near = part_near(base, part)
        what = {"morning": "por la mañana", "afternoon": "por la tarde", "first": "a primera hora", "last": "a última hora"}.get(part or "")
        lead = (f"¿A qué hora exacta {what}? " if what else "Me falta la hora. ") if dd else "Me falta el día y la hora. "
        return lead + next_slots_text(base, svc, near=near)
    start = datetime.combine(dd or date.today(), tm)
    wn = next((v for k, v in _WD.items() if re.search(rf"\b{k}\b", norm(when or ""))), None)
    if dd and wn is not None and wn != dd.weekday() and re.search(r"\d{1,2}", re.sub(r"\d{1,2}\s*[:.h]\s*\d{2}", "", when or "")):
        other = dd + timedelta(days=(wn - dd.weekday()) % 7)
        return (f"Ojo: el {dd:%d/%m} es {DIAS[dd.weekday()]}, no {DIAS[wn]}. ¿Lo quiere el {fday(dd)} o el {fday(other)}"
                + ("" if _hours_for(other) else " (ese día cerramos)") + "? Pregúntalo y vuelve a reservar con la fecha buena.")
    if start < datetime.now() - timedelta(minutes=5):
        return f"El {fday(start.date())} a las {start:%H:%M} ya ha pasado. " + next_slots_text(date.today(), svc)
    end = start + timedelta(minutes=int(svc["duration_min"]))
    hours = _hours_for(start.date())
    if not hours:
        return f"El {fday(start.date())} el salón está cerrado (sí existe ese día, pero no abrimos). " + next_slots_text(start.date() + timedelta(days=1), svc, near=start)
    if start < hours[0] or end > hours[1]:
        return (f"El {fday(start.date())} abrimos de {hours[0]:%H:%M} a {hours[1]:%H:%M} y {svc['name']} dura {svc['duration_min']} min, "
                f"así que a las {start:%H:%M} no cabe. " + next_slots_text(start.date(), svc, near=start))
    client = find_client(phone or client_q) or add_client(client_q, phone=phone)
    staff = find_staff(staff_q) if staff_q else None
    if staff_q and not staff:
        return f"No tengo a «{staff_q}» en el equipo. Equipo: " + ", ".join(s["name"] for s in q("SELECT name FROM staff WHERE active=1"))
    if staff is None:
        for s in q("SELECT * FROM staff WHERE active=1") or [None]:
            if not _busy(s["id"] if s else None, start, end):
                staff = s
                break
        else:
            return "A esa hora ya hay otra cita y no queda nadie libre. " + next_slots_text(start.date(), svc, near=start)
    elif _busy(staff["id"], start, end):
        return f"{staff['name']} está ocupado/a a esa hora. " + next_slots_text(start.date(), svc, staff["id"], near=start)
    aid = run("""INSERT INTO appointments(client_id, staff_id, service_id, start, "end", price, notes, created)
                 VALUES(?,?,?,?,?,?,?,?)""", (client["id"], staff["id"] if staff else None, svc["id"], start.isoformat(),
                                               end.isoformat(), svc["price"], notes, now_iso()))
    warn = f" ⚠ Ojo: alergias de {client['name']}: {client['allergies']}." if client.get("allergies") else ""
    return (f"Cita #{aid} reservada: {client['name']}, {svc['name']}, {fday(start)} a las {start:%H:%M}"
            + (f" con {staff['name']}" if staff else "") + f" ({svc['duration_min']} min, £{svc['price']:.2f}).{warn}")


def _slots_text(day: date, svc: dict, staff_id=None) -> str:
    sl = free_slots(day, int(svc["duration_min"]), staff_id, limit=6)
    if not sl:
        return f"No quedan huecos el {day:%d/%m} para {svc['name']}."
    return f"Huecos libres el {day:%d/%m} para {svc['name']}: " + ", ".join(
        f"{t:%H:%M}" + (f" ({s['name']})" if s else "") for t, s in sl) + "."


def _find_appointment(client_q: str = "", when: str = "", appt_id=None) -> dict | None:
    if appt_id:
        return q1("SELECT * FROM appointments WHERE id=?", (int(appt_id),))
    c = find_client(client_q) if client_q else None
    if not c:
        return None
    rows = q("""SELECT * FROM appointments WHERE client_id=? AND status IN ('booked','confirmed')
                AND start>=? ORDER BY start""", (c["id"], (datetime.now() - timedelta(hours=3)).isoformat()))
    if when and rows:
        d = parse_dt(when)
        if d:
            rows.sort(key=lambda r: abs((datetime.fromisoformat(r["start"]) - d).total_seconds()))
    return rows[0] if rows else None


def cancel(client_q="", when="", appt_id=None, noshow=False) -> str:
    a = _find_appointment(client_q, when, appt_id)
    if not a:
        return "No encuentro esa cita."
    undone = _undo_charge(a)
    run("UPDATE appointments SET status=? WHERE id=?", ("noshow" if noshow else "cancelled", a["id"]))
    return ("Cobro quitado de la caja. " if undone else "") + f"Cita del {a['start'][:16].replace('T', ' ')} {'marcada como no presentada' if noshow else 'cancelada'}."


def _undo_charge(a: dict) -> bool:
    """If the appointment was already charged (e.g. automatically), take the ticket out of the till and put back
    the products the service used."""
    sales = q("SELECT * FROM sales WHERE appointment_id=?", (a["id"],))
    for sa in sales:
        run("DELETE FROM sales WHERE id=?", (sa["id"],))
    for m in q("SELECT * FROM stock_moves WHERE ref=? AND reason='servicio'", (f"cita {a['id']}",)):
        run("UPDATE products SET stock=stock-? WHERE id=?", (m["qty"], m["product_id"]))
        run("DELETE FROM stock_moves WHERE id=?", (m["id"],))
    return bool(sales)


AUTO_CHARGE_DEFAULT = {"on": True, "method": "", "after_min": 15}


def auto_charge_due() -> list[str]:
    """Appointments that ended (and weren't cancelled or marked «no vino») go into the till automatically."""
    cfg = {**AUTO_CHARGE_DEFAULT, **(get_setting("auto_charge", {}) or {})}
    if not cfg.get("on"):
        return []
    limit = (datetime.now() - timedelta(minutes=int(cfg.get("after_min") or 15))).isoformat(timespec="seconds")
    since = (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds")
    method = cfg.get("method") or (pay_methods() or ["efectivo"])[0]
    out = []
    for a in q("""SELECT * FROM appointments WHERE status IN ('booked','confirmed') AND "end"<=? AND "end">=?
                  AND COALESCE(price,0)>0""", (limit, since)):
        try:
            charge(appt_id=a["id"], method=method)
            run("UPDATE sales SET notes='automático', ts=? WHERE id=(SELECT MAX(id) FROM sales WHERE appointment_id=?)",
                (a["end"][:19], a["id"]))
            out.append(a["id"])
        except Exception as e:
            print(f"[Lumi] Cobro automático de la cita {a['id']}: {e}")
    if out:
        print(f"[Lumi] Cobro automático: {len(out)} cita(s) añadidas a la caja")
    return out


def move(client_q="", new_when="", appt_id=None, staff_q="") -> str:
    a = _find_appointment(client_q, "", appt_id)
    if not a:
        return "No encuentro esa cita."
    start = parse_dt(new_when)
    if not start:
        return "Dime la nueva fecha y hora."
    dur = datetime.fromisoformat(a["end"]) - datetime.fromisoformat(a["start"])
    staff = find_staff(staff_q) if staff_q else q1("SELECT * FROM staff WHERE id=?", (a["staff_id"],)) if a["staff_id"] else None
    if _busy(staff["id"] if staff else None, start, start + dur, ignore_id=a["id"]):
        svc = q1("SELECT * FROM services WHERE id=?", (a["service_id"],))
        return "A esa hora no se puede. " + _slots_text(start.date(), svc, staff["id"] if staff else None)
    run('UPDATE appointments SET start=?, "end"=?, staff_id=?, reminded=0 WHERE id=?',
        (start.isoformat(), (start + dur).isoformat(), staff["id"] if staff else None, a["id"]))
    return f"Cita movida al {fday(start)} a las {start:%H:%M}."


def upcoming_appointments(limit: int = 5) -> list[dict]:
    return q("""SELECT a.*, c.name client, s.name service, st.name staff FROM appointments a
                LEFT JOIN clients c ON c.id=a.client_id LEFT JOIN services s ON s.id=a.service_id
                LEFT JOIN staff st ON st.id=a.staff_id
                WHERE a.start>=? AND a.status IN ('booked','confirmed') ORDER BY a.start LIMIT ?""",
             ((datetime.now() - timedelta(minutes=30)).isoformat(timespec="seconds"), limit))


def edit_appointment(appt_id: int, client: str = "", phone: str = "", service: str = "", day_s: str = "", time_s: str = "",
                     staff: str | None = None, notes: str | None = None, price=None) -> tuple[bool, str]:
    """Change any detail of a booked appointment (client, service, day/time, professional, notes, price)."""
    a = q1("SELECT * FROM appointments WHERE id=?", (int(appt_id),))
    if not a:
        return False, "No encuentro esa cita."
    old_start = datetime.fromisoformat(a["start"])
    svc = q1("SELECT * FROM services WHERE id=?", (a["service_id"],)) if a["service_id"] else None
    new_svc = find_service(service) if service else None
    if service and not new_svc:
        return False, f"No tengo el servicio «{service}»."
    if new_svc and (not svc or new_svc["id"] != svc["id"]):
        svc_changed = True
        svc = new_svc
    else:
        svc_changed = False
    dur = timedelta(minutes=int(svc["duration_min"])) if svc_changed else datetime.fromisoformat(a["end"]) - old_start
    start = old_start
    if day_s or time_s:
        try:
            d = date.fromisoformat(day_s) if day_s else old_start.date()
            hh, mm = (time_s or old_start.strftime("%H:%M")).replace(".", ":").split(":")[:2]
            start = datetime.combine(d, datetime.min.time()).replace(hour=int(hh), minute=int(mm))
        except Exception:
            return False, "La fecha u hora no es válida."
    end = start + dur
    st_id = a["staff_id"]
    if staff is not None:
        if staff.strip():
            stf = find_staff(staff)
            if not stf:
                return False, f"No tengo a «{staff}» en el equipo."
            st_id = stf["id"]
        else:
            st_id = None
    if start != old_start or end != datetime.fromisoformat(a["end"]) or st_id != a["staff_id"]:
        hours = _hours_for(start.date())
        if not hours or start < hours[0] or end > hours[1]:
            return False, f"A esa hora el salón está cerrado ({fday(start.date())})."
        if _busy(st_id, start, end, ignore_id=a["id"]):
            return False, "A esa hora ya hay otra cita con esa profesional. " + _slots_text(start.date(), svc or {"name": "la cita", "duration_min": int(dur.total_seconds() // 60)}, st_id)
    cid = a["client_id"]
    if client.strip():
        c = q1("SELECT * FROM clients WHERE lower(name)=lower(?)", (client.strip(),)) or add_client(client.strip(), phone=phone.strip())
        cid = c["id"]
    if phone.strip() and cid:
        update_client(cid, phone=phone.strip())
    new_price = a["price"]
    if price not in (None, ""):
        try:
            new_price = float(str(price).replace(",", "."))
        except ValueError:
            pass
    elif svc_changed:
        new_price = svc["price"]
    run("""UPDATE appointments SET client_id=?, service_id=?, staff_id=?, start=?, "end"=?, price=?, notes=?,
           reminded=CASE WHEN ?<>start THEN 0 ELSE reminded END WHERE id=?""",
        (cid, svc["id"] if svc else a["service_id"], st_id, start.isoformat(), end.isoformat(), new_price,
         a["notes"] if notes is None else notes, start.isoformat(), a["id"]))
    return True, f"Cita guardada: {fday(start.date())} a las {start:%H:%M}."


def month_data(ym: str) -> dict:
    """Calendar month: every day with how many appointments it has (and whether the salon is open)."""
    try:
        y, m = (int(x) for x in (ym or "").split("-")[:2])
        first = date(y, m, 1)
    except Exception:
        first = date.today().replace(day=1)
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    rows = q("""SELECT substr(a.start,1,10) d, substr(a.start,12,5) t, a.status, c.name client, s.name service FROM appointments a
                LEFT JOIN clients c ON c.id=a.client_id LEFT JOIN services s ON s.id=a.service_id
                WHERE a.start>=? AND a.start<? AND a.status NOT IN ('cancelled') ORDER BY a.start""",
             (first.isoformat(), nxt.isoformat()))
    by = {}
    for r in rows:
        by.setdefault(r["d"], []).append(r)
    days, d = [], first
    while d < nxt:
        lst = by.get(d.isoformat(), [])
        days.append({"date": d.isoformat(), "n": len([x for x in lst if x["status"] != "noshow"]),
                     "closed": not _hours_for(d), "first": lst[0]["t"] if lst else "",
                     "names": [f"{x['t']} {x['client'] or ''}".strip() for x in lst[:3]]})
        d += timedelta(days=1)
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    return {"ok": True, "month": first.strftime("%Y-%m"), "label": f"{meses[first.month - 1]} {first.year}",
            "first_weekday": first.weekday(), "today": date.today().isoformat(), "days": days,
            "total": sum(x["n"] for x in days)}


def agenda_text(day: date, staff_q: str = "") -> str:
    staff = find_staff(staff_q) if staff_q else None
    rows = appointments_on(day, staff["id"] if staff else None)
    if not rows:
        nxt = upcoming_appointments(4)
        more = (" Próximas citas: " + "; ".join(f"{fday(datetime.fromisoformat(r['start']).date())} {r['start'][11:16]} "
                                                f"{r['client'] or '¿?'} ({r['service'] or ''})" for r in nxt) + ".") if nxt else " No hay ninguna cita próxima."
        return f"No hay citas el {fday(day)}." + more
    return f"{len(rows)} cita(s) el {fday(day)}:\n" + "\n".join(
        f"- {r['start'][11:16]} {r['client'] or '¿?'} · {r['service'] or ''}" + (f" · {r['staff']}" if r["staff"] else "")
        + (" ✓" if r["status"] == "done" else "") + (f" ⚠ {r['allergies']}" if r["allergies"] else "") for r in rows)


# ───────────────────────── inventory ─────────────────────────
def add_product(name: str, brand="", category="", stock=0, min_stock=0, cost=0, price=0, retail=False,
                unit="ud", supplier="", barcode="") -> dict:
    p = find_product(f"{brand} {name}".strip())
    if p and _score(f"{brand} {name}", p["_full"]) >= 85:
        return p
    sup = None
    if supplier:
        sup = _best(q("SELECT * FROM suppliers"), supplier) or {"id": run("INSERT INTO suppliers(name) VALUES(?)", (supplier,))}
    pid = run("""INSERT INTO products(name, brand, category, unit, stock, min_stock, cost, price, retail, supplier_id, barcode)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (name.strip(), brand, category, unit, float(stock or 0), float(min_stock or 0),
                                                    float(cost or 0), float(price or 0), 1 if retail else 0,
                                                    sup["id"] if sup else None, barcode))
    if stock:
        run("INSERT INTO stock_moves(product_id, qty, reason, ts) VALUES(?,?,?,?)", (pid, float(stock), "alta", now_iso()))
    return q1("SELECT * FROM products WHERE id=?", (pid,))


def move_stock(product: dict, qty: float, reason: str, ref: str = "") -> dict:
    run("UPDATE products SET stock=stock+? WHERE id=?", (float(qty), product["id"]))
    run("INSERT INTO stock_moves(product_id, qty, reason, ref, ts) VALUES(?,?,?,?,?)",
        (product["id"], float(qty), reason, ref, now_iso()))
    return q1("SELECT * FROM products WHERE id=?", (product["id"],))


def low_stock() -> list[dict]:
    return q("""SELECT p.*, s.name supplier FROM products p LEFT JOIN suppliers s ON s.id=p.supplier_id
                WHERE p.active=1 AND p.stock<=p.min_stock ORDER BY s.name, p.name""")


def order_list() -> str:
    rows = low_stock()
    if not rows:
        return "No hace falta pedir nada: todo el stock está por encima del mínimo."
    by = {}
    for r in rows:
        need = max(r["min_stock"] * 2 - r["stock"], 1)
        by.setdefault(r["supplier"] or "Sin proveedor", []).append(f"{r['brand']} {r['name']}".strip() + f": {need:g} {r['unit']} (quedan {r['stock']:g})")
    return "Lista de pedido:\n" + "\n".join(f"{s}:\n  - " + "\n  - ".join(items) for s, items in by.items())


def inventory_text(query: str = "") -> str:
    rows = q("SELECT * FROM products WHERE active=1 ORDER BY category, name")
    if query:
        rows = [r for r in rows if _score(query, f"{r['brand']} {r['name']} {r['category']}") >= 20]
    if not rows:
        return "No hay productos en el inventario todavía." if not query else f"No encuentro productos de «{query}»."
    value = sum(r["stock"] * r["cost"] for r in rows)
    return f"{len(rows)} producto(s), valor a coste £{value:.2f}:\n" + "\n".join(
        f"- {r['brand']} {r['name']}".replace("-  ", "- ") + f": {r['stock']:g} {r['unit']}" + (" ⚠ BAJO" if r["stock"] <= r["min_stock"] else "")
        for r in rows[:40])


USE_REASONS = ("uso", "servicio", "venta")


def qty_text(r: dict, qty: float | None = None) -> str:
    """'2 ud' or, for liquids with a size, '1350 ml (1,35 botes de 1000 ml)'."""
    qv = float(r["stock"] if qty is None else qty)
    size = float(r.get("size") or 0)
    if size > 0:
        tot = qv * size
        return f"{tot:,.0f} {r.get('size_unit') or 'ml'}".replace(",", ".") + f" ({qv:.2f}".rstrip("0").rstrip(".") + f" × {size:g} {r.get('size_unit') or 'ml'})"
    return f"{qv:g} {r.get('unit') or 'ud'}"


def stock_overview() -> list[dict]:
    """Every active product with what's left, how fast it's used (last 30 days) and how long it will last."""
    since = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    used = {r["product_id"]: -r["u"] for r in q(
        "SELECT product_id, SUM(qty) u FROM stock_moves WHERE qty<0 AND ts>=? AND reason IN (%s) GROUP BY product_id"
        % ",".join("?" * len(USE_REASONS)), (since, *USE_REASONS))}
    last_in = {r["product_id"]: r["ts"] for r in q(
        "SELECT product_id, MAX(ts) ts FROM stock_moves WHERE qty>0 AND reason IN ('entrada','pedido','alta') GROUP BY product_id")}
    rows = q("""SELECT p.*, s.name supplier FROM products p LEFT JOIN suppliers s ON s.id=p.supplier_id
                WHERE p.active=1 ORDER BY p.category, p.brand, p.name""")
    out = []
    for r in rows:
        st, mn = float(r["stock"] or 0), float(r["min_stock"] or 0)
        u30 = float(used.get(r["id"], 0) or 0)
        per_day = u30 / 30.0
        days = (st / per_day) if per_day > 0 and st > 0 else None
        status = "out" if st <= 0 else ("low" if st <= mn else "ok")
        full = max(mn * 2, st, 1.0)
        out.append({**r, "status": status, "used30": round(u30, 4), "days_left": round(days) if days is not None else None,
                    "pct": round(min(1.0, st / full), 3), "need": max(mn * 2 - st, 1) if status != "ok" else 0,
                    "last_in": (last_in.get(r["id"]) or "")[:10]})
    return out


def _pname(r) -> str:
    return f"{r.get('brand') or ''} {r['name']}".strip()


def stock_text(view: str = "all", query: str = "") -> str:
    """Spoken/text summary: what we have, what's missing, what's left of a product."""
    rows = stock_overview()
    if query:
        rows = [r for r in rows if _score(query, f"{r['brand']} {r['name']} {r['category']}") >= 20]
        if not rows:
            return f"No encuentro «{query}» en el inventario."
        lines = []
        for r in rows[:6]:
            t = f"{_pname(r)}: quedan {qty_text(r)}"
            if r["status"] == "out":
                t += " (AGOTADO)"
            elif r["status"] == "low":
                t += f" (por debajo del mínimo de {r['min_stock']:g})"
            if r["used30"]:
                t += "; se gastan unos " + (f"{r['used30'] * float(r['size']):.0f} {r.get('size_unit') or 'ml'}" if float(r.get("size") or 0) > 0
                                            else f"{r['used30']:g} {r['unit']}") + " al mes"
                if r["days_left"] is not None:
                    t += f", da para unos {r['days_left']} días"
            lines.append(t + ".")
        return "\n".join(lines)
    if not rows:
        return "El inventario está vacío."
    have = [r for r in rows if r["status"] == "ok"]
    low = [r for r in rows if r["status"] == "low"]
    out = [r for r in rows if r["status"] == "out"]
    if view in ("have", "tenemos"):
        if not have and not low:
            return "Ahora mismo no hay nada en stock."
        return f"Tenemos {len(have) + len(low)} producto(s) en stock:\n" + "\n".join(
            f"- {_pname(r)}: {qty_text(r)}" + (" (bajo)" if r["status"] == "low" else "") for r in (have + low)[:40])
    if view in ("missing", "falta", "low"):
        if not low and not out:
            return "No falta nada: todo está por encima del mínimo."
        txt = []
        if out:
            txt.append(f"Agotados ({len(out)}): " + ", ".join(_pname(r) for r in out[:20]) + ".")
        if low:
            txt.append(f"Bajo mínimo ({len(low)}): " + ", ".join(f"{_pname(r)} (quedan {qty_text(r)})" for r in low[:20]) + ".")
        return "\n".join(txt) + "\n" + order_list()
    if view in ("out", "agotado"):
        return ("Agotados: " + ", ".join(_pname(r) for r in out) + ".") if out else "No hay nada agotado."
    value = sum(float(r["stock"] or 0) * float(r["cost"] or 0) for r in rows)
    return (f"{len(rows)} productos: {len(have)} bien de stock, {len(low)} bajo mínimo y {len(out)} agotados. "
            f"Valor a coste £{value:.2f}.")


def stock_moves_recent(limit: int = 40) -> list[dict]:
    return q("""SELECT m.id, m.qty, m.reason, m.ref, m.ts, p.name, p.brand, p.unit, p.size, p.size_unit FROM stock_moves m
                JOIN products p ON p.id=m.product_id ORDER BY m.ts DESC, m.id DESC LIMIT ?""", (limit,))


# ───────────────────────── sales / cash ─────────────────────────
def finish_appointment(a: dict):
    """Mark as done, use the service's products from stock, update the client's last visit."""
    run("UPDATE appointments SET status='done' WHERE id=?", (a["id"],))
    run("UPDATE clients SET last_visit=? WHERE id=?", (a["start"][:10], a["client_id"]))
    svc = q1("SELECT * FROM services WHERE id=?", (a["service_id"],))
    for it in json.loads((svc or {}).get("products") or "[]"):
        p = q1("SELECT * FROM products WHERE id=?", (it["product_id"],))
        if p:
            move_stock(p, -float(it["qty"]), "servicio", f"cita {a['id']}")


def charge(client_q: str = "", amount=None, method: str = "efectivo", tip=0, products: str = "", staff_q: str = "",
           appt_id=None) -> str:
    method = PAY_METHODS.get(norm(method)) or next((m for m in pay_methods() if norm(m) == norm(method)), "efectivo")
    a = _find_appointment("", "", appt_id) if appt_id else None
    if a is None and client_q:
        c = find_client(client_q)
        if c:      # only today's appointment is charged together with the payment
            a = q1("""SELECT * FROM appointments WHERE client_id=? AND status IN ('booked','confirmed') AND substr(start,1,10)=?
                      ORDER BY start LIMIT 1""", (c["id"], date.today().isoformat()))
    client = q1("SELECT * FROM clients WHERE id=?", (a["client_id"],)) if a else (find_client(client_q) if client_q else None)
    items, total = [], 0.0
    if a:
        svc = q1("SELECT * FROM services WHERE id=?", (a["service_id"],))
        items.append({"type": "service", "name": svc["name"] if svc else "Servicio", "price": a["price"]})
        total += a["price"] or 0
        finish_appointment(a)
    for name in [x.strip() for x in re.split(r"[,;]| y ", products or "") if x.strip()]:
        p = find_product(name)
        if p:
            items.append({"type": "product", "name": f"{p['brand']} {p['name']}".strip(), "price": p["price"], "product_id": p["id"]})
            total += p["price"] or 0
            move_stock(p, -1, "venta", "caja")
    if amount not in (None, ""):
        total = float(amount)
    if total <= 0:
        return "¿Cuánto cobro?"
    staff = find_staff(staff_q) if staff_q else (q1("SELECT * FROM staff WHERE id=?", (a["staff_id"],)) if a and a["staff_id"] else None)
    sid = run("""INSERT INTO sales(ts, client_id, staff_id, appointment_id, total, tip, method, items)
                 VALUES(?,?,?,?,?,?,?,?)""", (now_iso(), client["id"] if client else None, staff["id"] if staff else None,
                                               a["id"] if a else None, total, float(tip or 0), method, json.dumps(items, ensure_ascii=False)))
    return f"Cobrado: £{total:.2f} en {method}" + (f" + £{float(tip):.2f} de propina" if tip else "") + \
        (f" a {client['name']}" if client else "") + f" (ticket #{sid})."


def report(period: str = "today") -> str:
    today = date.today()
    if period in ("week", "semana"):
        a, label = today - timedelta(days=today.weekday()), "esta semana"
    elif period in ("month", "mes"):
        a, label = today.replace(day=1), "este mes"
    elif period in ("yesterday", "ayer"):
        a, label = today - timedelta(days=1), "ayer"
        today = a
    else:
        a, label = today, "hoy"
    s, e = a.isoformat(), (today + timedelta(days=1)).isoformat()
    tot = q1("SELECT COALESCE(SUM(total),0) t, COALESCE(SUM(tip),0) tip, COUNT(*) n FROM sales WHERE ts>=? AND ts<?", (s, e))
    by_m = q("SELECT method, SUM(total) t FROM sales WHERE ts>=? AND ts<? GROUP BY method", (s, e))
    by_s = q("""SELECT st.name, SUM(sa.total) t, st.commission_pct pct FROM sales sa JOIN staff st ON st.id=sa.staff_id
                WHERE sa.ts>=? AND sa.ts<? GROUP BY st.id ORDER BY t DESC""", (s, e))
    top = q("""SELECT s.name, COUNT(*) n FROM appointments ap JOIN services s ON s.id=ap.service_id
               WHERE ap.status='done' AND ap.start>=? AND ap.start<? GROUP BY s.id ORDER BY n DESC LIMIT 3""", (s, e))
    noshow = q1("SELECT COUNT(*) n FROM appointments WHERE status='noshow' AND start>=? AND start<?", (s, e))["n"]
    new = q1("SELECT COUNT(*) n FROM clients WHERE created>=? AND created<?", (s, e))["n"]
    lines = [f"Caja {label}: £{tot['t']:.2f} en {tot['n']} ticket(s)" + (f" + £{tot['tip']:.2f} de propinas" if tot["tip"] else "") + "."]
    if by_m:
        lines.append("Por forma de pago: " + ", ".join(f"{m['method']} £{m['t']:.2f}" for m in by_m) + ".")
    if by_s:
        lines.append("Por persona: " + ", ".join(f"{x['name']} £{x['t']:.2f}" + (f" (comisión £{x['t'] * x['pct'] / 100:.2f})" if x["pct"] else "") for x in by_s) + ".")
    if top:
        lines.append("Servicios más hechos: " + ", ".join(f"{t['name']} ({t['n']})" for t in top) + ".")
    if new or noshow:
        lines.append(f"Clientes nuevos: {new}. No presentados: {noshow}.")
    return "\n".join(lines)


def _period(period: str, ref: date | None = None) -> tuple[date, date, str]:
    t = ref or date.today()
    if period == "last_month":
        e = t.replace(day=1)
        a = (e - timedelta(days=1)).replace(day=1)
        return a, e, "el mes pasado"
    if period == "week":
        a = t - timedelta(days=t.weekday())
        return a, a + timedelta(days=7), "esta semana"
    if period == "3m":
        a = (t.replace(day=1) - timedelta(days=62)).replace(day=1)
        return a, (t.replace(day=28) + timedelta(days=4)).replace(day=1), "los últimos 3 meses"
    if period == "year":
        return t.replace(month=1, day=1), t.replace(year=t.year + 1, month=1, day=1), f"{t.year}"
    a = t.replace(day=1)
    return a, (a.replace(day=28) + timedelta(days=4)).replace(day=1), "este mes"


def report_data(period: str = "month") -> dict:
    """Business report: totals vs the previous period, by day, service, professional, hour and weekday."""
    a, e, label = _period(period)
    span = e - a
    pa, pe = a - span, a
    if period in ("month", "last_month"):
        pe = a
        pa = (a - timedelta(days=1)).replace(day=1)
    elif period == "year":
        pa, pe = a.replace(year=a.year - 1), a
    today_end = min(e, date.today() + timedelta(days=1))

    def totals(x, y):
        s_, e_ = x.isoformat(), y.isoformat()
        t = q1("SELECT COALESCE(SUM(total),0) t, COALESCE(SUM(tip),0) tip, COUNT(*) n FROM sales WHERE ts>=? AND ts<?", (s_, e_))
        ap = q1("""SELECT SUM(status='done') done, SUM(status='noshow') noshow, COUNT(DISTINCT CASE WHEN status='done' THEN client_id END) cl
                   FROM appointments WHERE start>=? AND start<?""", (s_, e_))
        new = q1("SELECT COUNT(*) n FROM clients WHERE created>=? AND created<?", (s_, e_))["n"]
        return {"revenue": round(t["t"], 2), "tips": round(t["tip"], 2), "tickets": t["n"],
                "avg": round(t["t"] / t["n"], 2) if t["n"] else 0, "done": ap["done"] or 0, "noshow": ap["noshow"] or 0,
                "clients": ap["cl"] or 0, "new": new}
    cur, prev = totals(a, e), totals(pa, pe)
    s_, e_ = a.isoformat(), e.isoformat()
    by_day = {r["d"]: round(r["t"], 2) for r in q("SELECT substr(ts,1,10) d, SUM(total) t FROM sales WHERE ts>=? AND ts<? GROUP BY d", (s_, e_))}
    days, d = [], a
    group_month = (e - a).days > 62
    if group_month:
        by_m = {}
        for k, v in by_day.items():
            by_m[k[:7]] = by_m.get(k[:7], 0) + v
        d = a
        while d < e:
            days.append({"label": MESES_CORTOS[d.month - 1], "v": round(by_m.get(d.strftime("%Y-%m"), 0), 2)})
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    else:
        while d < e:
            days.append({"label": f"{d.day}", "v": by_day.get(d.isoformat(), 0), "wd": d.weekday(), "future": d >= today_end})
            d += timedelta(days=1)
    services = q("""SELECT COALESCE(s.name,'Otros') name, COUNT(*) n, COALESCE(SUM(ap.price),0) t FROM appointments ap
                    LEFT JOIN services s ON s.id=ap.service_id WHERE ap.status='done' AND ap.start>=? AND ap.start<?
                    GROUP BY s.id ORDER BY t DESC LIMIT 10""", (s_, e_))
    staff = q("""SELECT COALESCE(st.name,'Sin asignar') name, COALESCE(st.commission_pct,0) pct, COUNT(sa.id) n, COALESCE(SUM(sa.total),0) t,
                        COALESCE(SUM(sa.tip),0) tip FROM sales sa LEFT JOIN staff st ON st.id=sa.staff_id
                 WHERE sa.ts>=? AND sa.ts<? GROUP BY sa.staff_id ORDER BY t DESC""", (s_, e_))
    methods = q("SELECT method, COUNT(*) n, SUM(total) t FROM sales WHERE ts>=? AND ts<? GROUP BY method ORDER BY t DESC", (s_, e_))
    heat = [[0] * 24 for _ in range(7)]
    for r in q("SELECT start FROM appointments WHERE status IN ('done','booked','confirmed') AND start>=? AND start<?", (s_, e_)):
        dt = datetime.fromisoformat(r["start"])
        heat[dt.weekday()][dt.hour] += 1
    hours = get_setting("hours", DEFAULT_HOURS)
    opens = [int(v[0][:2]) for v in hours.values() if v] or [8]
    closes = [int(v[1][:2]) + (1 if v[1][3:5] != "00" else 0) for v in hours.values() if v] or [18]
    products = q("""SELECT p.name, p.brand, p.unit, p.size, p.size_unit, -SUM(m.qty) used, -SUM(m.qty)*p.cost cost FROM stock_moves m
                    JOIN products p ON p.id=m.product_id WHERE m.qty<0 AND m.reason IN ('uso','servicio','venta') AND m.ts>=? AND m.ts<?
                    GROUP BY p.id ORDER BY cost DESC LIMIT 8""", (s_, e_))
    return {"ok": True, "period": period, "label": label, "from": a.isoformat(), "to": (e - timedelta(days=1)).isoformat(),
            "cur": cur, "prev": prev, "days": days, "by_month": group_month, "services": services,
            "staff": [{**x, "commission": round(x["t"] * x["pct"] / 100, 2)} for x in staff], "methods": methods,
            "heat": heat, "h_from": min(opens), "h_to": max(closes),
            "products": [{**x, "name": f"{x['brand'] or ''} {x['name']}".strip()} for x in products]}


MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def report_text(period: str = "month") -> str:
    r = report_data(period)
    c, p = r["cur"], r["prev"]

    def cmp(x, y):
        if not y:
            return ""
        d = (x - y) / y * 100
        return f" ({'+' if d >= 0 else ''}{d:.0f}% que el periodo anterior)"
    lines = [f"Informe de {r['label']}: £{c['revenue']:.2f}{cmp(c['revenue'], p['revenue'])} en {c['tickets']} tickets "
             f"(ticket medio £{c['avg']:.2f}). {c['clients']} clientas atendidas, {c['new']} nuevas, {c['noshow']} no presentadas."]
    if r["services"]:
        lines.append("Lo que más factura: " + ", ".join(f"{x['name']} (£{x['t']:.0f}, {x['n']})" for x in r["services"][:4]) + ".")
    if r["staff"]:
        lines.append("Por profesional: " + ", ".join(f"{x['name']} £{x['t']:.0f}" + (f" (comisión £{x['commission']:.0f})" if x["commission"] else "") for x in r["staff"]) + ".")
    best = max(((d, h, r["heat"][d][h]) for d in range(7) for h in range(24)), key=lambda x: x[2])
    if best[2]:
        lines.append(f"La franja con más citas: {DIAS[best[0]]} a las {best[1]}:00.")
    return "\n".join(lines)


# ───────────────────────── closing summary (8) ─────────────────────────
def closing_summary(day: date | None = None) -> str:
    d = day or date.today()
    s_, e_ = d.isoformat(), (d + timedelta(days=1)).isoformat()
    tot = q1("SELECT COALESCE(SUM(total),0) t, COALESCE(SUM(tip),0) tip, COUNT(*) n FROM sales WHERE ts>=? AND ts<?", (s_, e_))
    by_m = q("SELECT method, SUM(total) t FROM sales WHERE ts>=? AND ts<? GROUP BY method", (s_, e_))
    apps = appointments_on(d)
    done = [x for x in apps if x["status"] == "done"]
    noshow = [x for x in apps if x["status"] == "noshow"]
    unpaid = [x for x in apps if x["status"] in ("booked", "confirmed")]
    low = [r for r in stock_overview() if r["status"] != "ok"]
    nxt = d + timedelta(days=1)
    while not _hours_for(nxt) and nxt < d + timedelta(days=8):
        nxt += timedelta(days=1)
    tomorrow = appointments_on(nxt)
    md = nxt.strftime("%m-%d")
    bdays = [c["name"] for c in q("SELECT name, birthday FROM clients WHERE birthday!=''") if (c["birthday"] or "")[5:10] == md]
    L = [f"🧾 Cierre del {fday(d)}",
         f"💷 Cobrado: £{tot['t']:.2f} en {tot['n']} ticket(s)" + (f" + £{tot['tip']:.2f} de propinas" if tot["tip"] else "")
         + (" (" + ", ".join(f"{m['method']} £{m['t']:.2f}" for m in by_m) + ")" if by_m else "")]
    L.append(f"✂️ Atendidas: {len(done)}" + (f" · No vinieron: {', '.join((x['client'] or '¿?') for x in noshow)}" if noshow else ""))
    if unpaid:
        L.append("⚠️ Sin cobrar: " + ", ".join(f"{x['start'][11:16]} {x['client'] or '¿?'}" for x in unpaid))
    if low:
        L.append(f"📦 Falta pedir ({len(low)}): " + ", ".join(_pname(r) for r in low[:8]) + ("…" if len(low) > 8 else ""))
    if tomorrow:
        L.append(f"📅 {fday(nxt).capitalize()}: {len(tomorrow)} cita(s)\n" + "\n".join(
            f"   {x['start'][11:16]} {x['client'] or '¿?'} — {x['service'] or ''}" + (f" ({x['staff']})" if x.get("staff") else "") for x in tomorrow))
    else:
        L.append(f"📅 {fday(nxt).capitalize()}: sin citas todavía.")
    if bdays:
        L.append("🎂 Cumplen años: " + ", ".join(bdays))
    return "\n".join(L)


def closing_spoken(day: date | None = None) -> str:
    d = day or date.today()
    tot = q1("SELECT COALESCE(SUM(total),0) t, COUNT(*) n FROM sales WHERE substr(ts,1,10)=?", (d.isoformat(),))
    apps = appointments_on(d)
    unpaid = sum(x["status"] in ("booked", "confirmed") for x in apps)
    low = sum(r["status"] != "ok" for r in stock_overview())
    nxt = d + timedelta(days=1)
    while not _hours_for(nxt) and nxt < d + timedelta(days=8):
        nxt += timedelta(days=1)
    n = len(appointments_on(nxt))
    t = f"Cierre del día: hoy se han cobrado {tot['t']:.2f} libras en {tot['n']} tickets."
    if unpaid:
        t += f" Quedan {unpaid} citas sin cobrar."
    if low:
        t += f" Hay {low} productos que pedir."
    t += f" El {DIAS[nxt.weekday()]} hay {n} citas."
    return t


# ───────────────────────── summaries for the desktop ─────────────────────────
def today_summary() -> dict:
    today = date.today()
    apps = appointments_on(today)
    now = datetime.now().isoformat()
    nxt = next((a for a in apps if a["start"] >= now and a["status"] in ("booked", "confirmed")), None)
    tot = q1("SELECT COALESCE(SUM(total),0) t, COUNT(*) n FROM sales WHERE substr(ts,1,10)=?", (today.isoformat(),))
    md = today.strftime("%m-%d")
    bdays = [c["name"] for c in q("SELECT name, birthday FROM clients WHERE birthday!=''") if (c["birthday"] or "")[5:10] == md]
    hours = _hours_for(today)
    return {
        "ok": True, "date": today.isoformat(), "salon": get_setting("salon_name", ""),
        "open": hours[0].strftime("%H:%M") if hours else None, "close": hours[1].strftime("%H:%M") if hours else None,
        "appointments": [{k: a.get(k) for k in ("id", "start", "end", "status", "client", "service", "staff", "staff_color", "allergies")} for a in apps],
        "next": {k: nxt.get(k) for k in ("start", "client", "service", "staff", "allergies")} if nxt else None,
        "takings": round(tot["t"], 2), "tickets": tot["n"],
        "low_stock": [{"name": f"{p['brand']} {p['name']}".strip(), "stock": p["stock"], "unit": p["unit"]} for p in low_stock()[:6]],
        "birthdays": bdays,
        "staff": [{"name": s["name"], "color": s["color"]} for s in q("SELECT name, color FROM staff WHERE active=1")],
    }


def cash_history(days: int = 90) -> list[dict]:
    """One row per day with sales (newest first) for the cash history table."""
    since = (date.today() - timedelta(days=days)).isoformat()
    rows = q("""SELECT substr(ts,1,10) d, method, SUM(total) t, SUM(tip) tip, COUNT(*) n FROM sales
                WHERE ts>=? GROUP BY d, method""", (since,))
    out: dict[str, dict] = {}
    for r in rows:
        x = out.setdefault(r["d"], {"date": r["d"], "total": 0.0, "tips": 0.0, "tickets": 0, "by": {}})
        x["total"] += r["t"] or 0; x["tips"] += r["tip"] or 0; x["tickets"] += r["n"]
        x["by"][r["method"] or "otros"] = round(x["by"].get(r["method"] or "otros", 0) + (r["t"] or 0), 2)
    done = {r["d"]: r["n"] for r in q("""SELECT substr(start,1,10) d, COUNT(*) n FROM appointments
                                         WHERE status='done' AND start>=? GROUP BY d""", (since,))}
    res = []
    for d in sorted(out, reverse=True):
        x = out[d]
        x.update({k: round(x[k], 2) for k in ("total", "tips")})
        x["services"] = done.get(d, 0)
        x["label"] = fday(date.fromisoformat(d))
        res.append(x)
    return res


def week_report(ref: date | None = None) -> str:
    """Summary of the week (Monday to ref), day by day, to say at the end of the week."""
    ref = ref or date.today()
    mon = ref - timedelta(days=ref.weekday())
    end = (ref + timedelta(days=1)).isoformat()
    per = {r["d"]: r for r in q("""SELECT substr(ts,1,10) d, SUM(total) t, COUNT(*) n FROM sales WHERE ts>=? AND ts<?
                                   GROUP BY d""", (mon.isoformat(), end))}
    tot = sum(r["t"] or 0 for r in per.values()); n = sum(r["n"] for r in per.values())
    pm = mon - timedelta(days=7)
    prev = q1("SELECT COALESCE(SUM(total),0) t FROM sales WHERE ts>=? AND ts<?", (pm.isoformat(), (pm + timedelta(days=ref.weekday() + 1)).isoformat()))["t"]
    days = []
    for i in range(ref.weekday() + 1):
        d = mon + timedelta(days=i)
        r = per.get(d.isoformat())
        if r or _hours_for(d):
            days.append(f"{DIAS[d.weekday()]} £{(r['t'] if r else 0):.0f}")
    lines = [f"Resumen de la semana: £{tot:.2f} en {n} ticket(s)."]
    if days:
        lines.append("Por días: " + ", ".join(days) + ".")
    if per:
        best = max(per.values(), key=lambda r: r["t"] or 0)
        lines.append(f"El mejor día fue el {fday(date.fromisoformat(best['d']))} con £{best['t']:.2f}.")
    if prev:
        diff = (tot - prev) / prev * 100
        lines.append(f"Respecto a la semana pasada: {'+' if diff >= 0 else ''}{diff:.0f} %.")
    top = q("""SELECT s.name, COUNT(*) n FROM appointments ap JOIN services s ON s.id=ap.service_id
               WHERE ap.status='done' AND ap.start>=? AND ap.start<? GROUP BY s.id ORDER BY n DESC LIMIT 3""", (mon.isoformat(), end))
    if top:
        lines.append("Servicios más hechos: " + ", ".join(f"{x['name']} ({x['n']})" for x in top) + ".")
    return " ".join(lines)


def _last_open_day_of_week(d: date) -> bool:
    return all(not _hours_for(d + timedelta(days=i)) for i in range(1, 7 - d.weekday()))


def panel_data(kind: str, day_s: str = "") -> dict:
    """Structured data for the desktop panels (Huecos, Caja, Stock)."""
    today = date.today()
    if kind == "slots":
        days = []
        d = today
        for _ in range(7):                      # today, and the next open days until 2 are shown
            hours = _hours_for(d)
            if hours:
                sl = free_slots(d, 30, limit=60)
                if sl or d != today:
                    days.append({"date": d.isoformat(), "label": fday(d) if d != today else "hoy",
                                 "open": hours[0].strftime("%H:%M"), "close": hours[1].strftime("%H:%M"),
                                 "slots": [{"t": t.strftime("%H:%M"), "staff": s["name"] if s else ""} for t, s in sl if t.minute % 30 == 0]})
            if len(days) >= 2:
                break
            d += timedelta(days=1)
        svcs = [{"name": s["name"], "min": s["duration_min"], "price": s["price"]}
                for s in q("SELECT name, duration_min, price FROM services WHERE active=1 ORDER BY name")]
        return {"ok": True, "kind": kind, "days": days, "services": svcs}
    if kind == "cash":
        def tot(a: date, b: date):
            r = q1("SELECT COALESCE(SUM(total),0) t, COALESCE(SUM(tip),0) tip, COUNT(*) n FROM sales WHERE ts>=? AND ts<?",
                   (a.isoformat(), b.isoformat()))
            return {"total": round(r["t"], 2), "tips": round(r["tip"], 2), "tickets": r["n"]}
        tm = today + timedelta(days=1)
        try:
            sel = date.fromisoformat(day_s) if day_s else today
        except ValueError:
            sel = today
        s, e = sel.isoformat(), (sel + timedelta(days=1)).isoformat()
        sales = q("""SELECT sa.id, sa.ts, sa.total, sa.tip, sa.method, sa.items, c.name client, st.name staff FROM sales sa
                     LEFT JOIN clients c ON c.id=sa.client_id LEFT JOIN staff st ON st.id=sa.staff_id
                     WHERE sa.ts>=? AND sa.ts<? ORDER BY sa.ts DESC""", (s, e))
        def what(js):
            try:
                return ", ".join(i.get("name", "") for i in json.loads(js or "[]"))
            except Exception:
                return ""
        return {"ok": True, "kind": kind, "date": sel.isoformat(), "label": fday(sel) if sel != today else "hoy",
                "day": tot(sel, sel + timedelta(days=1)), "history": cash_history(),
                "today": tot(today, tm), "week": tot(today - timedelta(days=today.weekday()), tm),
                "month": tot(today.replace(day=1), tm),
                "by_method": [{"method": m["method"], "total": round(m["t"], 2)} for m in
                              q("SELECT method, SUM(total) t FROM sales WHERE ts>=? AND ts<? GROUP BY method ORDER BY t DESC", (s, e))],
                "by_staff": [{"name": x["name"], "total": round(x["t"], 2), "commission": round(x["t"] * (x["pct"] or 0) / 100, 2)} for x in
                             q("""SELECT st.name, SUM(sa.total) t, st.commission_pct pct FROM sales sa JOIN staff st ON st.id=sa.staff_id
                                  WHERE sa.ts>=? AND sa.ts<? GROUP BY st.id ORDER BY t DESC""", (s, e))],
                "sales": [{"id": r["id"], "t": r["ts"][11:16], "client": r["client"] or "", "staff": r["staff"] or "", "total": r["total"],
                           "tip": r["tip"], "method": r["method"], "what": what(r["items"])} for r in sales],
                "pending": [{"id": a["id"], "t": a["start"][11:16], "client": a["client"], "service": a["service"], "price": a["price"]}
                            for a in appointments_on(sel) if a["status"] in ("booked", "confirmed")
                            and a["start"] <= datetime.now().isoformat()]}
    if kind == "recipes":
        return {"ok": True, "kind": kind, "items": recipes_all(), "cats": RECIPE_CATS}
    if kind == "month":
        return month_data(day_s or "")
    if kind == "clients":
        return {"ok": True, "items": clients_list()}
    if kind == "client":
        return client_detail(int(day_s or 0))
    if kind == "report":
        return report_data(day_s or "month")
    if kind == "closing":
        return {"ok": True, "text": closing_summary(), "settings": get_setting("closing", {"on": True, "time": "", "voice": True, "telegram": True}),
                "auto": {**AUTO_CHARGE_DEFAULT, **(get_setting("auto_charge", {}) or {})}}
    if kind == "macperm":
        from actions import mac_permissions
        return {"ok": True, **mac_permissions.status()}
    if kind == "voices":
        try:
            from actions import voice_id
            return {"ok": True, **voice_id.voices_status()}
        except Exception as e:
            return {"ok": False, "msg": str(e)}
    if kind == "backups":
        return {"ok": True, "items": backups_list(), "dirs": [str(d) for d in backup_dirs()], "last": get_setting("last_backup", "")}
    if kind == "stock":
        rows = stock_overview()
        items = [{"id": r["id"], "pname": r["name"], "brand": r["brand"] or "", "cost": r["cost"], "price": r["price"],
                  "size": float(r.get("size") or 0), "size_unit": r.get("size_unit") or "ml",
                  "name": _pname(r), "category": r["category"] or "", "stock": r["stock"], "min": r["min_stock"],
                  "unit": r["unit"] or "", "low": r["status"] != "ok", "status": r["status"], "retail": bool(r["retail"]),
                  "supplier": r["supplier"] or "", "need": r["need"], "used30": r["used30"], "days_left": r["days_left"],
                  "pct": r["pct"], "last_in": r["last_in"]} for r in rows]
        moves = [{"id": m["id"], "d": m["ts"][:16].replace("T", " "), "name": _pname(m), "qty": m["qty"], "unit": m["unit"] or "",
                  "reason": m["reason"] or "", "ref": m["ref"] or "",
                  "size": float(m.get("size") or 0), "size_unit": m.get("size_unit") or "ml"} for m in stock_moves_recent(40)]
        cats = sorted({i["category"] for i in items if i["category"]})
        return {"ok": True, "kind": kind, "items": items, "moves": moves, "cats": cats,
                "low": sum(i["status"] == "low" for i in items), "out": sum(i["status"] == "out" for i in items),
                "have": sum(i["status"] == "ok" for i in items),
                "value": round(sum(float(r["stock"] or 0) * float(r["cost"] or 0) for r in rows if r["stock"] > 0), 2),
                "retail_value": round(sum(float(r["stock"] or 0) * float(r["price"] or 0) for r in rows if r["stock"] > 0), 2)}
    return {"ok": False, "error": "unknown panel"}


# ───────────────────────── recipes (cremas, mascarillas, mezclas, fórmulas) ─────────────────────────
RECIPE_CATS = ["Crema", "Mascarilla", "Tratamiento", "Color / fórmula", "Mezcla", "Otro"]


def recipes_all() -> list[dict]:
    return q("SELECT * FROM recipes ORDER BY lower(name)")


def find_recipe(query: str):
    return _best(recipes_all(), query, minimum=30)


def recipe_save(name: str, ingredients: str = "", steps: str = "", notes: str = "", category: str = "",
                rid: int | None = None) -> dict:
    name = " ".join((name or "").split())[:120]
    if not name:
        raise ValueError("La receta necesita un nombre.")
    ex = q1("SELECT * FROM recipes WHERE id=?", (rid,)) if rid else q1("SELECT * FROM recipes WHERE lower(name)=lower(?)", (name,))
    vals = (name, (category or "").strip()[:40], (ingredients or "").strip()[:4000], (steps or "").strip()[:6000],
            (notes or "").strip()[:2000], now_iso())
    if ex:
        run("UPDATE recipes SET name=?, category=?, ingredients=?, steps=?, notes=?, updated=? WHERE id=?", vals + (ex["id"],))
        return q1("SELECT * FROM recipes WHERE id=?", (ex["id"],))
    new_id = run("INSERT INTO recipes(name, category, ingredients, steps, notes, updated, created) VALUES(?,?,?,?,?,?,?)",
                 vals + (now_iso(),))
    return q1("SELECT * FROM recipes WHERE id=?", (new_id,))


def recipe_text(r: dict) -> str:
    parts = [f"Receta «{r['name']}»" + (f" ({r['category']})" if r.get("category") else "") + "."]
    if r.get("ingredients"):
        parts.append("Ingredientes: " + "; ".join(x.strip() for x in r["ingredients"].splitlines() if x.strip()) + ".")
    if r.get("steps"):
        parts.append("Preparación: " + " ".join(x.strip() for x in r["steps"].splitlines() if x.strip()))
    if r.get("notes"):
        parts.append("Notas: " + r["notes"])
    return " ".join(parts)


def _show_stock(view: str = "all"):
    """Opens the Stock screen filtered (have / missing / out / all)."""
    try:
        from actions import hud_bridge
        hud_bridge.request_panel("stock", view or "all")
    except Exception as e:
        print(f"[Lumi] Stock: no pude mostrarlo: {e}")


def _show_recipe(r: dict | None = None):
    """Opens the «Recetas» screen (on the desktop on Mac, as a window on Windows) with that recipe."""
    try:
        from actions import hud_bridge
        hud_bridge.request_panel("recipes", str(r["id"]) if r else "")
    except Exception as e:
        print(f"[Lumi] Recetas: no pude mostrarla: {e}")


def recipes_tool(parameters: dict, player=None, speak=None) -> str:
    p = parameters or {}
    act = (p.get("action") or "get").lower()
    name = (p.get("name") or "").strip()
    if act in ("add", "save", "update"):
        old = find_recipe(name) if act == "update" and name else None
        try:
            r = recipe_save(name or (old or {}).get("name", ""),
                            p.get("ingredients") if p.get("ingredients") is not None else (old or {}).get("ingredients", ""),
                            p.get("steps") if p.get("steps") is not None else (old or {}).get("steps", ""),
                            p.get("notes") if p.get("notes") is not None else (old or {}).get("notes", ""),
                            p.get("category") or (old or {}).get("category", ""), (old or {}).get("id"))
        except ValueError as e:
            return str(e)
        _show_recipe(r)
        return f"Receta «{r['name']}» guardada y abierta en pantalla."
    if act == "list":
        rs = recipes_all()
        if not rs:
            return "Todavía no hay recetas guardadas."
        _show_recipe(None)
        return f"{len(rs)} receta(s): " + ", ".join(r["name"] for r in rs[:40]) + "."
    if act == "delete":
        r = find_recipe(name)
        if not r:
            return f"No encuentro ninguna receta parecida a «{name}»."
        run("DELETE FROM recipes WHERE id=?", (r["id"],))
        return f"Receta «{r['name']}» borrada."
    if act == "open":
        _show_recipe(find_recipe(name) if name else None)
        return "Recetas abiertas en pantalla."
    # get / show
    r = find_recipe(name)
    if not r:
        rs = recipes_all()
        hint = (" Las que hay: " + ", ".join(x["name"] for x in rs[:15]) + ".") if rs else " Todavía no hay recetas guardadas."
        return f"No encuentro ninguna receta parecida a «{name}».{hint}"
    _show_recipe(r)
    return recipe_text(r) + " (Ya está en pantalla: dile a Mirta que la tiene delante; léela solo si te lo pide.)"


RECIPES_DECLARATION = {
    "name": "recipes",
    "description": ("Mirta's recipe notebook for creams, masks, treatments, colour formulas and mixes. "
                    "get = show a recipe by its name on the screen (also 'enséñame / dime la receta de…'); "
                    "add = save a new one (dictated or explained by voice: put the name, ingredients one per line with "
                    "quantities, the steps, notes, category); update = change one; list; delete (only with a clear yes); "
                    "open = open the recipe notebook on screen."),
    "parameters": {"type": "OBJECT", "properties": {
        "action":      {"type": "STRING", "description": "get | add | update | list | delete | open"},
        "name":        {"type": "STRING", "description": "Recipe name (or words of it)"},
        "category":    {"type": "STRING", "description": "Crema | Mascarilla | Tratamiento | Color / fórmula | Mezcla | Otro"},
        "ingredients": {"type": "STRING", "description": "One ingredient per line, with quantity"},
        "steps":       {"type": "STRING", "description": "How to make / apply it"},
        "notes":       {"type": "STRING", "description": "Extra notes (for which hair, warnings, cost...)"}},
        "required": ["action"]},
}


def _keys_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "api_keys.json"


def hf_status() -> dict:
    try:
        cfg = json.loads(_keys_path().read_text(encoding="utf-8-sig"))
    except Exception:
        cfg = {}
    tok = (cfg.get("huggingface_token") or cfg.get("hf_token") or "").strip()
    return {"set": bool(tok), "hint": (tok[:5] + "…" + tok[-4:]) if len(tok) > 12 else "",
            "gemini_image": bool((cfg.get("gemini_image_key") or "").strip()),
            "openai": bool((cfg.get("openai_api_key") or "").strip()),
            "cloudflare": bool((cfg.get("cloudflare_token") or "").strip() and (cfg.get("cloudflare_account_id") or "").strip())}


def panel_meta() -> dict:
    try:
        from actions import web_booking
        web = web_booking.status()
    except Exception:
        web = {}
    return {"ok": True, "hf": hf_status(), "web": web,
            "services": [{"id": s["id"], "name": s["name"], "cat": s["category"] or "", "min": s["duration_min"], "price": s["price"],
                          "products": json.loads(s["products"] or "[]")}
                         for s in q("SELECT * FROM services WHERE active=1 ORDER BY category, name")],
            "products": [{"id": p["id"], "name": f"{p['brand'] or ''} {p['name']}".strip(), "unit": p["unit"] or "ud",
                          "size": float(p["size"] or 0), "size_unit": p["size_unit"] or "ml"}
                         for p in q("SELECT * FROM products WHERE active=1 ORDER BY brand, name")],
            "staff": [{"id": s["id"], "name": s["name"]} for s in q("SELECT id, name FROM staff WHERE active=1 ORDER BY name")],
            "clients": [{"id": c["id"], "name": c["name"], "phone": c["phone"] or ""}
                        for c in q("SELECT id, name, phone FROM clients ORDER BY name LIMIT 2000")],
            "methods": pay_methods(), "currency": CURRENCY,
            "hours": get_setting("hours", DEFAULT_HOURS),
            "staff_full": [{"id": s["id"], "name": s["name"], "role": s["role"] or "", "commission": s["commission_pct"] or 0,
                            "phone": s["phone"] or ""} for s in q("SELECT * FROM staff WHERE active=1 ORDER BY name")]}


def day_data(day_s: str) -> dict:
    """One day for the agenda screen: opening hours, appointments and free 30-min slots."""
    try:
        d = date.fromisoformat(day_s) if day_s else date.today()
    except ValueError:
        d = date.today()
    hours = _hours_for(d)
    apps = appointments_on(d)
    slots = []
    if hours:
        staff = q("SELECT * FROM staff WHERE active=1") or [None]
        t, now = hours[0], datetime.now()
        while t + timedelta(minutes=30) <= hours[1]:
            if t > now:
                free = [s["name"] if s else "" for s in staff if not _busy(s["id"] if s else None, t, t + timedelta(minutes=30))]
                if free:
                    slots.append({"t": t.strftime("%H:%M"), "staff": free})
            t += timedelta(minutes=30)
    return {"ok": True, "date": d.isoformat(), "label": fday(d), "closed": not hours,
            "open": hours[0].strftime("%H:%M") if hours else None, "close": hours[1].strftime("%H:%M") if hours else None,
            "slots": slots,
            "appointments": [{"id": a["id"], "t": a["start"][11:16], "end": a["end"][11:16], "status": a["status"],
                              "client": a["client"] or "", "phone": a["client_phone"] or "", "service": a["service"] or "",
                              "staff": a["staff"] or "", "price": a["price"], "allergies": a["allergies"] or "",
                              "notes": a["notes"] or "", "client_id": a.get("client_id")} for a in apps]}


def _f(v, default=0.0) -> float:
    try:
        return float(str(v).replace(",", ".")) if v not in (None, "") else default
    except ValueError:
        return default


def panel_action(b: dict) -> dict:
    """Edits made from the desktop screens (agenda, caja, stock). Returns {"ok", "msg"}."""
    a = b.get("action", "")
    try:
        if a == "book":
            name = (b.get("client") or "").strip()
            if not name or not b.get("service") or not b.get("time"):
                return {"ok": False, "msg": "Falta el nombre, el servicio o la hora."}
            exact = q1("SELECT * FROM clients WHERE lower(name)=lower(?)", (name,))
            phone = (b.get("phone") or "").strip()
            if exact and phone and not exact.get("phone"):
                update_client(exact["id"], phone=phone)
            elif not exact:
                add_client(name, phone=phone)
            msg = book(name, b["service"], f"{b.get('date') or date.today().isoformat()} {b['time']}",
                       b.get("staff") or "", phone, b.get("notes") or "")
            return {"ok": msg.startswith("Cita #"), "msg": msg}
        if a == "cancel":
            return {"ok": True, "msg": cancel(appt_id=int(b["id"]), noshow=bool(b.get("noshow")))}
        if a == "client_save":
            name = (b.get("name") or "").strip()
            if not name:
                return {"ok": False, "msg": "Pon el nombre de la clienta."}
            fields = {k: (b.get(k) or "").strip() for k in ("phone", "email", "birthday", "allergies", "preferences", "notes")}
            if b.get("id"):
                cid = int(b["id"])
                run("""UPDATE clients SET name=?, phone=?, email=?, birthday=?, allergies=?, preferences=?, notes=?,
                       consent_photos=?, consent_marketing=? WHERE id=?""",
                    (name, fields["phone"], fields["email"], fields["birthday"], fields["allergies"], fields["preferences"],
                     fields["notes"], 1 if b.get("consent_photos") else 0, 1 if b.get("consent_marketing") else 0, cid))
                return {"ok": True, "msg": f"Ficha de {name} guardada.", "id": cid}
            cid = run("""INSERT INTO clients(name, phone, email, birthday, allergies, preferences, notes, consent_photos,
                         consent_marketing, created) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                      (name, fields["phone"], fields["email"], fields["birthday"], fields["allergies"], fields["preferences"],
                       fields["notes"], 1 if b.get("consent_photos") else 0, 1 if b.get("consent_marketing") else 0, now_iso()))
            return {"ok": True, "msg": f"{name} añadida a las clientas.", "id": cid}
        if a == "client_delete":
            cid = int(b["id"])
            if q1("SELECT 1 FROM appointments WHERE client_id=? AND status IN ('booked','confirmed') AND start>=?", (cid, now_iso())):
                return {"ok": False, "msg": "Tiene citas pendientes: anúlelas primero."}
            for ph in q("SELECT path FROM photos WHERE client_id=?", (cid,)):
                (PHOTOS_DIR / ph["path"]).unlink(missing_ok=True)
            run("DELETE FROM photos WHERE client_id=?", (cid,))
            run("DELETE FROM formulas WHERE client_id=?", (cid,))
            run("UPDATE appointments SET client_id=NULL WHERE client_id=?", (cid,))
            run("UPDATE sales SET client_id=NULL WHERE client_id=?", (cid,))
            run("DELETE FROM clients WHERE id=?", (cid,))
            return {"ok": True, "msg": "Clienta borrada con sus fotos y fórmulas."}
        if a == "formula_add":
            msg = add_formula("", b.get("formula") or "", b.get("service") or "", b.get("staff") or "", b.get("notes") or "", cid=b.get("id"))
            return {"ok": msg.startswith("Fórmula"), "msg": msg}
        if a == "formula_delete":
            run("DELETE FROM formulas WHERE id=?", (int(b["id"]),))
            return {"ok": True, "msg": "Fórmula borrada."}
        if a == "photo_add":
            import base64
            raw = (b.get("data") or "").split(",", 1)[-1]
            try:
                data = base64.b64decode(raw)
            except Exception:
                return {"ok": False, "msg": "La foto no se pudo leer."}
            return save_client_photo(int(b["id"]), data, b.get("kind") or "antes", (b.get("note") or "").strip())
        if a == "photo_delete":
            r = q1("SELECT path FROM photos WHERE id=?", (int(b["id"]),))
            if r:
                (PHOTOS_DIR / r["path"]).unlink(missing_ok=True)
            run("DELETE FROM photos WHERE id=?", (int(b["id"]),))
            return {"ok": True, "msg": "Foto borrada."}
        if a == "service_products_save":
            items = []
            for it in b.get("items") or []:
                try:
                    pid, qty = int(it["product_id"]), float(it["qty"])
                except Exception:
                    continue
                if qty > 0 and q1("SELECT 1 FROM products WHERE id=?", (pid,)):
                    items.append({"product_id": pid, "qty": round(qty, 4)})
            run("UPDATE services SET products=? WHERE id=?", (json.dumps(items), int(b["id"])))
            return {"ok": True, "msg": "Productos del servicio guardados: se descontarán solos al cobrar." if items else "El servicio ya no descuenta productos."}
        if a in ("web_deploy", "web_save", "web_sync", "web_off"):
            from actions import web_booking as wb
            if a == "web_deploy":
                r = wb.deploy(b.get("account") or "", b.get("token") or "", (b.get("name") or "").strip(),
                              (b.get("address") or "").strip(), (b.get("phone") or "").strip())
                return r
            if a == "web_save":
                wb._set_cfg(name=(b.get("name") or "").strip(), address=(b.get("address") or "").strip(),
                            phone=(b.get("phone") or "").strip(), notice_h=max(0.0, _f(b.get("notice_h"), 2)))
                if wb.cfg().get("url"):
                    wb._set_cfg(on=True)
                    threading.Thread(target=lambda: wb.sync_once(force=True), daemon=True).start()
                return {"ok": True, "msg": "Datos de la página guardados."}
            if a == "web_off":
                try:
                    c = wb.cfg()
                    wb._admin("POST", "/api/admin/sync", {"paused": True, "salon": {"name": c.get("name"), "phone": c.get("phone")},
                                                          "services": [], "slots": {}})
                except Exception:
                    pass
                wb._set_cfg(on=False)
                return {"ok": True, "msg": "Reservas online pausadas (la página dirá que ahora no se puede reservar)."}
            return wb.sync_once(force=True)
        if a in ("mac_perm", "mac_reveal"):
            from actions import mac_permissions
            return mac_permissions.reveal_app() if a == "mac_reveal" else mac_permissions.request(b.get("kind") or "")
        if a in ("voice_enroll", "voice_delete", "voice_lock"):
            from actions import voice_id
            if a == "voice_enroll":
                return voice_id.enroll_start(b.get("name") or "")
            if a == "voice_delete":
                sid = voice_id.get()
                ok = bool(sid and sid.book.remove(b.get("name") or ""))
                return {"ok": ok, "msg": "Voz borrada." if ok else "No encuentro esa voz."}
            on = bool(b.get("on"))
            st = voice_id.voices_status()
            if on and not st["voices"]:
                return {"ok": False, "msg": "Primero registre al menos una voz (la suya)."}
            set_setting("voice_lock", {"on": on})
            return {"ok": True, "msg": "Lumi solo responderá a las voces registradas." if on else "Lumi responde a cualquier persona."}
        if a == "auto_charge_save":
            set_setting("auto_charge", {"on": bool(b.get("on")), "method": (b.get("method") or "").strip(),
                                        "after_min": max(0, int(_f(b.get("after_min"), 15)))})
            return {"ok": True, "msg": "Cobro automático guardado."}
        if a == "week_send":
            send_week_report()
            return {"ok": True, "msg": "Informe de la semana enviado por Telegram."}
        if a == "closing_save":
            set_setting("closing", {"on": bool(b.get("on")), "time": (b.get("time") or "").strip()[:5],
                                    "voice": bool(b.get("voice")), "telegram": bool(b.get("telegram"))})
            return {"ok": True, "msg": "Cierre del día guardado."}
        if a == "closing_send":
            send_closing(voice=False, telegram=True)
            return {"ok": True, "msg": "Cierre enviado por Telegram." }
        if a == "backup_now":
            r = backup(force=True)
            return {"ok": r["ok"], "msg": f"Copia hecha en {len(r['files'])} sitio(s)." if r["ok"] else "No se pudo hacer la copia: " + "; ".join(r["errors"])}
        if a == "backup_restore":
            return restore_backup(b.get("name") or "")
        if a == "appt_edit":
            ok, msg = edit_appointment(int(b["id"]), client=b.get("client") or "", phone=b.get("phone") or "",
                                       service=b.get("service") or "", day_s=b.get("date") or "", time_s=b.get("time") or "",
                                       staff=b.get("staff"), notes=b.get("notes"), price=b.get("price"))
            return {"ok": ok, "msg": msg}
        if a in ("tg_pair", "tg_unlink", "tg_status"):
            from actions import telegram_link
            if a == "tg_pair":
                return telegram_link.begin_pairing(b.get("token") or "")
            if a == "tg_unlink":
                return telegram_link.unlink()
            return {"ok": True, **telegram_link.status()}
        if a == "cf_save":
            acc, tok = (b.get("account") or "").strip(), (b.get("token") or "").strip()
            if (acc or tok) and not (re.fullmatch(r"[0-9a-f]{32}", acc) and len(tok) > 20):
                return {"ok": False, "msg": "Revise los datos: el Account ID son 32 letras/números y el token es largo."}
            path = _keys_path()
            try:
                cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            except Exception:
                cfg = {}
            cfg["cloudflare_account_id"], cfg["cloudflare_token"] = acc, tok
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "msg": "Cloudflare guardado: imágenes gratis cada día." if tok else "Cloudflare borrado."}
        if a == "openai_key_save":
            k = (b.get("key") or "").strip()
            if k and not k.startswith("sk-"):
                return {"ok": False, "msg": "Las claves de OpenAI empiezan por sk-"}
            path = _keys_path()
            try:
                cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            except Exception:
                cfg = {}
            cfg["openai_api_key"] = k
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "msg": "Clave de OpenAI guardada: Lumi creará las fotos con el motor de ChatGPT." if k else "Clave de OpenAI borrada."}
        if a == "img_key_save":
            k = (b.get("key") or "").strip()
            if k and not k.startswith("AIza"):
                return {"ok": False, "msg": "Las claves de Google AI Studio empiezan por AIza"}
            path = _keys_path()
            try:
                cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            except Exception:
                cfg = {}
            cfg["gemini_image_key"] = k
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                from actions import image_studio
                image_studio._img_client = None
                image_studio._no_quota_until = 0
            except Exception:
                pass
            return {"ok": True, "msg": "Clave de imágenes guardada: Lumi usará Gemini para fotos realistas." if k else "Clave de imágenes borrada."}
        if a == "hf_save":
            tok = (b.get("token") or "").strip()
            if tok and not tok.startswith("hf_"):
                return {"ok": False, "msg": "El token de Hugging Face empieza por hf_"}
            path = _keys_path()
            try:
                cfg = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            except Exception:
                cfg = {}
            cfg["huggingface_token"] = tok
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            return {"ok": True, "msg": "Token de Hugging Face guardado: ya puedo crear imágenes gratis." if tok else "Token borrado."}
        if a == "charge_appt":
            msg = charge(appt_id=int(b["id"]), method=b.get("method") or "efectivo", tip=_f(b.get("tip")),
                         amount=b.get("amount") if b.get("amount") not in (None, "") else None)
            return {"ok": msg.startswith("Cobrado"), "msg": msg}
        if a == "sale_add":
            total = _f(b.get("amount"))
            if total <= 0:
                return {"ok": False, "msg": "Pon un importe."}
            c = q1("SELECT * FROM clients WHERE lower(name)=lower(?)", ((b.get("client") or "").strip(),)) if b.get("client") else None
            items = [{"type": "manual", "name": (b.get("concept") or "Venta").strip(), "price": total}]
            sid = run("INSERT INTO sales(ts, client_id, total, tip, method, items, notes) VALUES(?,?,?,?,?,?,?)",
                      (now_iso(), c["id"] if c else None, total, _f(b.get("tip")), b.get("method") or "efectivo",
                       json.dumps(items, ensure_ascii=False), "manual"))
            return {"ok": True, "msg": f"Cobro de £{total:.2f} añadido (ticket #{sid})."}
        if a == "sale_edit":
            s = q1("SELECT * FROM sales WHERE id=?", (int(b["id"]),))
            if not s:
                return {"ok": False, "msg": "No encuentro ese ticket."}
            run("UPDATE sales SET total=?, tip=?, method=? WHERE id=?",
                (_f(b.get("amount"), s["total"]), _f(b.get("tip"), s["tip"]), b.get("method") or s["method"], s["id"]))
            return {"ok": True, "msg": f"Ticket #{s['id']} corregido."}
        if a == "sale_delete":
            s = q1("SELECT * FROM sales WHERE id=?", (int(b["id"]),))
            if not s:
                return {"ok": False, "msg": "No encuentro ese ticket."}
            run("DELETE FROM sales WHERE id=?", (s["id"],))
            if s["appointment_id"]:          # the appointment goes back to "pending payment"
                run("UPDATE appointments SET status='booked' WHERE id=? AND status='done'", (s["appointment_id"],))
            return {"ok": True, "msg": f"Ticket #{s['id']} borrado."}
        if a == "stock_adjust":
            p = q1("SELECT * FROM products WHERE id=?", (int(b["id"]),))
            if not p:
                return {"ok": False, "msg": "No encuentro ese producto."}
            reason = (b.get("reason") or "ajuste").strip().lower()
            if b.get("in_size") and float(p.get("size") or 0) > 0:      # quantity given in ml / g
                b["delta"] = _f(b.get("delta")) / float(p["size"])
            if reason not in ("ajuste", "entrada", "uso", "venta", "pedido", "rotura"):
                reason = "ajuste"
            delta = _f(b.get("delta"))
            if reason in ("uso", "venta", "rotura"):
                delta = -abs(delta)
            elif reason in ("entrada", "pedido"):
                delta = abs(delta)
            if not delta:
                return {"ok": False, "msg": "Pon una cantidad."}
            p = move_stock(p, delta, reason, (b.get("note") or "pantalla").strip()[:80])
            return {"ok": True, "msg": f"{p['name']}: quedan {qty_text(p)}."}
        if a == "stock_receive":
            ids = [int(x) for x in (b.get("ids") or [])]
            rows = [r for r in stock_overview() if r["status"] != "ok" and (not ids or r["id"] in ids)]
            for r in rows:
                move_stock(r, r["need"], "pedido", "pedido recibido")
            return {"ok": True, "msg": f"Pedido recibido: {len(rows)} producto(s) repuestos." if rows else "No había nada pendiente de pedir."}
        if a == "stock_move_delete":
            m = q1("SELECT * FROM stock_moves WHERE id=?", (int(b["id"]),))
            if not m:
                return {"ok": False, "msg": "No encuentro ese movimiento."}
            run("UPDATE products SET stock=stock-? WHERE id=?", (m["qty"], m["product_id"]))
            run("DELETE FROM stock_moves WHERE id=?", (m["id"],))
            return {"ok": True, "msg": "Movimiento deshecho."}
        if a == "product_save":
            name = (b.get("name") or "").strip()
            if not name:
                return {"ok": False, "msg": "Pon el nombre del producto."}
            vals = (name, (b.get("brand") or "").strip(), (b.get("unit") or "ud").strip() or "ud", _f(b.get("min_stock")),
                    _f(b.get("cost")), _f(b.get("price")))
            cat = (b.get("category") or "").strip()
            size, size_unit = _f(b.get("size")), ((b.get("size_unit") or "ml").strip() or "ml")
            if b.get("id"):
                p = q1("SELECT * FROM products WHERE id=?", (int(b["id"]),))
                if not p:
                    return {"ok": False, "msg": "No encuentro ese producto."}
                run("UPDATE products SET name=?, brand=?, unit=?, min_stock=?, cost=?, price=?, category=?, size=?, size_unit=? WHERE id=?",
                    vals + (cat, size, size_unit, p["id"]))
                new_stock = _f(b.get("stock"), p["stock"])
                if new_stock != p["stock"]:
                    move_stock(p, new_stock - p["stock"], "ajuste", "pantalla")
                return {"ok": True, "msg": f"{name} guardado."}
            np_ = add_product(name, brand=vals[1], category=cat, stock=_f(b.get("stock")), min_stock=vals[3], cost=vals[4], price=vals[5],
                              unit=vals[2], supplier=(b.get("supplier") or "").strip())
            run("UPDATE products SET size=?, size_unit=? WHERE id=?", (size, size_unit, np_["id"]))
            return {"ok": True, "msg": f"{name} añadido al inventario."}
        if a == "hours_save":
            hours = {}
            for k, v in (b.get("hours") or {}).items():
                if v and len(v) == 2 and v[0] < v[1]:
                    datetime.strptime(v[0], "%H:%M"); datetime.strptime(v[1], "%H:%M")
                    hours[str(int(k))] = [v[0], v[1]]
            set_setting("hours", hours)
            return {"ok": True, "msg": "Horario guardado."}
        if a == "service_save":
            name = (b.get("name") or "").strip()
            if not name:
                return {"ok": False, "msg": "Pon el nombre del servicio."}
            vals = (name, (b.get("category") or "").strip(), max(5, int(_f(b.get("duration"), 30))), _f(b.get("price")))
            if b.get("id"):
                run("UPDATE services SET name=?, category=?, duration_min=?, price=? WHERE id=?", vals + (int(b["id"]),))
                return {"ok": True, "msg": f"{name} guardado."}
            ex = q1("SELECT * FROM services WHERE lower(name)=lower(?)", (name,))
            if ex:
                run("UPDATE services SET category=?, duration_min=?, price=?, active=1 WHERE id=?", vals[1:] + (ex["id"],))
            else:
                run("INSERT INTO services(name, category, duration_min, price) VALUES(?,?,?,?)", vals)
            return {"ok": True, "msg": f"{name} añadido."}
        if a == "service_delete":
            run("UPDATE services SET active=0 WHERE id=?", (int(b["id"]),))
            return {"ok": True, "msg": "Servicio quitado de la lista."}
        if a == "staff_save":
            name = (b.get("name") or "").strip()
            if not name:
                return {"ok": False, "msg": "Pon el nombre."}
            if b.get("id"):
                run("UPDATE staff SET name=?, role=?, commission_pct=?, phone=? WHERE id=?",
                    (name, (b.get("role") or "").strip(), _f(b.get("commission")), (b.get("phone") or "").strip(), int(b["id"])))
                return {"ok": True, "msg": f"{name} guardado."}
            ex = q1("SELECT * FROM staff WHERE lower(name)=lower(?)", (name,))
            if ex:
                run("UPDATE staff SET active=1, role=?, commission_pct=? WHERE id=?",
                    ((b.get("role") or "").strip() or ex["role"], _f(b.get("commission"), ex["commission_pct"] or 0), ex["id"]))
            else:
                add_staff(name, b.get("role") or "", _f(b.get("commission")), b.get("phone") or "")
            return {"ok": True, "msg": f"{name} añadido al equipo."}
        if a == "staff_delete":
            run("UPDATE staff SET active=0 WHERE id=?", (int(b["id"]),))
            return {"ok": True, "msg": "Quitado del equipo."}
        if a == "methods_save":
            ms = [m.strip().lower() for m in (b.get("methods") or []) if m and m.strip()]
            if not ms:
                return {"ok": False, "msg": "Deja al menos una forma de pago."}
            set_setting("pay_methods", list(dict.fromkeys(ms)))
            return {"ok": True, "msg": "Formas de pago guardadas."}
        if a == "recipe_save":
            try:
                r = recipe_save(b.get("name", ""), b.get("ingredients", ""), b.get("steps", ""), b.get("notes", ""),
                                b.get("category", ""), int(b["id"]) if b.get("id") else None)
            except ValueError as e:
                return {"ok": False, "msg": str(e)}
            return {"ok": True, "msg": f"Receta «{r['name']}» guardada.", "id": r["id"]}
        if a == "recipe_delete":
            run("DELETE FROM recipes WHERE id=?", (int(b["id"]),))
            return {"ok": True, "msg": "Receta borrada."}
        if a == "product_delete":
            run("UPDATE products SET active=0 WHERE id=?", (int(b["id"]),))
            return {"ok": True, "msg": "Producto quitado del inventario."}
    except Exception as e:
        return {"ok": False, "msg": f"No se pudo: {e}"}
    return {"ok": False, "msg": "Acción desconocida."}


# ───────────────────────── automations ─────────────────────────
_auto_started = False


def _auto_loop():
    from actions.addons_notify import alert
    done = {}
    while True:
        try:
            now = datetime.now()
            key = now.date().isoformat()
            if now.hour >= 8 and done.get("morning") != key:
                done["morning"] = key
                backup()
                s = today_summary()
                msg = f"Buenos días. Hoy hay {len(s['appointments'])} cita(s)."
                if s["next"]:
                    msg += f" La primera: {s['next']['start'][11:16]} {s['next']['client']} ({s['next']['service']})."
                if s["birthdays"]:
                    msg += " Hoy cumple(n) años: " + ", ".join(s["birthdays"]) + "."
                if s["low_stock"]:
                    msg += f" Hay {len(s['low_stock'])} producto(s) con stock bajo."
                alert(msg, key="salon-morning-" + key, cooldown_s=20 * 3600)
            hours = _hours_for(now.date())
            cs = get_setting("closing", {"on": True, "time": "", "voice": True, "telegram": True})
            when = None
            if hours:
                when = hours[1] + timedelta(minutes=60)          # one hour after closing (default)
                if cs.get("time"):
                    try:
                        hh, mm = (int(x) for x in cs["time"].split(":")[:2])
                        when = datetime.combine(now.date(), datetime.min.time()).replace(hour=hh, minute=mm)
                    except Exception:
                        pass
            if when and now >= when and done.get("evening") != key and get_setting("closing_sent", "") != key:
                done["evening"] = key
                set_setting("closing_sent", key)
                if cs.get("on", True):
                    send_closing(voice=cs.get("voice", True), telegram=cs.get("telegram", True))
                backup(force=True, tag="cierre")
                if _last_open_day_of_week(now.date()) and get_setting("week_sent", "") != key:
                    set_setting("week_sent", key)
                    send_week_report(now.date())
            if now.weekday() == 0 and now.hour >= 10 and done.get("weekly") != key:
                done["weekly"] = key
                cutoff = (now.date() - timedelta(days=60)).isoformat()
                lost = q("SELECT name FROM clients WHERE last_visit!='' AND last_visit<? ORDER BY last_visit LIMIT 10", (cutoff,))
                if lost:
                    alert("Clientes que no vienen desde hace más de 2 meses: " + ", ".join(c["name"] for c in lost)
                          + ". ¿Les mando un mensaje?", key="salon-lost-" + key, cooldown_s=6 * 86400)
        except Exception as e:
            print(f"[Lumi] Salon automations: {e}")
        try:
            auto_charge_due()
        except Exception as e:
            print(f"[Lumi] Cobro automático: {e}")
        time.sleep(60)


def send_week_report(day: date | None = None) -> str:
    """End of the week: the week's report by Telegram (and on the desktop)."""
    d = day or date.today()
    txt = "📊 Informe de la semana\n" + week_report(d) + "\n\n" + report_text("week")
    try:
        from actions import telegram_link
        if telegram_link.configured():
            telegram_link.send(txt)
    except Exception as e:
        print(f"[Lumi] Informe semanal por Telegram: {e}")
    try:
        from actions import notify
        notify._log("AVISO: " + txt.replace("\n", " · ")[:600])
    except Exception:
        pass
    return txt


def send_closing(voice: bool = True, telegram: bool = True) -> str:
    txt = closing_summary()
    try:
        from actions import notify
        notify._log("AVISO: " + txt.replace("\n", " · "))
    except Exception:
        pass
    if telegram:
        try:
            from actions import telegram_link
            if telegram_link.configured():
                telegram_link.send(txt)
        except Exception as e:
            print(f"[Lumi] Cierre por Telegram: {e}")
    if voice:
        try:
            from actions import notify
            notify.say(closing_spoken())
        except Exception:
            pass
    return txt


def start():
    global _auto_started
    if _auto_started:
        return
    _auto_started = True
    db()
    threading.Thread(target=_auto_loop, daemon=True, name="salon-auto").start()
    try:
        from actions import web_booking
        web_booking.start()
    except Exception as e:
        print(f"[Lumi] Reservas online no disponibles: {e}")


# ───────────────────────── voice tool ─────────────────────────
DIAS_LARGOS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def salon_tool(parameters: dict, player=None, speak=None) -> str:
    """Every answer starts with the real date and time: Lumi runs for days and its own idea of «today» can go stale."""
    now = datetime.now()
    res = _salon_tool(parameters, player, speak)
    return (f"[Ahora: {DIAS_LARGOS[now.weekday()]} {now:%d/%m/%Y %H:%M}. «Hoy» = {now:%Y-%m-%d}. "
            f"Calendario: {calendar_hint(14)}] " + str(res))


def _salon_tool(parameters: dict, player=None, speak=None) -> str:
    a = parameters or {}
    act = (a.get("action") or "today").lower()
    try:
        if act in ("edit", "edit_appointment", "update_appointment"):
            ap = _find_appointment(a.get("client", ""), a.get("when", ""), a.get("id"))
            if not ap:
                return "No encuentro esa cita."
            nd = nt = ""
            if a.get("new_when"):
                d = parse_dt(a["new_when"])
                if not d:
                    return "No entiendo la nueva fecha y hora."
                nd, nt = d.date().isoformat(), d.strftime("%H:%M")
            ok, msg = edit_appointment(ap["id"], client=a.get("new_client", ""), phone=a.get("phone", ""),
                                       service=a.get("service", ""), day_s=nd, time_s=nt,
                                       staff=a.get("staff") if a.get("staff") else None,
                                       notes=a.get("notes") if a.get("notes") else None, price=a.get("price"))
            return msg
        if act in ("week_report", "weekly", "semana"):
            return week_report()
        if act in ("report", "informe", "business_report"):
            return report_text(a.get("period") or "month")
        if act in ("closing", "cierre", "close_day"):
            return closing_summary()
        if act in ("add_formula", "formula"):
            return add_formula(a.get("client", ""), a.get("formula", "") or a.get("notes", ""), a.get("service", ""), a.get("staff", ""))
        if act == "backup":
            r = backup(force=True)
            return f"Copia de seguridad hecha ({len(r['files'])} sitio(s))." if r["ok"] else "No pude hacer la copia."
        if act == "service_products":
            svc = find_service(a.get("service", ""))
            p = find_product(a.get("product", ""))
            if not svc or not p:
                return "Dime el servicio y el producto."
            qty = float(a.get("qty") or 0)
            if (a.get("unit") or "").lower() in ("ml", "g", "gr") and float(p.get("size") or 0) > 0:
                qty = qty / float(p["size"])
            link_product_to_service(svc, p, qty)
            return f"Cada {svc['name']} descontará {a.get('qty')} {a.get('unit') or p['unit']} de {_pname(p)}."
        if act in ("today", "agenda"):
            return agenda_text(parse_day(a.get("date")), a.get("staff", ""))
        if act == "book":
            return book(a.get("client", ""), a.get("service", ""), a.get("when", ""), a.get("staff", ""),
                        a.get("phone", ""), a.get("notes", ""))
        if act == "free_slots":
            svc = find_service(a.get("service", "")) or {"name": "una cita de 30 min", "duration_min": 30}
            st = find_staff(a.get("staff", "")) if a.get("staff") else None
            d = parse_day(a.get("date") or a.get("when"))
            if not _hours_for(d):
                return f"El {fday(d)} el salón está cerrado. " + next_slots_text(d + timedelta(days=1), svc, st["id"] if st else None)
            sl = free_slots(d, int(svc["duration_min"]), st["id"] if st else None, limit=60)
            part = day_part(a.get("date") or a.get("when"))
            if part and sl:
                o = [x for x in sl if (x[0].hour < 14 if part in ("morning", "first") else x[0].hour >= 14)]
                sl = (o[:3] if part == "first" else o[-3:] if part == "last" else o) or sl
            sl = sl[:30]
            if not sl:
                return f"El {fday(d)} no queda ningún hueco para {svc['name']}. " + next_slots_text(d + timedelta(days=1), svc, st["id"] if st else None, near=part_near(d, part))
            return f"Huecos libres el {fday(d)} para {svc['name']}: " + ", ".join(f"{t:%H:%M}" for t, _ in sl) + "."
        if act == "cancel":
            return cancel(a.get("client", ""), a.get("when", ""), a.get("id"))
        if act == "noshow":
            return cancel(a.get("client", ""), a.get("when", ""), a.get("id"), noshow=True)
        if act == "move":
            return move(a.get("client", ""), a.get("when", ""), a.get("id"), a.get("staff", ""))
        if act == "client":
            c = find_client(a.get("client", "") or a.get("phone", ""))
            return client_card(c) if c else f"No tengo a «{a.get('client')}» como cliente."
        if act in ("add_client", "update_client"):
            fields = {k: a.get(k) for k in CLIENT_FIELDS if a.get(k) not in (None, "") and k != "name"}
            c = find_client(a.get("client", "")) if act == "update_client" else None
            if c:
                update_client(c["id"], **fields)
                return f"Ficha de {c['name']} actualizada."
            c = add_client(a.get("client", "") or "Cliente", **fields)
            return f"Cliente {c['name']} guardado."
        if act == "add_staff":
            s = add_staff(a.get("staff", ""), a.get("role", ""), a.get("commission_pct"), a.get("phone", ""))
            return f"{s['name']} añadido/a al equipo."
        if act == "set_service":
            s = set_service(a.get("service", ""), a.get("duration_min"), a.get("price"), a.get("category", ""))
            return f"Servicio {s['name']}: {s['duration_min']} min, £{s['price']:.2f}."
        if act == "services":
            return "Servicios: " + "; ".join(f"{s['name']} {s['duration_min']} min £{s['price']:.0f}"
                                             for s in q("SELECT * FROM services WHERE active=1 ORDER BY category, name"))
        if act == "add_product":
            p = add_product(a.get("product", ""), a.get("brand", ""), a.get("category", ""), a.get("qty") or 0,
                            a.get("min_stock") or 0, a.get("cost") or 0, a.get("price") or 0,
                            bool(a.get("retail")), a.get("unit") or "ud", a.get("supplier", ""), a.get("barcode", ""))
            return f"Producto {p['brand']} {p['name']} en inventario (stock {p['stock']:g}).".replace("  ", " ")
        if act in ("stock_in", "stock_use"):
            p = find_product(a.get("product", ""))
            if not p:
                return f"No encuentro «{a.get('product')}» en el inventario."
            qty = float(a.get("qty") or 1) * (1 if act == "stock_in" else -1)
            if (a.get("unit") or "").lower() in ("ml", "g", "gr", "gramos", "mililitros", "cl", "l", "litro", "litros") and float(p.get("size") or 0) > 0:
                mult = {"cl": 10, "l": 1000, "litro": 1000, "litros": 1000}.get(a["unit"].lower(), 1)
                qty = qty * mult / float(p["size"])
            p = move_stock(p, qty, "entrada" if qty > 0 else "uso")
            return f"{p['brand']} {p['name']}: ahora quedan {qty_text(p)}.".replace("  ", " ") + \
                (" ⚠ Por debajo del mínimo." if p["stock"] <= p["min_stock"] else "")
        if act == "inventory":
            if a.get("product"):
                return stock_text("all", a.get("product", ""))
            return stock_text("all") + "\n" + inventory_text("")
        if act in ("low_stock", "stock_missing"):
            _show_stock("missing")
            return stock_text("missing")
        if act == "stock_have":
            _show_stock("have")
            return stock_text("have")
        if act == "stock_left":
            return stock_text("all", a.get("product", ""))
        if act == "stock_out":
            _show_stock("out")
            return stock_text("out")
        if act == "stock_moves":
            ms = stock_moves_recent(10)
            return "Últimos movimientos: " + "; ".join(
                f"{m['ts'][:10]} {_pname(m)} {m['qty']:+g} ({m['reason']})" for m in ms) if ms else "No hay movimientos de stock."
        if act == "stock_receive":
            rows = [r for r in stock_overview() if r["status"] != "ok"]
            for r in rows:
                move_stock(r, r["need"], "pedido", "pedido recibido")
            return f"Pedido recibido: he repuesto {len(rows)} producto(s)." if rows else "No había nada pendiente de pedir."
        if act == "link_product":
            s, p = find_service(a.get("service", "")), find_product(a.get("product", ""))
            if not (s and p):
                return "No encuentro ese servicio o producto."
            link_product_to_service(s, p, float(a.get("qty") or 1))
            return f"Cada {s['name']} gastará {float(a.get('qty') or 1):g} {p['unit']} de {p['name']}."
        if act == "charge":
            return charge(a.get("client", ""), a.get("amount"), a.get("method", "efectivo"), a.get("tip") or 0,
                          a.get("product", ""), a.get("staff", ""), a.get("id"))
        if act == "report":
            return report((a.get("period") or "today").lower())
        if act == "settings":
            if a.get("salon_name"):
                set_setting("salon_name", a["salon_name"])
            if a.get("hours"):
                hrs = get_setting("hours", DEFAULT_HOURS)
                for part in str(a["hours"]).split(";"):
                    m = re.match(r"\s*(\d)\s*=\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})", part)
                    if m:
                        hrs[m.group(1)] = [m.group(2).zfill(5), m.group(3).zfill(5)]
                    m2 = re.match(r"\s*(\d)\s*=\s*(cerrado|closed)", part, re.I)
                    if m2:
                        hrs.pop(m2.group(1), None)
                set_setting("hours", hrs)
            return "Ajustes del salón guardados."
        if act == "show_stock":
            _show_stock(a.get("category") or "all")
            return "Stock en pantalla."
        if act == "open_panel":
            from actions import addons
            return "Panel del salón abierto." if addons.open_page("salon") else "No pude abrir el panel."
        return f"Acción desconocida: {act}"
    except Exception as e:
        return f"Error en la gestión del salón: {e}"


TOOL_DECLARATION = {
    "name": "salon",
    "description": (
        "Hair salon management (Lumi's business system). Use it for EVERYTHING about the salon: appointments "
        "(book, free slots, move, cancel, no-show, today's/any day's agenda), clients (card with history, allergies, "
        "colour formula, preferences, notes, birthday, consent), staff, services and prices, inventory (add products, "
        "stock in/use, low stock & order list, which products each service uses), charging (cash/card/transfer, tips, "
        "retail products) and reports (day/week/month cash, by staff with commissions, top services). "
        "For 'when' always send an exact local date and time 'YYYY-MM-DD HH:MM' (resolve 'mañana a las 5' yourself). "
        "Appointments are THE salon's agenda: «¿qué tengo hoy?», «¿hay citas?», «¿qué hay programado?» → action=today (date "
        "empty = today; the answer starts with the real current date, trust it over your own idea of the date). "
        "action: today | book | free_slots | move | edit (change an existing appointment: find it by client/when/id and "
        "send only what changes: new_when, service, staff, new_client, notes, price) | cancel | noshow | client | add_client | update_client | add_staff | "
        "set_service | services | add_product | stock_in | stock_use | inventory (summary, or one product) | "
        "report (business report; period: month|last_month|week|3m|year) | closing (end-of-day summary) | "
        "add_formula (client + formula: colour formula used today) | backup | service_products (service + product + qty + "
        "unit: what each service uses, deducted automatically when charged) | "
        "stock_have (what we have) | stock_missing / low_stock (what's missing + order list) | stock_out (sold out) | "
        "stock_left (how much is left of 'product' and how long it lasts) | stock_moves | stock_receive (order arrived: "
        "refill everything missing) | show_stock | link_product | charge | "
        "report | week_report (day-by-day summary of this week) | settings | open_panel."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "See the list in the description"},
            "client": {"type": "STRING", "description": "Client name (or part of it)"},
            "phone": {"type": "STRING", "description": "Client or staff phone"},
            "service": {"type": "STRING", "description": "Service name, e.g. corte mujer, tinte, mechas"},
            "staff": {"type": "STRING", "description": "Hairdresser / staff name"},
            "when": {"type": "STRING", "description": "Day and time as the person said them ('jueves a las 5', 'domingo 13 a las 10', 'mañana 10:30') or YYYY-MM-DD HH:MM"},
            "new_when": {"type": "STRING", "description": "For edit/move: the new date and time YYYY-MM-DD HH:MM"},
            "new_client": {"type": "STRING", "description": "For edit: the new client name if it changes"},
            "formula": {"type": "STRING", "description": "Colour formula, e.g. 'Majirel 7.1 30 g + 20 vol 45 ml, 35 min'"},
            "period": {"type": "STRING", "description": "Report period: month, last_month, week, 3m, year"},
            "date": {"type": "STRING", "description": "Day YYYY-MM-DD (or hoy / mañana) for agenda and free slots"},
            "id": {"type": "INTEGER", "description": "Appointment id if known"},
            "notes": {"type": "STRING", "description": "Notes for the appointment or client"},
            "allergies": {"type": "STRING", "description": "Client allergies"},
            "color_formula": {"type": "STRING", "description": "Client colour formula (e.g. 7.1 + 6% 1:1.5)"},
            "preferences": {"type": "STRING", "description": "Client preferences"},
            "birthday": {"type": "STRING", "description": "Client birthday YYYY-MM-DD"},
            "email": {"type": "STRING", "description": "Client email"},
            "consent_photos": {"type": "INTEGER", "description": "1 if the client agreed to photos"},
            "consent_marketing": {"type": "INTEGER", "description": "1 if the client agreed to receive messages"},
            "role": {"type": "STRING", "description": "Staff role"},
            "commission_pct": {"type": "NUMBER", "description": "Staff commission %"},
            "duration_min": {"type": "INTEGER", "description": "Service duration in minutes"},
            "price": {"type": "NUMBER", "description": "Price (service or product sale price)"},
            "category": {"type": "STRING", "description": "Category"},
            "product": {"type": "STRING", "description": "Product name (with brand if known); several separated by commas when charging"},
            "brand": {"type": "STRING", "description": "Product brand"},
            "qty": {"type": "NUMBER", "description": "Quantity"},
            "unit": {"type": "STRING", "description": "Unit: ud, ml, g, tubo..."},
            "min_stock": {"type": "NUMBER", "description": "Minimum stock before ordering"},
            "cost": {"type": "NUMBER", "description": "Product cost price"},
            "retail": {"type": "BOOLEAN", "description": "True if the product is sold to clients"},
            "supplier": {"type": "STRING", "description": "Supplier name"},
            "barcode": {"type": "STRING", "description": "Product barcode"},
            "amount": {"type": "NUMBER", "description": "Amount to charge (if different from the service price)"},
            "method": {"type": "STRING", "description": "efectivo | tarjeta | transferencia (or another method the salon set up)"},
            "tip": {"type": "NUMBER", "description": "Tip"},
            "period": {"type": "STRING", "description": "today | yesterday | week | month"},
            "salon_name": {"type": "STRING", "description": "Salon name (settings)"},
            "hours": {"type": "STRING", "description": "Opening hours, e.g. '0=09:30-20:00;5=09:00-14:00;6=cerrado' (0=Monday)"},
        },
        "required": ["action"],
    },
}
