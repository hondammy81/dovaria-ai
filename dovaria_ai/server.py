"""Dovaria AI live face: chat, voice, tools, files. Stdlib only, $0.

Standalone. No platform banner, no third-party branding. Voice uses the
browser's own speech recognition and synthesis (Web Speech API).
Endpoints: /talk, /talk/stream (SSE), /api/capabilities, /api/tasks,
/api/memory (+export/delete), /artifact/<token>, /health.
Public endpoints are rate and size limited; artifacts are tokened.
Run: python3 -m dovaria_ai.server   (binds 0.0.0.0:$PORT, default 8791)
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .agent import DovariaAI
from .capabilities import EXTENSIONS, capability_report
from .documents import get_artifact

AGENT = DovariaAI()
PLATFORM = AGENT.platform
BUILD = "all8"
MAX_BODY = 6_000_000
_RATE: dict[str, list[float]] = {}
_RATE_LOCK = threading.Lock()
RATE_LIMIT = 30          # requests per window per IP on write endpoints
RATE_WINDOW_S = 60


def _rate_ok(ip: str) -> bool:
    now = time.monotonic()
    with _RATE_LOCK:
        hits = [t for t in _RATE.get(ip, []) if now - t < RATE_WINDOW_S]
        if len(hits) >= RATE_LIMIT:
            _RATE[ip] = hits
            return False
        hits.append(now)
        _RATE[ip] = hits
        return True


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dovaria AI</title>
<link rel="manifest" href="/manifest.json">
<meta name="theme-color" content="#0d1117">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<style>
:root{--ink:#0d1117;--panel:#131a22;--line:#22303d;--text:#e8eef4;--muted:#8fa3b3;--ember:#e2703a}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,sans-serif;margin:0;background:var(--ink);color:var(--text);display:flex;height:100dvh}
.serif{font-family:Georgia,"Iowan Old Style","Times New Roman",serif}
#welcome{position:fixed;inset:0;z-index:20;background:var(--ink);display:flex;flex-direction:column;align-items:center;justify-content:flex-end;text-align:center;transition:opacity .45s}
#welcome.gone{opacity:0;pointer-events:none}
#welcome img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:center 30%}
#welcome .veil{position:absolute;inset:0;background:linear-gradient(to bottom,rgba(13,17,23,.25),rgba(13,17,23,0) 40%,rgba(13,17,23,.88) 78%,var(--ink))}
#welcome .inner{position:relative;padding:0 22px 9dvh;max-width:640px}
#welcome .kicker{letter-spacing:.32em;font-size:12px;color:var(--ember);font-weight:700;text-transform:uppercase}
#welcome h1{font-size:clamp(38px,7vw,58px);line-height:1.05;margin:12px 0 10px;font-weight:500}
#welcome p{color:#c7d3de;font-size:16px;line-height:1.55;margin:0 auto 24px;max-width:520px}
#enter{background:var(--ember);color:#fff;border:0;border-radius:999px;padding:14px 42px;font-size:16px;font-weight:700;cursor:pointer}
#enter:hover{filter:brightness(1.08)}
#welcome .honest{margin-top:16px;font-size:12.5px;color:var(--muted)}
nav{width:216px;flex:0 0 216px;border-right:1px solid var(--line);padding:16px 10px;display:flex;flex-direction:column;gap:2px;overflow:auto}
.brand{display:flex;align-items:center;gap:9px;padding:2px 8px 6px;font-size:19px}
.brand .dot{width:26px;height:26px;border-radius:7px;background:var(--ember);color:#fff;display:grid;place-items:center;font-size:15px;font-family:Georgia,serif}
.brand small{display:block;font-size:11px;color:var(--muted);font-family:system-ui,sans-serif;letter-spacing:.04em}
.group{font-size:10.5px;letter-spacing:.22em;text-transform:uppercase;color:var(--muted);padding:14px 8px 5px}
nav a{display:flex;align-items:center;gap:9px;color:var(--muted);text-decoration:none;font-size:14px;padding:7px 8px;border-radius:8px;cursor:pointer}
nav a:hover{background:var(--panel);color:var(--text)}
nav a.on{color:var(--text);background:var(--panel);box-shadow:inset 2px 0 0 var(--ember)}
nav a svg{width:16px;height:16px;flex:0 0 16px}
nav .sp{flex:1}
nav button{background:none;border:1px solid var(--line);color:var(--muted);border-radius:8px;padding:7px 8px;font-size:13px;cursor:pointer;text-align:left}
nav button:hover{color:var(--text);border-color:var(--ember)}
main{flex:1;display:flex;flex-direction:column;min-width:0}
#log{flex:1;overflow:auto;padding:26px 18px;max-width:760px;width:100%;margin:0 auto}
.msg{margin:8px 0;max-width:82%;padding:10px 14px;border-radius:14px;white-space:pre-wrap;line-height:1.5;font-size:15px;overflow-wrap:anywhere}
.me{background:var(--ember);color:#fff;margin-left:auto}
.ai{background:var(--panel);border:1px solid var(--line)}
.route{font-size:11px;color:var(--muted);margin:2px 4px 10px}
.msg img{max-width:100%;border-radius:10px;display:block;margin-top:8px}
.msg a{color:var(--ember)}
form{display:flex;gap:8px;padding:12px 14px 16px;max-width:760px;width:100%;margin:0 auto}
input[type=text]{flex:1;padding:12px 14px;border-radius:999px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:15px;min-width:0}
input:focus{outline:none;border-color:var(--ember)}
form button{padding:11px 17px;border-radius:999px;border:0;background:var(--ember);color:#fff;font-weight:600;cursor:pointer;font-size:14px}
form button.ghost{background:var(--panel);color:var(--text);border:1px solid var(--line)}
#panel{display:none;flex:1;overflow:auto;padding:26px 18px;max-width:760px;width:100%;margin:0 auto}
#panel h2{font-family:Georgia,serif;font-weight:500;font-size:24px;margin:6px 0 14px}
#panel .card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin:8px 0;font-size:14px;line-height:1.5}
#panel .card b{display:block}
#panel .muted{color:var(--muted)}
#panel button{background:none;border:1px solid var(--line);color:var(--text);border-radius:8px;padding:5px 10px;cursor:pointer;font-size:13px;margin-left:8px}
#panel button:hover{border-color:var(--ember)}
@media(max-width:640px){nav{width:56px;flex-basis:56px;padding:14px 6px}nav a span,nav .brand b,nav .brand small,nav button span,.group{display:none}nav a{justify-content:center}}
</style></head><body>
<div id="welcome">
 <img src="/tower.webp" alt="A dark tower at night above a quiet city">
 <div class="veil"></div>
 <div class="inner">
  <div class="kicker">Dovaria AI</div>
  <h1 class="serif">Awake in the tower.</h1>
  <p>Talk in fragments. It expands them, remembers per person, and keeps open loops until proof closes them.</p>
  <button id="enter">Enter</button>
  <div class="honest">Still being built. Free routes only, so it may wake slowly.</div>
 </div>
</div>
<nav>
 <div class="brand"><span class="dot">D</span><span><b class="serif">Dovaria AI</b><small>Awake in the tower</small></span></div>
 <div class="group">Talk</div>
 <a data-view="search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg><span>Search</span></a>
 <a data-view="chat" class="on"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg><span>Chat</span></a>
 <div class="group">Yours</div>
 <a data-view="feed"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1" fill="currentColor"/></svg><span>Feed</span></a>
 <a data-view="ideas"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.4 1 2.3h6c0-.9.4-1.8 1-2.3A7 7 0 0 0 12 2z"/></svg><span>Ideas</span></a>
 <a data-view="goals"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></svg><span>Goals</span></a>
 <a data-view="memory"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg><span>Memory</span></a>
 <div class="group">Together</div>
 <a data-view="rooms"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg><span>Rooms</span></a>
 <div class="group">System</div>
 <a data-view="account"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6 8-6s8 2 8 6"/></svg><span>Account</span></a>
 <a data-view="caps"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2l2.4 4.9L20 8l-4 3.9.9 5.6L12 14.9 7.1 17.5 8 11.9 4 8l5.6-1.1z"/></svg><span>Abilities</span></a>
 <div class="sp"></div>
 <button id="install" style="display:none"><span>Install app</span></button>
</nav>
<main>
 <div id="log"></div>
 <div id="panel"></div>
 <form id="f"><input type="text" id="i" placeholder="Talk to Dovaria AI" autocomplete="off">
 <input type="file" id="file" style="display:none">
 <button type="button" id="attach" class="ghost" title="Attach image or file">+</button>
 <button type="button" id="mic" class="ghost">Voice</button><button>Send</button></form>
</main>
<script>
const log=document.getElementById('log'),inp=document.getElementById('i'),panel=document.getElementById('panel');
const person=localStorage.getItem('dovaria_person')||('p'+Math.random().toString(36).slice(2));
localStorage.setItem('dovaria_person',person);
function add(t,c,route,attachments){const d=document.createElement('div');d.className='msg '+c;d.textContent=t;
 (attachments||[]).forEach(a=>{if(a.kind==='image'){const img=document.createElement('img');img.src=a.url;img.alt='Generated image';d.appendChild(img);} if(a.kind==='audio'){const au=document.createElement('audio');au.controls=true;au.src=a.url;d.appendChild(au);} if(a.kind==='video'){const v=document.createElement('video');v.controls=true;v.src=a.url;v.style.maxWidth='100%';d.appendChild(v);}
  const link=document.createElement('a');link.href=a.url;link.download=a.filename||'';link.textContent='Download '+(a.filename||'file');
  const wrap=document.createElement('div');wrap.appendChild(link);d.appendChild(wrap);});
 log.appendChild(d);
 if(route){const r=document.createElement('div');r.className='route';r.textContent=route;log.appendChild(r);}
 log.scrollTop=log.scrollHeight;return d;}
async function send(t,attachment){add(t||('[file] '+(attachment?attachment.name:'')),'me');
 const wait=add('Working...','ai');
 try{const payload={person_id:person,message:t};if(attachment)payload.attachment=attachment;
  const r=await fetch('/talk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const j=await r.json();wait.remove();
  add(j.reply,'ai',j.route?('via '+j.route+(j.revised?' Â· critic-checked':'')):'',j.attachments);return j.reply;}
 catch(e){wait.remove();add('I could not reach my server just now. Try again in a moment.','ai');return '';}}
document.getElementById('f').onsubmit=e=>{e.preventDefault();const t=inp.value.trim();if(t){inp.value='';showChat();send(t);}};
const fileInput=document.getElementById('file');
document.getElementById('attach').onclick=()=>fileInput.click();
fileInput.onchange=()=>{const f=fileInput.files[0];if(!f)return;
 if(f.size>4*1024*1024){add('That file is over 4 MB.','ai');return;}
 const reader=new FileReader();
 reader.onload=()=>{const b64=String(reader.result).split(',')[1];
  send(inp.value.trim(),{name:f.name,data_base64:b64});inp.value='';};
 reader.readAsDataURL(f);fileInput.value='';};
function showChat(){panel.style.display='none';log.style.display='block';}
function card(title,body,actions){const d=document.createElement('div');d.className='card';
 const b=document.createElement('b');b.textContent=title;d.appendChild(b);
 const s=document.createElement('span');s.className='muted';s.textContent=body;d.appendChild(s);
 (actions||[]).forEach(([label,fn])=>{const btn=document.createElement('button');btn.textContent=label;btn.onclick=fn;d.appendChild(btn);});
 panel.appendChild(d);}
async function showPanel(view){log.style.display='none';panel.style.display='block';panel.innerHTML='';
 const h=document.createElement('h2');panel.appendChild(h);
 try{
  if(view==='goals'){h.textContent='Tasks and goals';
   const j=await (await fetch('/api/tasks?person_id='+encodeURIComponent(person))).json();
   if(!j.tasks.length)card('Nothing open','Say: add task: ... or add goal: ...');
   j.tasks.forEach(t=>card((t.kind==='goal'?'Goal ':'Task ')+t.id+': '+t.title,
    t.status+(t.due_at?' Â· due '+new Date(t.due_at*1000).toLocaleString():''),
    t.status==='open'?[['Delete',async()=>{await fetch('/api/tasks/'+t.id+'?person_id='+encodeURIComponent(person),{method:'DELETE'});showPanel('goals');}]]:[]));
   card('Reminder limit','Reminders show here and in chat when due. Push is configured on the server; enable notifications in Account.');}
  else if(view==='memory'){h.textContent='Your memory';
   const j=await (await fetch('/api/memory?person_id='+encodeURIComponent(person))).json();
   if(!j.memories.length)card('Nothing stored','Say: remember that ...');
   j.memories.forEach(m=>card('['+m.id+'] '+m.kind,m.text,
    [['Forget',async()=>{await fetch('/api/memory/'+m.id+'?person_id='+encodeURIComponent(person),{method:'DELETE'});showPanel('memory');}]]));
   card('Export','Download everything I hold for you.',
    [['Export JSON',()=>{window.location='/api/memory/export?person_id='+encodeURIComponent(person);}]]);}
  else if(view==='feed'||view==='ideas'){
   h.textContent=view==='feed'?'Feed':'Ideas';
   const j=await (await fetch('/api/'+view+'?person_id='+encodeURIComponent(person))).json();
   if(!j.items.length)card('Nothing yet','Say: add '+(view==='feed'?'feed':'idea')+': ...');
   j.items.forEach(i=>card(i.title,(i.body||'')+(i.status?' Â· '+i.status:'')));
   const n=await (await fetch('/api/notifications?person_id='+encodeURIComponent(person))).json();
   if(n.items.length){const s2=document.createElement('h2');s2.textContent='Notifications';panel.appendChild(s2);
    n.items.forEach(i=>card(i.title,i.body||''));}}
  else if(view==='rooms'){h.textContent='Rooms';
   const j=await (await fetch('/api/rooms?person_id='+encodeURIComponent(person))).json();
   if(!j.items.length)card('No rooms','Say in chat: create room: <name>, or join room <invite code>.');
   for(const r of j.items){card(r.name,'Invite code: '+r.invite_code);
    const m=await (await fetch('/api/rooms/'+r.id+'/messages?person_id='+encodeURIComponent(person))).json();
    (m.items||[]).forEach(x=>card(x.display||x.person_id,x.text));}}
  else if(view==='account'){h.textContent='Account';
   const me=await (await fetch('/api/me')).json();
   if(me.user){card('Signed in',me.user.email);
    card('Storage',me.platform.storage+(me.platform.durable?' (durable)':' (ephemeral until DATABASE_URL is set)'));
    card('Push',me.platform.push_configured?'Configured. Use Enable notifications below.':'Not configured on server yet (VAPID keys needed).',
     [['Enable notifications',enablePush],['Sign out',async()=>{await fetch('/api/auth/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});showPanel('account');}]]);}
   else{card('Guest','You are a guest in this browser. Create an account and your guest memory, tasks, and rooms move with you.');
    const form=document.createElement('div');form.className='card';
    form.innerHTML='<b>Sign in or create account</b><input id="ae" type="email" placeholder="Email" style="display:block;width:100%;margin:8px 0;padding:9px"><input id="ap" type="password" placeholder="Password (8+)" style="display:block;width:100%;margin:8px 0;padding:9px">';
    const mk=(label,path)=>{const b=document.createElement('button');b.textContent=label;
     b.onclick=async()=>{const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({email:document.getElementById('ae').value,password:document.getElementById('ap').value,guest_person_id:person})});
      const j=await r.json(); if(j.error)card('Could not',j.error); else showPanel('account');};
     form.appendChild(b);};
    mk('Create account','/api/auth/register');mk('Sign in','/api/auth/login');
    panel.appendChild(form);}}
  else if(view==='caps'){h.textContent='Abilities, honestly';
   const j=await (await fetch('/api/capabilities')).json();
   const section=(name,items)=>{const s=document.createElement('h2');s.textContent=name;panel.appendChild(s);
    items.forEach(c=>card(c.name,c.detail));};
   section('Live now',j.live);section('Needs your account or a decision',j.needs_account_or_decision);
   section('Not built',j.not_built);}
 }catch(e){card('Could not load','Try again in a moment.');}}
document.querySelectorAll('nav a').forEach(a=>a.onclick=()=>{
 document.querySelectorAll('nav a').forEach(x=>x.classList.remove('on'));a.classList.add('on');
 const v=a.dataset.view;
 if(['goals','memory','caps','feed','ideas','rooms','account'].includes(v))showPanel(v);
 else{showChat();
  if(v==='search'){inp.value='Search for ';inp.focus();}
  else inp.focus();}});
document.getElementById('mic').onclick=()=>{
 const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
 if(!SR){add('Voice input is not supported in this browser. Type instead.','ai');return;}
 const rec=new SR();rec.lang='en-US';
 rec.onresult=async e=>{const t=e.results[0][0].transcript;showChat();const reply=await send(t);
  if(reply)speechSynthesis.speak(new SpeechSynthesisUtterance(reply));};
 rec.start();};
let deferred;window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();deferred=e;
 document.getElementById('install').style.display='block';});
document.getElementById('install').onclick=async()=>{if(deferred){deferred.prompt();await deferred.userChoice;deferred=null;}};
async function enablePush(){
 try{
  const me=await (await fetch('/api/me')).json();
  if(!me.platform.vapid_public_key){add('Push is not configured on the server yet.','ai');return;}
  const reg=await navigator.serviceWorker.register('/sw.js');
  const perm=await Notification.requestPermission();
  if(perm!=='granted'){add('Notification permission was not granted.','ai');return;}
  const key=Uint8Array.from(atob(me.platform.vapid_public_key.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
  const sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
  await fetch('/api/push/subscribe',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({person_id:person,subscription:sub.toJSON()})});
  add('Notifications enabled on this device.','ai');
 }catch(e){add('Could not enable notifications: '+e.message,'ai');}}
if('serviceWorker' in navigator){navigator.serviceWorker.register('/sw.js').catch(()=>{});}
add("Dovaria AI here. Talk, tap Voice, attach a file, or ask me to draw, search, calculate, or make a document.",'ai');
const welcome=document.getElementById('welcome');
if(sessionStorage.getItem('dovaria_entered'))welcome.style.display='none';
document.getElementById('enter').onclick=()=>{sessionStorage.setItem('dovaria_entered','1');welcome.classList.add('gone');setTimeout(()=>welcome.style.display='none',450);inp.focus();};

</script></body></html>
"""

ICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        b'<rect width="100" height="100" rx="20" fill="#0d1117"/>'
        b'<text x="50" y="68" font-size="58" text-anchor="middle" fill="#e2703a" '
        b'font-family="sans-serif" font-weight="bold">D</text></svg>')

_PERSON_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _person(raw) -> str:
    value = str(raw or "guest")
    return value if _PERSON_RE.match(value) else "guest"


def _cookie_token(handler) -> str:
    raw = handler.headers.get("Cookie", "")
    for part in raw.split(";"):
        part = part.strip()
        if part.startswith("dovaria_session="):
            return urllib.parse.unquote(part.split("=", 1)[1])
    return ""


def _session_cookie(token: str, handler) -> str:
    secure = "; Secure" if handler.headers.get("X-Forwarded-Proto") == "https" else ""
    return (f"dovaria_session={urllib.parse.quote(token)}; Path=/; "
            f"HttpOnly; SameSite=Lax; Max-Age={30*86400}{secure}")


def _auth_person(handler, fallback: str) -> str:
    user = PLATFORM.user_for_token(_cookie_token(handler))
    return user["person_id"] if user else fallback


def run_due_jobs_once() -> int:
    """Background loop body: reminders, proactive checks, consolidation."""
    done = 0
    for job in PLATFORM.due_jobs():
        person, kind, spec = job["person_id"], job["kind"], job["spec"]
        try:
            if kind == "reminder":
                PLATFORM.notify(person, "Reminder", str(spec.get("title", "")))
                result = "reminder sent to notifications/push"
            elif kind == "check":
                from .brain import ask_partner
                reply = ask_partner(str(spec.get("prompt", ""))[:2000],
                                    history=[], person_id=person,
                                    memory=AGENT.memory)
                PLATFORM.notify(person, "Scheduled check", reply.text[:900])
                PLATFORM.add_feed(person, "Scheduled check", reply.text[:2000])
                result = "check done"
            elif kind == "consolidate":
                AGENT._consolidate(person, "consolidate memory")
                PLATFORM.notify(person, "Memory consolidated",
                                "Your memory review is ready in chat.")
                result = "consolidated"
            else:
                result = f"unknown job kind {kind}"
        except Exception as exc:
            result = f"failed: {type(exc).__name__}"
        PLATFORM.finish_job(job, result)
        done += 1
    # Due task reminders become notifications once per process pass.
    return done


