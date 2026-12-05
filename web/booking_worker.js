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
  }
};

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
function money(v){return D.currency+(+v).toFixed(+v%1?2:0)}
function drawSvcs(){const q=norm($("q").value);let last="",h="";
 for(const s of D.services.filter(s=>!q||norm(s.name+" "+s.cat).includes(q))){if(s.cat!==last){last=s.cat;h+='<div class="cat">'+esc(s.cat||"Servicios")+'</div>'}
  h+='<div class="svc'+(svc&&svc.id===s.id?" sel":"")+'" data-id="'+s.id+'"><div>'+esc(s.name)+'<br><small>'+s.min+' min</small></div><div class="pr">'+(s.price?money(s.price):"")+'</div></div>'}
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
