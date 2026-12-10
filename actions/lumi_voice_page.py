"""Interfaz móvil de Lumi Voice, estilo llamada de agente de voz."""

VOICE_PAGE = r"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#09090b">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Lumi">
<title>Lumi</title>
<style>
  *{box-sizing:border-box}html,body{margin:0;min-height:100%}
  body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#fafafa;
    background:radial-gradient(circle at 50% 28%,#27272a 0,#09090b 58%)}
  main{min-height:100svh;max-width:680px;margin:auto;padding:22px 18px 28px;display:flex;flex-direction:column}
  header{display:flex;justify-content:space-between;align-items:center;color:#d4d4d8}
  .brand{font-weight:800;letter-spacing:-.02em}.dot{width:9px;height:9px;border-radius:50%;background:#f59e0b;
    display:inline-block;margin-right:7px}.dot.on{background:#22c55e}.dot.off{background:#ef4444}
  .stage{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:28px 0}
  .orb-wrap{position:relative;width:230px;height:230px;display:grid;place-items:center}
  .ring{position:absolute;inset:0;border-radius:50%;border:1px solid rgba(255,255,255,.14);
    animation:breathe 3.2s ease-in-out infinite}
  .ring:nth-child(2){inset:24px;animation-delay:.45s}.ring:nth-child(3){inset:48px;animation-delay:.9s}
  @keyframes breathe{50%{transform:scale(1.045);opacity:.55}}
  #orb{width:142px;height:142px;border-radius:50%;border:0;cursor:pointer;color:#fff;font-size:15px;font-weight:800;
    background:radial-gradient(circle at 32% 25%,#fff 0,#c4b5fd 18%,#7c3aed 48%,#1e1b4b 100%);
    box-shadow:0 24px 70px rgba(124,58,237,.55),inset -18px -22px 42px rgba(0,0,0,.35);
    transition:transform .2s,filter .2s}
  #orb:active{transform:scale(.97)}body.listening #orb{filter:saturate(1.5);animation:pulse 1s infinite}
  body.thinking #orb{animation:spinGlow 1.4s linear infinite}body.speaking #orb{animation:pulse .65s infinite}
  @keyframes pulse{50%{transform:scale(1.07)}}@keyframes spinGlow{50%{filter:brightness(1.35)}}
  h1{font-size:34px;margin:24px 0 6px;letter-spacing:-.04em}#status{color:#d4d4d8;min-height:24px;margin:0}
  #transcript{width:100%;max-height:31svh;overflow:auto;text-align:left;margin-top:22px;padding:4px}
  .msg{padding:11px 14px;border-radius:18px;margin:8px 0;line-height:1.42;white-space:pre-wrap}
  .user{background:#27272a;margin-left:48px}.lumi{background:rgba(124,58,237,.24);margin-right:48px}
  .controls{display:flex;justify-content:center;gap:16px;margin:18px 0}
  .control{width:62px;height:62px;border-radius:50%;border:1px solid rgba(255,255,255,.18);
    background:rgba(255,255,255,.1);color:#fff;font-size:25px;cursor:pointer}
  .control.end{background:#dc2626}.control.active{background:#fafafa;color:#09090b}
  .composer{display:flex;gap:10px;background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.14);
    border-radius:999px;padding:7px}.composer input{flex:1;min-width:0;border:0;background:transparent;color:#fff;
    padding:10px 14px;font-size:16px;outline:none}.composer button{border:0;border-radius:999px;background:#fafafa;
    color:#09090b;font-weight:800;padding:0 20px;cursor:pointer}
  .card{background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.15);border-radius:24px;padding:20px;margin:auto 0}
  .card input{width:100%;border:0;border-radius:14px;padding:14px;font-size:16px;background:rgba(0,0,0,.35);color:#fff}
  .primary{width:100%;border:0;border-radius:999px;padding:14px;margin-top:12px;background:#fafafa;color:#09090b;
    font-size:16px;font-weight:850;cursor:pointer}.small{color:#a1a1aa;font-size:13px;line-height:1.45}
  .hidden{display:none!important}
</style>
</head>
<body><main>
  <header><div class="brand">Lumi</div><div><span id="dot" class="dot"></span><span id="online">Comprobando…</span></div></header>

  <section id="setup" class="card hidden">
    <h1>Conectar con Lumi</h1>
    <p class="small">Pega el token del puente una sola vez. Se guarda únicamente en este móvil.</p>
    <input id="token" type="password" autocomplete="off" placeholder="Token del puente">
    <button id="saveToken" class="primary">Entrar</button>
  </section>

  <section id="app" class="hidden" style="display:flex;flex-direction:column;flex:1">
    <div class="stage">
      <div class="orb-wrap"><div class="ring"></div><div class="ring"></div><div class="ring"></div>
        <button id="orb" aria-label="Hablar con Lumi">Hablar</button></div>
      <h1>Lumi</h1><p id="status">Pulsa el círculo y habla</p>
      <div id="transcript" aria-live="polite"></div>
    </div>
    <div class="controls">
      <button id="mic" class="control" aria-label="Micrófono">🎙️</button>
      <button id="stopVoice" class="control" aria-label="Parar voz">🔇</button>
      <button id="forget" class="control end" aria-label="Desconectar">✕</button>
    </div>
    <div class="composer"><input id="text" placeholder="Escribe a Lumi…" autocomplete="off">
      <button id="send">Enviar</button></div>
  </section>
</main>
<script>
const $=id=>document.getElementById(id);
let token=localStorage.getItem("lumi_bridge_token")||"";
let recorder=null,chunks=[],stream=null,busy=false,lumiAudio=null;
function setState(state,label){document.body.className=state;$("status").textContent=label;
  $("orb").textContent=state==="listening"?"Enviar":state==="thinking"?"Pensando":state==="speaking"?"Hablando":"Hablar";}
function showApp(){$("setup").classList.toggle("hidden",!!token);$("app").classList.toggle("hidden",!token);
  if(token)checkOnline();}
function add(text,who){const d=document.createElement("div");d.className="msg "+who;d.textContent=text;
  $("transcript").appendChild(d);d.scrollIntoView({behavior:"smooth",block:"end"});}
async function api(path,options={}){
  const r=await fetch(path,{...options,headers:{...(options.headers||{}),Authorization:"Bearer "+token}});
  let data={};try{data=await r.json()}catch(e){}
  if(r.status===401){token="";localStorage.removeItem("lumi_bridge_token");showApp();
    throw new Error("Token no válido. Pégalo otra vez.");}
  if(!r.ok)throw new Error(data.error||("Error "+r.status));
  return data;
}
async function checkOnline(){
  try{const d=await api("/health");$("dot").className="dot "+(d.lumi_online?"on":"off");
    $("online").textContent=d.lumi_online?"Lumi en línea":"Lumi dormida · se despertará";}
  catch(e){$("dot").className="dot off";$("online").textContent="Sin conexión";}
}
async function speak(text){
  setState("speaking","Lumi está hablando");
  try{
    const r=await fetch("/voice-tts",{method:"POST",
      headers:{"Content-Type":"application/json",Authorization:"Bearer "+token},
      body:JSON.stringify({text})});
    if(r.ok&&r.status!==204){const blob=await r.blob();
      if(blob.size>1000){if(lumiAudio)lumiAudio.pause();
        lumiAudio=new Audio(URL.createObjectURL(blob));
        lumiAudio.onended=()=>setState("","Pulsa el círculo y habla");
        await lumiAudio.play();return;}}
  }catch(e){}
  if("speechSynthesis" in window){speechSynthesis.cancel();
    const u=new SpeechSynthesisUtterance(text);u.lang="es-ES";
    const v=speechSynthesis.getVoices().find(v=>v.lang&&v.lang.toLowerCase().startsWith("es"));
    if(v)u.voice=v;u.onend=()=>setState("","Pulsa el círculo y habla");speechSynthesis.speak(u);}
  else setState("","Pulsa el círculo y habla");
}
async function pollJob(jobId,shown){
  localStorage.setItem("lumi_pending_job",jobId);
  for(let i=0;i<120;i++){
    const d=await api("/job/"+jobId);
    if(d.transcript&&!shown){add(d.transcript,"user");shown=true;}
    if(d.status==="done"){localStorage.removeItem("lumi_pending_job");
      add(d.response,"lumi");checkOnline();await speak(d.response);return;}
    if(d.status==="error"){localStorage.removeItem("lumi_pending_job");
      throw new Error(d.error||"Lumi no pudo responder");}
    setState("thinking",d.status==="queued"?"Lumi está con otra petición…":"Lumi está pensando…");
    await new Promise(r=>setTimeout(r,2000));
  }
  throw new Error("Lumi tarda demasiado. Vuelve a abrir esta página en un momento.");
}
async function sendText(){
  const text=$("text").value.trim();if(!text||busy)return;
  busy=true;add(text,"user");$("text").value="";setState("thinking","Enviando a Lumi…");
  try{const d=await api("/ask-async",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({message:text})});await pollJob(d.job_id,true);}
  catch(e){add(e.message,"lumi");setState("","Algo falló");}
  busy=false;
}
async function sendAudio(blob){
  busy=true;setState("thinking","Transcribiendo…");
  try{const d=await api("/voice-audio",{method:"POST",
    headers:{"Content-Type":blob.type||"audio/webm"},body:blob});
    await pollJob(d.job_id,false);}
  catch(e){add(e.message,"lumi");setState("","Algo falló");}
  busy=false;
}
async function toggleMic(){
  if(busy)return;
  if(recorder&&recorder.state==="recording"){recorder.stop();return;}
  if(!navigator.mediaDevices||!window.MediaRecorder){setState("","Este navegador no puede grabar. Escribe tu pregunta.");return;}
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:true});
    chunks=[];recorder=new MediaRecorder(stream);
    recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
    recorder.onstop=()=>{stream.getTracks().forEach(t=>t.stop());
      const blob=new Blob(chunks,{type:recorder.mimeType||"audio/webm"});
      if(blob.size>800)sendAudio(blob);else setState("","No te he oído. Inténtalo otra vez.");};
    recorder.start();setState("listening","Te escucho… pulsa otra vez para enviar");
  }catch(e){setState("","Permite el micrófono para hablar con Lumi.");}
}
$("saveToken").onclick=()=>{token=$("token").value.trim();
  if(token){localStorage.setItem("lumi_bridge_token",token);$("token").value="";showApp();}};
$("forget").onclick=()=>{token="";localStorage.removeItem("lumi_bridge_token");showApp();};
$("send").onclick=sendText;
$("text").addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();sendText();}});
$("orb").onclick=toggleMic;$("mic").onclick=toggleMic;
$("stopVoice").onclick=()=>{if(lumiAudio)lumiAudio.pause();
  if("speechSynthesis" in window)speechSynthesis.cancel();setState("","Pulsa el círculo y habla");};
if("speechSynthesis" in window){speechSynthesis.getVoices();
  speechSynthesis.onvoiceschanged=()=>speechSynthesis.getVoices();}
showApp();
(async()=>{const pending=localStorage.getItem("lumi_pending_job");
  if(token&&pending&&!busy){busy=true;setState("thinking","Recuperando la respuesta de Lumi…");
    try{await pollJob(pending,false);}catch(e){add(e.message,"lumi");setState("","Algo falló");}
    busy=false;}})();
setInterval(()=>{if(token&&!busy)checkOnline();},30000);
</script></body></html>
"""