def _scheduler_loop():
    while True:
        try:
            run_due_jobs_once()
        except Exception:
            pass
        time.sleep(30)


SW_JS = """
self.addEventListener('push', e => {
  let d = {title: 'Dovaria AI', body: ''};
  try { d = e.data.json(); } catch (_) {}
  e.waitUntil(self.registration.showNotification(d.title || 'Dovaria AI',
    {body: d.body || '', icon: '/icon.svg'}));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(clients.openWindow('/'));
});
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "DovariaAI/1.0"

    def _send(self, body: bytes, content_type: str, status: int = 200,
              extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200, extra=None):
        self._send(json.dumps(obj).encode(), "application/json", status, extra)

    def _body_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("Request too large.")
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)
        person = _auth_person(self, _person((qs.get("person_id") or ["guest"])[0]))
        if path == "/health":
            self._json({"ok": True, "brain": "live", "build": BUILD})
        elif path == "/api/capabilities":
            report = capability_report(PLATFORM.status())
            report["extensions"] = EXTENSIONS.status()
            self._json(report)
        elif path == "/sw.js":
            self._send(SW_JS.encode(), "application/javascript")
        elif path == "/api/me":
            user = PLATFORM.user_for_token(_cookie_token(self))
            self._json({"user": user, "platform": PLATFORM.status()})
        elif path == "/api/feed":
            self._json({"items": PLATFORM.list_simple("feed_items", person)})
        elif path == "/api/ideas":
            self._json({"items": PLATFORM.list_simple("ideas", person)})
        elif path == "/api/tracking":
            self._json({"items": PLATFORM.list_simple("tracking", person)})
        elif path == "/api/notifications":
            self._json({"items": PLATFORM.notifications(person)})
        elif path == "/api/jobs":
            self._json({"items": PLATFORM.list_jobs(person)})
        elif path == "/api/rooms":
            self._json({"items": PLATFORM.my_rooms(person)})
        elif re.match(r"^/api/rooms/\d+/messages$", path):
            rid = int(path.split("/")[3])
            try:
                self._json({"items": PLATFORM.room_messages(rid, person)})
            except ValueError as exc:
                self._json({"error": str(exc)}, 403)
        elif path == "/api/vault":
            self._json({"items": PLATFORM.vault_list(person)})
        elif path == "/api/approvals":
            self._json({"items": PLATFORM.list_approvals(person)})
        elif path == "/api/connectors":
            self._json(PLATFORM.connector_status(person))
        elif re.match(r"^/api/connectors/(google|microsoft)/connect$", path):
            provider = path.split("/")[3]
            base = (self.headers.get("X-Forwarded-Proto", "http") + "://" +
                    self.headers.get("Host", "localhost"))
            try:
                url = PLATFORM.connector_connect_url(
                    person, provider, base + f"/api/connectors/{provider}/callback")
                self._json({"connect_url": url})
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
        elif re.match(r"^/api/connectors/(google|microsoft)/callback$", path):
            provider = path.split("/")[3]
            base = (self.headers.get("X-Forwarded-Proto", "http") + "://" +
                    self.headers.get("Host", "localhost"))
            try:
                PLATFORM.connector_callback(
                    provider, (qs.get("code") or [""])[0],
                    (qs.get("state") or [""])[0],
                    base + f"/api/connectors/{provider}/callback")
                self._send(b"Connected. You can close this tab and return to Dovaria AI.",
                           "text/plain")
            except Exception as exc:
                self._json({"error": str(exc)}, 400)
        elif path == "/api/tasks":
            self._json({"tasks": AGENT.tasks.list_all(person)})
        elif path == "/api/memory":
            self._json({"memories": AGENT.memory.recall(person, limit=200)})
        elif path == "/api/memory/export":
            payload = {"person_id": person,
                       "exported_at": time.time(),
                       "memories": AGENT.memory.export(person),
                       "tasks": AGENT.tasks.list_all(person)}
            self._send(json.dumps(payload, indent=2).encode(),
                       "application/json", extra={
                           "Content-Disposition":
                           'attachment; filename="dovaria-export.json"'})
        elif path.startswith("/artifact/"):
            artifact = get_artifact(path[len("/artifact/"):])
            if not artifact:
                self._json({"error": "That download expired or never existed."}, 404)
                return
            self._send(artifact["body"], artifact["content_type"], extra={
                "Content-Disposition":
                f'attachment; filename="{artifact["filename"]}"',
                "Cache-Control": "no-store"})
        elif path == "/manifest.json":
            self._json({
                "name": "Dovaria AI", "short_name": "Dovaria",
                "start_url": "/", "display": "standalone",
                "background_color": "#0d1117", "theme_color": "#0d1117",
                "icons": [{"src": "/icon.svg", "sizes": "any",
                           "type": "image/svg+xml"}],
            })
        elif path == "/icon.svg":
            self._send(ICON, "image/svg+xml")
        elif path == "/tower.webp":
            tower = os.path.join(os.path.dirname(__file__), "tower.webp")
            try:
                with open(tower, "rb") as fh:
                    self._send(fh.read(), "image/webp",
                               extra={"Cache-Control": "public, max-age=86400"})
            except OSError:
                self._send(b"not found", "text/plain", 404)
        elif path in ("/", "/index.html"):
            self._send(PAGE.encode(), "text/html; charset=utf-8")
        else:
            self._send(b"not found", "text/plain", 404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        person = _auth_person(self, _person((qs.get("person_id") or ["guest"])[0]))
        m = re.match(r"^/api/(tasks|memory)/(\d+)$", parsed.path)
        if not m:
            self._json({"error": "not found"}, 404)
            return
        store = AGENT.tasks if m.group(1) == "tasks" else AGENT.memory
        ok = store.delete(person, int(m.group(2)))
        self._json({"deleted": ok}, 200 if ok else 404)

    def do_POST(self):
        if not _rate_ok(self.client_address[0]):
            self._json({"reply": "Slow down a moment, then try again.",
                        "route": "rate-limit"}, 429)
            return
        try:
            data = self._body_json()
        except (ValueError, json.JSONDecodeError):
            self._json({"reply": "That message did not parse.",
                        "route": "error"}, 400)
            return
        person = _auth_person(self, _person(data.get("person_id")))
        if self.path in ("/api/auth/register", "/api/auth/login"):
            try:
                if self.path.endswith("register"):
                    user = PLATFORM.register(str(data.get("email", "")),
                                             str(data.get("password", "")),
                                             str(data.get("name", "")))
                    user, token = PLATFORM.login(str(data.get("email", "")),
                                                 str(data.get("password", "")))
                else:
                    user, token = PLATFORM.login(str(data.get("email", "")),
                                                 str(data.get("password", "")))
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
                return
            guest = _person(data.get("guest_person_id"))
            moved = PLATFORM.merge_guest(guest, user["person_id"],
                                         memory=AGENT.memory, tasks=AGENT.tasks)
            self._json({"user": user, "merged": moved},
                       extra={"Set-Cookie": _session_cookie(token, self)})
            return
        if self.path == "/api/auth/logout":
            PLATFORM.logout(_cookie_token(self))
            self._json({"ok": True}, extra={
                "Set-Cookie": "dovaria_session=; Path=/; HttpOnly; Max-Age=0"})
            return
        if self.path == "/api/push/subscribe":
            try:
                sid = PLATFORM.save_push_sub(person, data.get("subscription") or {})
                self._json({"id": sid, "push": PLATFORM.status()})
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
            return
        if self.path in ("/api/feed", "/api/ideas", "/api/tracking"):
            kind = self.path.rsplit("/", 1)[1]
            title = str(data.get("title", "")).strip()
            if not title:
                self._json({"error": "title required"}, 400)
                return
            fn = {"feed": PLATFORM.add_feed, "ideas": PLATFORM.add_idea,
                  "tracking": PLATFORM.add_tracking}[kind]
            self._json({"id": fn(person, title, str(data.get("body", "")))}, 201)
            return
        if self.path == "/api/jobs":
            kind = str(data.get("kind", "reminder"))[:40]
            delay = max(60, min(30 * 86400, float(data.get("delay_s", 3600))))
            repeat = data.get("repeat_s")
            jid = PLATFORM.schedule_job(
                person, kind, data.get("spec") or {}, time.time() + delay,
                repeat_s=float(repeat) if repeat else None)
            self._json({"id": jid}, 201)
            return
        if self.path == "/api/rooms":
            self._json(PLATFORM.create_room(person, str(data.get("name", "Room")),
                                            str(data.get("display", ""))), 201)
            return
        if self.path == "/api/rooms/join":
            try:
                self._json(PLATFORM.join_room(person, str(data.get("invite_code", "")),
                                              str(data.get("display", ""))))
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
            return
        m_room = re.match(r"^/api/rooms/(\d+)/messages$", self.path)
        if m_room:
            try:
                mid = PLATFORM.post_room(int(m_room.group(1)), person,
                                         str(data.get("text", "")),
                                         str(data.get("display", "")))
                self._json({"id": mid}, 201)
            except ValueError as exc:
                self._json({"error": str(exc)}, 403)
            return
        if self.path == "/api/vault":
            try:
                vid = PLATFORM.vault_put(person, str(data.get("label", "")),
                                         str(data.get("secret", "")),
                                         str(data.get("passphrase", "")))
                self._json({"id": vid}, 201)
            except ValueError as exc:
                self._json({"error": str(exc)}, 400)
            return
        if self.path == "/api/vault/get":
            try:
                secret = PLATFORM.vault_get(person, int(data.get("id", 0)),
                                            str(data.get("passphrase", "")))
                self._json({"secret": secret})
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
            return
        if self.path == "/api/approvals":
            aid = PLATFORM.request_approval(person, str(data.get("action", "")),
                                            str(data.get("detail", "")))
            self._json({"id": aid}, 201)
            return
        m_appr = re.match(r"^/api/approvals/(\d+)/(approve|reject)$", self.path)
        if m_appr:
            ok = PLATFORM.decide_approval(person, int(m_appr.group(1)),
                                          m_appr.group(2) == "approve")
            self._json({"decided": ok}, 200 if ok else 404)
            return
        if self.path == "/api/notifications/seen":
            self._json({"marked": PLATFORM.mark_seen(person)})
            return
        if self.path == "/api/tasks":
            title = str(data.get("title", "")).strip()[:300]
            kind = data.get("kind") if data.get("kind") in ("task", "goal") else "task"
            if not title:
                self._json({"error": "title required"}, 400)
                return
            tid = AGENT.tasks.add(person, title, kind=kind)
            self._json({"id": tid, "title": title, "kind": kind}, 201)
            return
        if self.path not in ("/talk", "/talk/stream"):
            self._send(b"not found", "text/plain", 404)
            return
        attachment = None
        raw = data.get("attachment")
        if isinstance(raw, dict) and raw.get("data_base64"):
            try:
                body = base64.b64decode(str(raw["data_base64"]), validate=True)
            except (ValueError, TypeError):
                self._json({"reply": "That file did not decode.",
                            "route": "error"}, 400)
                return
            attachment = {"name": str(raw.get("name", "file"))[:120],
                          "bytes": body}
        result = AGENT.talk(person, str(data.get("message", "")), attachment)
        if self.path == "/talk":
            self._json(result)
            return
        # Server-sent events: status, reply in chunks, then done with
        # route/attachments. The model call itself is not token-streamed
        # by the free routes, so chunks deliver the finished reply.
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

        def event(name, obj):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(obj)}\n\n".encode())
            self.wfile.flush()

        event("status", {"state": "answered", "route": result.get("route")})
        reply = result.get("reply", "")
        for i in range(0, len(reply), 120):
            event("chunk", {"text": reply[i:i + 120]})
        event("done", {k: v for k, v in result.items() if k != "reply"})

    def log_message(self, *args):
        pass


def main():
    threading.Thread(target=_scheduler_loop, daemon=True).start()
    port = int(os.environ.get("PORT", "8791"))
    print(f"Dovaria AI live on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
