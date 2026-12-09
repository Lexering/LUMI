// Lumi · página de reservas online (Cloudflare Worker, plan gratis)
// Lumi (en el salón) sube aquí los huecos libres y recoge las reservas nuevas.
// KV «BOOK»: data (salón, servicios, huecos), queue (reservas pendientes), res:<id> (resultado)
// Secreto «ADMIN_KEY»: solo Lumi puede sincronizar.

const J = (o, s = 200) => new Response(JSON.stringify(o), { status: s, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const toMin = t => +t.slice(0, 2) * 60 + +t.slice(3, 5);

async function getData(env) { return (await env.BOOK.get("data", "json")) || null; }
async function getQueue(env) { return (await env.BOOK.get("queue", "json")) || []; }

export default {
  async fetch(req, env) {
    const url = new URL(req.url), p = url.pathname;
    try {
      // ── admin (Lumi) ──
      if (p.startsWith("/api/admin/")) {
        if (req.headers.get("x-admin-key") !== env.ADMIN_KEY) return J({ ok: false }, 403);
        if (p === "/api/admin/sync" && req.method === "POST") {
          const d = await req.json(); d.synced = Date.now();
          await env.BOOK.put("data", JSON.stringify(d));
          return J({ ok: true });
        }
        if (p === "/api/admin/pending") return J({ ok: true, items: await getQueue(env) });
        if (p === "/api/admin/ack" && req.method === "POST") {
          const { results = [] } = await req.json();
          const done = new Set(results.map(r => r.id));
          for (const r of results) await env.BOOK.put("res:" + r.id, JSON.stringify(r), { expirationTtl: 7 * 86400 });
          const q = (await getQueue(env)).filter(x => !done.has(x.id));
          await env.BOOK.put("queue", JSON.stringify(q));
          return J({ ok: true, left: q.length });
        }
        return J({ ok: false }, 404);
      }
      // ── public ──
      if (p === "/api/data") {
        const d = await getData(env);
        if (!d) return J({ ok: false, msg: "La agenda todavía no está publicada." }, 503);
        if (d.paused) return J({ ok: false, msg: "Las reservas online están pausadas. Llame al salón, por favor." + (d.salon?.phone ? " Tel. " + d.salon.phone : "") }, 503);
        const { slots, ...pub } = d;
        return J({ ok: true, ...pub, days: Object.keys(slots || {}).filter(k => Object.values(slots[k]).some(a => a.length)) });
      }
      if (p === "/api/slots") {
        const d = await getData(env), day = url.searchParams.get("day") || "", min = url.searchParams.get("min") || "";
        const pend = (await getQueue(env)).filter(x => x.date === day);
        let list = ((d?.slots || {})[day] || {})[min] || [];
        // hide the times somebody has just requested (Lumi confirms them in a minute)
        list = list.filter(t => !pend.some(x => toMin(t) < toMin(x.time) + x.min && toMin(x.time) < toMin(t) + +min));
        return J({ ok: true, times: list });
      }
      if (p === "/api/book" && req.method === "POST") {
        const b = await req.json();
        if (b.website) return J({ ok: true, id: "x" });                      // bots fill hidden fields
        const d = await getData(env); if (!d) return J({ ok: false, msg: "Ahora mismo no se puede reservar." }, 503);
        const svc = (d.services || []).find(s => s.id == b.service);
        const name = String(b.name || "").trim().slice(0, 60), phone = String(b.phone || "").replace(/[^\d+ ]/g, "").trim().slice(0, 20);
        if (!svc || !name || phone.replace(/\D/g, "").length < 7 || !b.consent) return J({ ok: false, msg: "Rellene el servicio, su nombre, un teléfono válido y acepte la política." }, 400);
        const times = ((d.slots || {})[b.date] || {})[String(svc.min)] || [];
        if (!times.includes(b.time)) return J({ ok: false, msg: "Esa hora ya no está libre. Elija otra, por favor." }, 409);
        const q = await getQueue(env);
        if (q.filter(x => x.phone === phone).length >= 3) return J({ ok: false, msg: "Ya tiene reservas pendientes de confirmar." }, 429);
        if (q.some(x => x.date === b.date && toMin(b.time) < toMin(x.time) + x.min && toMin(x.time) < toMin(b.time) + svc.min && (d.staff_count || 1) <= 1))
          return J({ ok: false, msg: "Alguien acaba de pedir esa hora. Elija otra, por favor." }, 409);
        const id = Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
        q.push({ id, service: svc.id, service_name: svc.name, min: svc.min, date: b.date, time: b.time, name, phone,
                 email: String(b.email || "").slice(0, 80), notes: String(b.notes || "").slice(0, 300), staff: b.staff || "", ts: Date.now() });
        await env.BOOK.put("queue", JSON.stringify(q.slice(-200)));
        return J({ ok: true, id });
      }
      if (p === "/api/status") {
        const r = await env.BOOK.get("res:" + (url.searchParams.get("id") || ""), "json");
        return J({ ok: true, ...(r || { status: "pending" }) });
      }
      if (p === "/" || p === "/index.html") {
        const d = await getData(env);
        return new Response(PAGE.replaceAll("{{NAME}}", esc(d?.salon?.name || "Reservas")), { headers: { "content-type": "text/html; charset=utf-8" } });
      }
      return new Response("No encontrado", { status: 404 });
    } catch (e) {
      return J({ ok: false, msg: "Error: " + e.message }, 500);
    }
  },

  // Every minute: if the salon's Mac has been silent for a while, Lumi answers Telegram from here
  async scheduled(event, env, ctx) {
    ctx.waitUntil(cloudTelegram(env).catch(e => console.log("tg cloud: " + (e && e.message))));
  }
};

// ═══════════════════ Lumi en la nube (Telegram con el Mac apagado) ═══════════════════
// KV: tg_snap (lo que Lumi sube cada 5 min: agenda, huecos, textos de caja/stock), tg_state (offset, modo),
//     tg_notes (recados para cuando vuelva el Mac). Secretos: TG_TOKEN, TG_CHAT, GEMINI_KEY.
const MAC_SILENT_MS = 11 * 60 * 1000;
const TZ = "Europe/London";
const DIAS = ["domingo", "lunes", "martes", "miércoles", "jueves", "viernes", "sábado"];

function nowLocal() {
  const f = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
  const o = Object.fromEntries(f.formatToParts(new Date()).map(x => [x.type, x.value]));
  return { date: `${o.year}-${o.month}-${o.day}`, time: `${o.hour === "24" ? "00" : o.hour}:${o.minute}` };
}
function addDays(iso, n) { const d = new Date(iso + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
function fday(iso) { const d = new Date(iso + "T12:00:00Z"); return `${DIAS[d.getUTCDay()]} ${d.getUTCDate()}/${d.getUTCMonth() + 1}`; }
function stamp(ts) {
  return new Intl.DateTimeFormat("es-ES", { timeZone: TZ, day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(ts));
}

async function tg(env, method, params) {
  const r = await fetch(`https://api.telegram.org/bot${env.TG_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(params || {}) });
  return r.json();
}
async function say(env, text) {
  for (let i = 0; i < Math.max(text.length, 1); i += 4000)
    await tg(env, "sendMessage", { chat_id: env.TG_CHAT, text: "☁️ " + text.slice(i, i + 4000) });
}

async function cloudTelegram(env) {
  if (!env.TG_TOKEN || !env.TG_CHAT) return;
  const snap = await env.BOOK.get("tg_snap", "json");
  // No data from the Mac yet, or it reported in the last ~10 min → the Mac answers; never read its messages
  if (!snap || Date.now() - (snap.ts || 0) < MAC_SILENT_MS) return;
  const st = (await env.BOOK.get("tg_state", "json")) || {};
  const r = await tg(env, "getUpdates", { offset: st.offset || undefined, timeout: 0, limit: 20, allowed_updates: ["message"] });
  if (!r.ok) return;                                                        // 409 = the Mac is reading: leave it
  const ups = r.result || [];
  if (!ups.length) return;
  let offset = st.offset || 0, handled = st.mode === "cloud" ? (st.handled || 0) : 0;
  const fresh = st.mode !== "cloud";
  if (fresh)
    await say(env, "El ordenador de Lumi está apagado o sin internet. Le contesto yo desde la nube" +
      (snap ? ` con los datos de las ${stamp(snap.ts)}.` : ".") + " Puedo ver la agenda, los huecos y apuntar citas; lo demás lo dejo anotado para cuando Lumi vuelva.");
  for (const u of ups) {
    offset = u.update_id + 1;
    const m = u.message;
    if (!m || String(m.chat?.id) !== String(env.TG_CHAT)) continue;        // only the salon's own account
    try { await handle(env, m, snap); handled++; }
    catch (e) { await say(env, "No he podido responder a eso ahora mismo. Inténtelo de nuevo en un minuto."); }
  }
  await tg(env, "getUpdates", { offset, timeout: 0, limit: 1 });            // confirm: the Mac won't answer them again
  await env.BOOK.put("tg_state", JSON.stringify({ mode: "cloud", since: st.since && !fresh ? st.since : Date.now(), offset, handled }));
}

// appointments the Mac uploaded + the ones booked from here that the Mac hasn't taken yet
async function apptsOn(env, snap, day) {
  const a = (snap?.appts || []).filter(x => x.d === day).map(x => ({ ...x }));
  for (const q of await getQueue(env))
    if (q.date === day) a.push({ d: q.date, t: q.time, client: q.name, service: q.service_name, staff: q.staff || "", pending: true });
  return a.sort((x, y) => x.t.localeCompare(y.t));
}
function apptLine(x) { return `• ${x.t} ${x.client || "¿?"} · ${x.service || ""}${x.staff ? " · " + x.staff : ""}${x.pending ? " (pendiente de pasar a la agenda)" : ""}`; }
async function agendaText(env, snap, day) {
  const a = await apptsOn(env, snap, day);
  return a.length ? `${a.length} cita(s) el ${fday(day)}:\n${a.map(apptLine).join("\n")}` : `No hay citas el ${fday(day)}.`;
}
function freeTimes(snap, day, min) {
  const s = (snap?.slots || {})[day] || {};
  const k = s[String(min)] ? String(min) : Object.keys(s).sort((a, b) => a - b)[0];
  return k ? s[k] || [] : [];
}
async function freeNow(env, snap, day, min) {
  const pend = (await getQueue(env)).filter(x => x.date === day);
  const now = nowLocal();
  return freeTimes(snap, day, min).filter(t => (day !== now.date || t > now.time) &&
    !pend.some(x => toMin(t) < toMin(x.time) + x.min && toMin(x.time) < toMin(t) + +min));
}
function old(snap, key, label) {
  const t = snap?.texts?.[key];
  return t ? `${t}\n\n(${label} de las ${stamp(snap.ts)}, la última vez que el ordenador de Lumi estuvo encendido)` :
             "No tengo ese dato aquí en la nube. Se lo doy en cuanto el ordenador de Lumi esté encendido.";
}

async function handle(env, m, snap) {
  let text = (m.text || m.caption || "").trim();
  const today = nowLocal().date;
  if (text.startsWith("/")) {
    const cmd = text.split(/\s/)[0].split("@")[0].toLowerCase().replace("ñ", "n"), arg = text.split(/\s+/).slice(1).join(" ");
    const out = {
      "/hoy": () => agendaText(env, snap, today), "/manana": () => agendaText(env, snap, addDays(today, 1)),
      "/semana": async () => { const r = []; for (let i = 0; i < 7; i++) { const a = await apptsOn(env, snap, addDays(today, i)); if (a.length) r.push(`${fday(addDays(today, i))}:\n${a.map(apptLine).join("\n")}`); } return r.length ? "📅 Próximas citas:\n\n" + r.join("\n\n") : "📅 No hay citas en los próximos 7 días."; },
      "/huecos": async () => { const t = await freeNow(env, snap, today, 30); return t.length ? `🕐 Huecos libres hoy: ${t.join(", ")}` : "🕐 Hoy ya no quedan huecos libres."; },
      "/caja": () => old(snap, "caja", "Datos"), "/cierre": () => old(snap, "cierre", "Datos"), "/resumen": () => old(snap, "resumen", "Datos"),
      "/informe": () => old(snap, "informe", "Datos"), "/stock": () => old(snap, "stock", "Inventario"), "/falta": () => old(snap, "falta", "Inventario"),
      "/estado": () => "⚠️ El ordenador de Lumi está apagado o sin internet" + (snap ? ` desde las ${stamp(snap.ts)} más o menos.` : ".") + " Le contesto yo desde la nube.",
      "/start": () => HELP_CLOUD, "/ayuda": () => HELP_CLOUD, "/help": () => HELP_CLOUD,
    }[cmd];
    await say(env, out ? await out() : "Eso solo lo puedo hacer con el ordenador de Lumi encendido. Escríbamelo con palabras y se lo dejo anotado.");
    return;
  }
  // voice note → Gemini listens to it directly
  let audio = null;
  const v = m.voice || m.audio;
  if (v) {
    if ((v.duration || 0) > 120) { await say(env, "El audio es muy largo. Mándeme uno de menos de 2 minutos, por favor."); return; }
    const f = await tg(env, "getFile", { file_id: v.file_id });
    if (f.ok) {
      const buf = new Uint8Array(await (await fetch(`https://api.telegram.org/file/bot${env.TG_TOKEN}/${f.result.file_path}`)).arrayBuffer());
      let bin = ""; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
      audio = { mime: v.mime_type || "audio/ogg", data: btoa(bin) };
    }
  }
  if (!text && !audio) { await say(env, "Desde la nube solo puedo leer textos y audios. Las fotos y documentos, cuando el ordenador de Lumi esté encendido."); return; }
  if (!env.GEMINI_KEY) { await say(env, "Desde la nube solo entiendo los comandos (/hoy, /manana, /semana, /huecos…). " + HELP_CLOUD); return; }
  const ans = await ask(env, snap, text, audio);
  if (ans.heard) await say(env, `🎙 «${ans.heard}»`);
  let reply = ans.reply || "Perdone, no le he entendido.";
  if (ans.book && ans.book.service_id) {
    const res = await cloudBook(env, snap, ans.book);
    reply = res.ok ? `✅ Apuntado: ${ans.book.client} · ${res.svc} · ${fday(ans.book.date)} a las ${ans.book.time}. Lo paso a la agenda en cuanto el ordenador de Lumi se encienda.` :
                     `${res.msg}${res.alt?.length ? " Huecos libres ese día: " + res.alt.slice(0, 8).join(", ") + "." : ""}`;
  }
  if (ans.note) {
    const notes = (await env.BOOK.get("tg_notes", "json")) || [];
    notes.push({ ts: Date.now(), text: String(ans.note).slice(0, 500) });
    await env.BOOK.put("tg_notes", JSON.stringify(notes.slice(-50)));
    if (!/anot/i.test(reply)) reply += "\n📝 Se lo dejo anotado para cuando Lumi vuelva.";
  }
  await say(env, reply);
}

async function cloudBook(env, snap, b) {
  const svc = (snap?.services || []).find(s => String(s.id) === String(b.service_id));
  if (!svc) return { ok: false, msg: "No encuentro ese servicio." };
  if (!/^\d{4}-\d{2}-\d{2}$/.test(b.date || "") || !/^\d{2}:\d{2}$/.test(b.time || "")) return { ok: false, msg: "Dígame el día y la hora de la cita." };
  const free = await freeNow(env, snap, b.date, svc.min);
  if (!free.includes(b.time)) return { ok: false, msg: `Las ${b.time} del ${fday(b.date)} no están libres para ${svc.name}.`, alt: free };
  const q = await getQueue(env);
  q.push({ id: Date.now().toString(36) + Math.random().toString(36).slice(2, 7), service: svc.id, service_name: svc.name, min: svc.min,
           date: b.date, time: b.time, name: String(b.client || "").slice(0, 60) || "Clienta", phone: String(b.phone || "").replace(/[^\d+ ]/g, "").slice(0, 20),
           email: "", notes: "📱 Apuntada por Telegram (Lumi en la nube)" + (b.notes ? ". " + String(b.notes).slice(0, 200) : ""), staff: "", source: "telegram", ts: Date.now() });
  await env.BOOK.put("queue", JSON.stringify(q.slice(-200)));
  return { ok: true, svc: svc.name };
}

async function ask(env, snap, text, audio) {
  const now = nowLocal();
  const days = [];
  for (let i = 0; i < 14; i++) {
    const d = addDays(now.date, i), a = await apptsOn(env, snap, d);
    const fr = await freeNow(env, snap, d, 30);
    days.push(`${d} (${fday(d)}): citas ${a.length ? a.map(x => `${x.t} ${x.client || "¿?"} ${x.service || ""}${x.staff ? " con " + x.staff : ""}`).join("; ") : "ninguna"}` +
              ` | huecos de 30 min: ${fr.length ? fr.join(" ") : "ninguno o cerrado"}`);
  }
  const notes = (await env.BOOK.get("tg_notes", "json")) || [];
  const sys = `Eres Lumi, la asistente del salón de peluquería. Hablas con Mirta (la dueña) por Telegram, en español, de usted, tono profesional y breve.
AHORA el ordenador del salón está apagado: respondes desde la nube con los datos de las ${snap ? stamp(snap.ts) : "(sin datos)"}.
Hoy es ${fday(now.date)} (${now.date}) y son las ${now.time} (hora de Reino Unido). Dinero en libras (£).
Puedes: consultar agenda y huecos, apuntar citas nuevas (si el hueco está libre), y anotar recados para cuando Lumi vuelva (cancelar o cambiar citas, cobros, avisos, cualquier otra cosa que no puedas hacer aquí).
No puedes cobrar, cancelar, mover citas ni ver fichas de clientas: en esos casos anótalo como recado y díselo.
No inventes datos que no estén abajo.

SERVICIOS (id · nombre · minutos): ${(snap?.services || []).map(s => `${s.id} · ${s.name} · ${s.min}`).join(" | ") || "desconocidos"}
AGENDA Y HUECOS (próximos 14 días):
${days.join("\n")}
CAJA (de esa hora): ${snap?.texts?.caja || "sin datos"}
STOCK QUE FALTA: ${snap?.texts?.falta || "sin datos"}
RECADOS YA ANOTADOS: ${notes.map(n => n.text).join(" | ") || "ninguno"}

Responde SOLO con JSON: {"heard": "lo que dijo el audio, o vacío si fue texto", "reply": "tu respuesta",
"book": null o {"client": "nombre", "phone": "si lo dijo", "service_id": id, "date": "AAAA-MM-DD", "time": "HH:MM", "notes": ""},
"note": null o "recado a anotar para Lumi"}.
Solo rellena "book" si Mirta pide claramente apuntar una cita con día, hora y servicio; si falta algo, pregúntalo en "reply".`;
  const parts = [];
  if (audio) parts.push({ inline_data: { mime_type: audio.mime, data: audio.data } }, { text: "Mensaje de voz de Mirta (arriba)." + (text ? " Texto: " + text : "") });
  else parts.push({ text });
  for (const model of ["gemini-2.5-flash", "gemini-flash-latest"]) {
    const r = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`, {
      method: "POST", headers: { "content-type": "application/json", "x-goog-api-key": env.GEMINI_KEY },
      body: JSON.stringify({ system_instruction: { parts: [{ text: sys }] }, contents: [{ role: "user", parts }],
                             generationConfig: { responseMimeType: "application/json", temperature: 0.3, thinkingConfig: { thinkingBudget: 0 } } }) });
    if (!r.ok) continue;
    const d = await r.json();
    const raw = (d.candidates?.[0]?.content?.parts || []).map(p => p.text || "").join("");
    try { return JSON.parse(raw.replace(/^```(json)?|```$/g, "").trim()); } catch { if (raw) return { reply: raw }; }
  }
  return { reply: "Ahora mismo no puedo pensar la respuesta (Google no responde). Pruebe con /hoy, /manana, /semana o /huecos." };
}

const HELP_CLOUD = "Ahora le contesto desde la nube porque el ordenador de Lumi está apagado.\n\n" +
  "Puede escribirme o mandarme un audio: «¿qué citas hay mañana?», «apunta a Ana el jueves a las 10 para un corte», «recuérdame llamar al proveedor».\n\n" +
  "/hoy · /manana · /semana · /huecos – agenda al día\n/caja · /cierre · /resumen · /informe · /stock · /falta – datos de la última vez que Lumi estuvo encendida\n" +
  "/estado – ¿está Lumi encendida?";

const PAGE = `<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{NAME}} · Reservar cita</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:wght@500;600&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root{--bg:#12160d;--card:#1b2114;--line:rgba(201,192,143,.18);--rose:#c9c08f;--gold:#d8b46a;--cream:#f2efe0;--text:#d7d6c4;--dim:#9a9c84;--ok:#9fbf86;--red:#ff9a9a;
--serif:"Cormorant Garamond",Georgia,serif;--sans:Inter,system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 50% -10%,#232b18,transparent),var(--bg);color:var(--text);font:16px/1.5 var(--sans);min-height:100vh}
main{max-width:640px;margin:0 auto;padding:28px 16px 60px}h1{font:600 40px/1.1 var(--serif);color:var(--cream);margin:0 0 4px;text-align:center}
.sub{text-align:center;color:var(--dim);margin-bottom:24px;font-size:14px}.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:18px;margin-bottom:14px}
.step{font-size:11px;letter-spacing:.18em;text-transform:uppercase;color:var(--dim);margin-bottom:10px;display:flex;gap:8px;align-items:center}
.step b{display:inline-grid;place-items:center;width:22px;height:22px;border-radius:50%;background:var(--rose);color:#1b2012;font-size:12px;letter-spacing:0}
input,select,textarea{width:100%;background:rgba(0,0,0,.28);border:1px solid var(--line);color:var(--cream);border-radius:12px;padding:12px 14px;font:inherit}
input:focus,select:focus,textarea:focus{outline:2px solid rgba(201,192,143,.45);outline-offset:1px}
label{display:block;font-size:13px;color:var(--dim);margin:12px 0 6px}
.svc{display:flex;justify-content:space-between;gap:10px;padding:12px;border-radius:12px;border:1px solid transparent;cursor:pointer}
.svc:hover{background:rgba(255,255,255,.03)}.svc.sel{border-color:var(--rose);background:rgba(201,192,143,.1)}.svc small{color:var(--dim)}
.svc .pr{color:var(--cream);white-space:nowrap}.cat{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--gold);margin:12px 0 4px 12px}
.list{max-height:330px;overflow:auto;margin-top:10px}
.days{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px}.day{flex:0 0 64px;text-align:center;border:1px solid var(--line);border-radius:12px;padding:8px 4px;cursor:pointer;background:transparent;color:var(--text);font:inherit}
.day b{display:block;font:600 22px var(--serif);color:var(--cream)}.day small{font-size:11px;color:var(--dim);text-transform:capitalize}
.day:disabled{opacity:.3;cursor:default}.day.sel{background:var(--rose);border-color:var(--rose)}.day.sel b,.day.sel small{color:#1b2012}
.times{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}.t{border:1px solid var(--line);background:transparent;color:var(--cream);border-radius:99px;padding:8px 14px;font:inherit;cursor:pointer}
.t.sel{background:var(--rose);color:#1b2012;border-color:var(--rose)}
.row{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media(max-width:520px){.row{grid-template-columns:1fr}}
.btn{width:100%;margin-top:16px;background:var(--rose);color:#1b2012;border:0;border-radius:14px;padding:14px;font:600 16px var(--sans);cursor:pointer}.btn:disabled{opacity:.5}
.chk{display:flex;gap:10px;align-items:flex-start;margin-top:14px;font-size:13.5px;color:var(--text)}.chk input{width:auto;margin-top:3px}
.err{color:var(--red);margin-top:10px;font-size:14px}.empty{color:var(--dim);font-size:14px}
.done{text-align:center;padding:34px 18px}.done h2{font:600 30px var(--serif);color:var(--cream);margin:10px 0}.big{font-size:44px}
.hp{position:absolute;left:-9999px}
</style></head><body><main>
<h1>{{NAME}}</h1><div class="sub" id="info"></div>
<div id="app">
<div class="card"><div class="step"><b>1</b>Servicio</div><input id="q" placeholder="Buscar: corte, mechas, tinte…" aria-label="Buscar servicio"><div class="list" id="svcs"></div></div>
<div class="card"><div class="step"><b>2</b>Día y hora</div><div class="days" id="days"></div><div class="times" id="times"><span class="empty">Elija primero un servicio.</span></div></div>
<div class="card"><div class="step"><b>3</b>Sus datos</div>
<form id="f" autocomplete="on"><div class="row"><div><label for="n">Nombre</label><input id="n" name="name" required autocomplete="name"></div>
<div><label for="ph">Teléfono</label><input id="ph" name="tel" required inputmode="tel" autocomplete="tel"></div></div>
<label for="em">Email (opcional)</label><input id="em" type="email" autocomplete="email">
<label for="no">Algo que debamos saber (opcional)</label><textarea id="no" rows="2" placeholder="Alergias, largo del pelo, referencia…"></textarea>
<input class="hp" id="website" tabindex="-1" autocomplete="off" aria-hidden="true">
<label class="chk"><input type="checkbox" id="ok" required> Acepto que el salón guarde mis datos para gestionar la cita.</label>
<button class="btn" id="go" type="submit" disabled>Reservar</button><div class="err" id="err"></div></form></div>
</div></main>
<script>
const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const norm=s=>(s||"").normalize("NFD").replace(/[\\u0300-\\u036f]/g,"").toLowerCase();
let D=null,svc=null,day="",time="";
const W=["dom","lun","mar","mié","jue","vie","sáb"];
(async()=>{const r=await fetch("/api/data");D=await r.json();if(!D.ok){$("app").innerHTML='<div class="card empty">'+esc(D.msg)+'</div>';return}
 $("info").textContent=[D.salon.address,D.salon.phone].filter(Boolean).join(" · ");drawSvcs();drawDays()})();
$("q").oninput=drawSvcs;
function drawSvcs(){const q=norm($("q").value);let last="",h="";
 for(const s of D.services.filter(s=>!q||norm(s.name+" "+s.cat).includes(q))){if(s.cat!==last){last=s.cat;h+='<div class="cat">'+esc(s.cat||"Servicios")+'</div>'}
  h+='<div class="svc'+(svc&&svc.id===s.id?" sel":"")+'" data-id="'+s.id+'"><div>'+esc(s.name)+'<br><small>'+s.min+' min</small></div></div>'}
 $("svcs").innerHTML=h||'<div class="empty">No hay servicios con ese nombre.</div>';
 $("svcs").querySelectorAll(".svc").forEach(e=>e.onclick=()=>{svc=D.services.find(s=>s.id==e.dataset.id);drawSvcs();time="";loadTimes();check()})}
function drawDays(){$("days").innerHTML=D.days.slice(0,30).map(d=>{const x=new Date(d+"T12:00");return '<button type="button" class="day'+(d===day?" sel":"")+'" data-d="'+d+'"><small>'+W[x.getDay()]+'</small><b>'+x.getDate()+'</b><small>'+x.toLocaleDateString("es",{month:"short"})+'</small></button>'}).join("")||'<span class="empty">No hay días disponibles.</span>';
 $("days").querySelectorAll(".day").forEach(b=>b.onclick=()=>{day=b.dataset.d;time="";drawDays();loadTimes();check()});if(!day&&D.days[0]){day=D.days[0];drawDays()}}
async function loadTimes(){if(!svc){return}if(!day){$("times").innerHTML='<span class="empty">Elija un día.</span>';return}
 $("times").innerHTML='<span class="empty">Buscando huecos…</span>';const r=await (await fetch("/api/slots?day="+day+"&min="+svc.min)).json();
 $("times").innerHTML=r.times.length?r.times.map(t=>'<button type="button" class="t'+(t===time?" sel":"")+'">'+t+'</button>').join(""):'<span class="empty">Ese día no quedan huecos para este servicio. Pruebe otro día.</span>';
 $("times").querySelectorAll(".t").forEach(b=>b.onclick=()=>{time=b.textContent;$("times").querySelectorAll(".t").forEach(x=>x.classList.toggle("sel",x===b));check()})}
function check(){$("go").disabled=!(svc&&day&&time)}
$("f").onsubmit=async e=>{e.preventDefault();$("err").textContent="";$("go").disabled=true;
 const r=await (await fetch("/api/book",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({service:svc.id,date:day,time,name:$("n").value,phone:$("ph").value,email:$("em").value,notes:$("no").value,consent:$("ok").checked,website:$("website").value})})).json();
 if(!r.ok){$("err").textContent=r.msg||"No se pudo reservar.";$("go").disabled=false;loadTimes();return}
 const x=new Date(day+"T12:00");const when=x.toLocaleDateString("es",{weekday:"long",day:"numeric",month:"long"})+" a las "+time;
 $("app").innerHTML='<div class="card done"><div class="big">⏳</div><h2>Reserva recibida</h2><p>'+esc(svc.name)+'<br><b>'+esc(when)+'</b></p><p class="empty" id="st">Confirmando con el salón…</p></div>';
 for(let i=0;i<40;i++){await new Promise(z=>setTimeout(z,6000));const s=await (await fetch("/api/status?id="+r.id)).json();
  if(s.status==="ok"){document.querySelector(".big").textContent="✅";document.querySelector(".done h2").textContent="¡Cita confirmada!";$("st").textContent="Le esperamos. Si no puede venir, llame al salón"+(D.salon.phone?" ("+D.salon.phone+")":"")+".";return}
  if(s.status==="error"){document.querySelector(".big").textContent="⚠️";document.querySelector(".done h2").textContent="No se pudo confirmar";$("st").textContent=s.msg||"Esa hora se ha ocupado. Vuelva a intentarlo con otra hora.";return}}
 $("st").textContent="La recibiremos en cuanto el salón abra la agenda. Si no recibe confirmación, llame al salón."};
</script></body></html>`;
