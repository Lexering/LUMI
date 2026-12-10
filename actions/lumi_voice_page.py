"""Página móvil gratuita de Lumi: graba, pregunta al puente y lee la respuesta."""

VOICE_PAGE = r"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#12091f">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Lumi">
<title>Lumi Voice</title>
<style>
  *{box-sizing:border-box} body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
    background:radial-gradient(circle at 50% 0,#3b1764,#12091f 55%);color:#fff;min-height:100vh}
  main{max-width:640px;margin:auto;padding:24px 18px 40px}
  h1{font-size:42px;margin:12px 0 4px;letter-spacing:-1px}.sub{color:#cfc3e8;margin:0 0 24px}
  .card{background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.16);border-radius:24px;
    padding:18px;margin:14px 0;backdrop-filter:blur(14px)}
  label{display:block;font-weight:650;margin-bottom:8px} input,textarea{width:100%;border:0;border-radius:14px;
    padding:14px;font-size:16px;background:rgba(0,0,0,.28);color:#fff;outline:none}
  button{border:0;border-radius:999px;padding:14px 20px;font-size:16px;font-weight:750;cursor:pointer}
  .primary{background:#a855f7;color:#fff}.ghost{background:rgba(255,255,255,.13);color:#fff}
  #mic{width:132px;height:132px;border-radius:50%;font-size:54px;display:block;margin:22px auto 10px;
    background:linear-gradient(145deg,#c084fc,#7c3aed);color:#fff;box-shadow:0 18px 45px rgba(168,85,247,.45)}
  #mic.recording{background:linear-gradient(145deg,#fb7185,#e11d48);animation:pulse 1.1s infinite}
  @keyframes pulse{50%{transform:scale(1.06)}}
  #status{text-align:center;color:#e9d5ff;min-height:24px;font-weight:650}
  .msg{padding:13px 15px;border-radius:18px;margin:10px 0;line-height:1.45;white-space:pre-wrap}
  .user{background:rgba(168,85,247,.28);margin-left:42px}.lumi{background:rgba(255,255,255,.12);margin-right:42px}
  .row{display:flex;gap:10px;margin-top:12px}.row>*{flex:1}.small{font-size:13px;color:#cfc3e8}
  .hidden{display:none!important}
</style>
</head>
<body><main>
  <h1>Lumi</h1>
  <p class="sub">Tu asistente del Mac, gratis en el móvil.</p>

  <section id="setup" class="card hidden">
    <label for="token">Token del puente</label>
    <input id="token" type="password" autocomplete="off" placeholder="Pega el token una sola vez">
    <div class="row"><button id="saveToken" class="primary">Guardar y entrar</button></div>
    <p class="small">Se guarda solo en este móvil. No lo compartas.</p>
  </section>

  <section id="app" class="hidden">
    <button id="mic" aria-label="Hablar con Lumi">🎙️</button>
    <div id="status">Pulsa el micrófono y habla</div>
    <div id="chat"></div>
    <div class="card">
      <label for="text">O escribe a Lumi</label>
      <textarea id="text" rows="2" placeholder="¿Qué tengo hoy en la agenda?"></textarea>
      <div class="row">
        <button id="send" class="primary">Enviar</button>
        <button id="stopVoice" class="ghost">Parar voz</button>
      </div>
      <div class="row"><button id="forget" class="ghost">Olvidar token</button></div>
    </div>
  </section>
</main>
<script>
const $=id=>document.getElementById(id);
let token=localStorage.getItem("lumi_bridge_token")||"";
let recorder=null,chunks=[],stream=null,busy=false;
function showApp(){ $("setup").classList.toggle("hidden",!!token); $("app").classList.toggle("hidden",!token); }
function status(t){ $("status").textContent=t; }
function add(text,who){ const d=document.createElement("div"); d.className="msg "+who; d.textContent=text;
  $("chat").appendChild(d); d.scrollIntoView({behavior:"smooth",block:"end"}); }
let lumiAudio=null;
async function speak(text){
  try{
    const r=await fetch("/voice-tts",{method:"POST",
      headers:{"Content-Type":"application/json",Authorization:"Bearer "+token},
      body:JSON.stringify({text})});
    if(r.ok&&r.status!==204){
      const blob=await r.blob();
      if(blob.size>1000){
        if(lumiAudio) lumiAudio.pause();
        lumiAudio=new Audio(URL.createObjectURL(blob));
        await lumiAudio.play();
        return;
      }
    }
  }catch(e){}
  if(!("speechSynthesis" in window)) return;
  speechSynthesis.cancel();
  const u=new SpeechSynthesisUtterance(text); u.lang="es-ES"; u.rate=1;
  const voices=speechSynthesis.getVoices();
  u.voice=voices.find(v=>v.lang&&v.lang.toLowerCase().startsWith("es"))||null;
  speechSynthesis.speak(u);
}
async function ask(path,options){
  const r=await fetch(path,{...options,headers:{...(options.headers||{}),Authorization:"Bearer "+token}});
  let data={}; try{data=await r.json()}catch(e){}
  if(r.status===401){ token=""; localStorage.removeItem("lumi_bridge_token"); showApp();
(async()=>{ const pending=localStorage.getItem("lumi_pending_job");
  if(token&&pending&&!busy){busy=true;status("Recuperando la respuesta de Lumi…");
    try{await pollJob(pending,false);}catch(e){add(e.message,"lumi");status("Algo falló");}
    busy=false;} })();
    throw new Error("Token no válido. Pégalo otra vez."); }
  if(!r.ok) throw new Error(data.error||("Error "+r.status));
  return data;
}
async function pollJob(jobId,shownTranscript){
  localStorage.setItem("lumi_pending_job",jobId);
  for(let i=0;i<90;i++){
    const data=await ask("/job/"+jobId,{method:"GET"});
    if(data.transcript&&!shownTranscript){add(data.transcript,"user");shownTranscript=true;}
    if(data.status==="done"){
      localStorage.removeItem("lumi_pending_job");
      add(data.response,"lumi"); speak(data.response); status("Pulsa el micrófono y habla"); return;
    }
    if(data.status==="error"){
      localStorage.removeItem("lumi_pending_job");
      throw new Error(data.error||"Lumi no pudo responder");
    }
    status(data.status==="queued"?"Lumi está con otra petición…":"Lumi está pensando…");
    await new Promise(r=>setTimeout(r,2000));
  }
  throw new Error("Lumi tarda demasiado. Vuelve a abrir esta página en un momento.");
}
async function sendText(){
  const text=$("text").value.trim(); if(!text||busy) return;
  busy=true; add(text,"user"); $("text").value=""; status("Enviando a Lumi…");
  try{
    const data=await ask("/ask-async",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({message:text})});
    await pollJob(data.job_id,true);
  }catch(e){ add(e.message,"lumi"); status("Algo falló"); }
  busy=false;
}
async function sendAudio(blob){
  busy=true; status("Transcribiendo y preguntando a Lumi…");
  try{
    const data=await ask("/voice-audio",{method:"POST",
      headers:{"Content-Type":blob.type||"audio/webm"},body:blob});
    await pollJob(data.job_id,false);
  }catch(e){ add(e.message,"lumi"); status("Algo falló"); }
  busy=false;
}
async function toggleMic(){
  if(busy) return;
  if(recorder&&recorder.state==="recording"){ recorder.stop(); return; }
  if(!navigator.mediaDevices||!window.MediaRecorder){
    status("Este navegador no puede grabar. Escribe tu pregunta."); return;
  }
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:true});
    chunks=[]; recorder=new MediaRecorder(stream);
    recorder.ondataavailable=e=>{if(e.data.size)chunks.push(e.data)};
    recorder.onstop=()=>{
      $("mic").classList.remove("recording"); $("mic").textContent="🎙️";
      stream.getTracks().forEach(t=>t.stop());
      const blob=new Blob(chunks,{type:recorder.mimeType||"audio/webm"});
      if(blob.size>800) sendAudio(blob); else status("No te he oído. Inténtalo otra vez.");
    };
    recorder.start(); $("mic").classList.add("recording"); $("mic").textContent="⏹️";
    status("Te escucho… pulsa otra vez para enviar");
  }catch(e){ status("Permite el micrófono para hablar con Lumi."); }
}
$("saveToken").onclick=()=>{ token=$("token").value.trim();
  if(token){localStorage.setItem("lumi_bridge_token",token);$("token").value="";showApp();
(async()=>{ const pending=localStorage.getItem("lumi_pending_job");
  if(token&&pending&&!busy){busy=true;status("Recuperando la respuesta de Lumi…");
    try{await pollJob(pending,false);}catch(e){add(e.message,"lumi");status("Algo falló");}
    busy=false;} })();status("Pulsa el micrófono y habla");} };
$("forget").onclick=()=>{token="";localStorage.removeItem("lumi_bridge_token");showApp();
(async()=>{ const pending=localStorage.getItem("lumi_pending_job");
  if(token&&pending&&!busy){busy=true;status("Recuperando la respuesta de Lumi…");
    try{await pollJob(pending,false);}catch(e){add(e.message,"lumi");status("Algo falló");}
    busy=false;} })();};
$("send").onclick=sendText;
$("text").addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();sendText();}});
$("mic").onclick=toggleMic;
$("stopVoice").onclick=()=>{if(lumiAudio)lumiAudio.pause();
  if("speechSynthesis" in window)speechSynthesis.cancel();};
if("speechSynthesis" in window){speechSynthesis.getVoices();speechSynthesis.onvoiceschanged=()=>speechSynthesis.getVoices();}
showApp();
(async()=>{ const pending=localStorage.getItem("lumi_pending_job");
  if(token&&pending&&!busy){busy=true;status("Recuperando la respuesta de Lumi…");
    try{await pollJob(pending,false);}catch(e){add(e.message,"lumi");status("Algo falló");}
    busy=false;} })();
</script></body></html>
"""
