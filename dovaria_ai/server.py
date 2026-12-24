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
BUILD = "all11"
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


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Dovaria AI</title><link rel="manifest" href="/manifest.json">
<meta name="theme-color" content="#faf3ea"><link rel="icon" href="/icon.svg" type="image/svg+xml">
<style>
:root{--ink:#faf3ea;--panel:rgba(255,252,247,.88);--panel2:rgba(255,246,235,.8);--line:rgba(146,96,58,.24);--text:#2b1d12;--muted:#7a5f4a;--ember:#d95f26;--mint:#1f7a55}
*{box-sizing:border-box}html,body{height:100%;width:100%;max-width:100%;overflow:hidden}img,video,table,pre{max-width:100%}pre{overflow:auto}
body{font-family:system-ui,-apple-system,sans-serif;margin:0;color:var(--text);display:flex;height:100vh;height:100dvh;overflow:hidden;background:var(--ink);-webkit-text-size-adjust:100%}
body:before{content:"";position:fixed;inset:0;pointer-events:none;background:url(/tower.webp?v=all11) center 28%/cover no-repeat;opacity:.2;filter:saturate(.9) brightness(1.35)}
body:after{content:"";position:fixed;inset:0;pointer-events:none;background:linear-gradient(100deg,rgba(250,243,234,.97) 0%,rgba(250,243,234,.9) 42%,rgba(250,240,226,.68) 78%,rgba(250,243,234,.88)),linear-gradient(to top,var(--ink),transparent 45%)}
.serif{font-family:Georgia,"Iowan Old Style",serif}
#welcome{position:fixed;inset:0;z-index:30;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;text-align:center;transition:opacity .45s;background:var(--ink)}
#welcome.gone{opacity:0;pointer-events:none}
#welcome img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;object-position:center 30%;filter:brightness(1.18) saturate(.95)}
#welcome .veil{position:absolute;inset:0;background:linear-gradient(to bottom,rgba(250,243,234,.25),transparent 35%,rgba(250,243,234,.88) 72%,var(--ink))}
#welcome .inner{position:relative;padding:0 22px calc(8dvh + env(safe-area-inset-bottom));width:100%;max-width:640px}
.kicker{letter-spacing:.32em;font-size:11px;color:var(--ember);font-weight:700;text-transform:uppercase}
#welcome h1{font-size:clamp(38px,7vw,58px);line-height:1.05;margin:12px 0 10px;font-weight:500}
#welcome p{color:#5d4632;line-height:1.55;margin:0 auto 24px;max-width:520px}
.btn{background:var(--ember);color:#fff;border:0;border-radius:999px;padding:12px 26px;font-weight:700;cursor:pointer;font-size:14px}
.btn:hover{filter:brightness(1.1)} .btn.ghost{background:var(--panel2);color:var(--text);border:1px solid var(--line)}
.btn.small{padding:7px 13px;font-size:12.5px}
.honest{margin-top:14px;font-size:12.5px;color:var(--muted)}
nav{position:relative;z-index:2;width:222px;flex:0 0 222px;padding:18px 12px;display:flex;flex-direction:column;gap:2px;overflow:auto;background:linear-gradient(to right,rgba(250,243,234,.95),rgba(250,243,234,.6) 82%,transparent)}
.brand{display:flex;gap:10px;align-items:center;padding:2px 8px 8px}
.brand .dot{width:30px;height:30px;border-radius:50% 50% 50% 6px;background:linear-gradient(145deg,var(--ember),#9c3f1d);display:grid;place-items:center;font-family:Georgia,serif}
.brand b{font-size:19px}.brand small{display:block;color:var(--muted);font-size:11px}
.group{font-size:10px;letter-spacing:.24em;text-transform:uppercase;color:var(--muted);padding:15px 9px 5px}
nav a{display:flex;gap:10px;align-items:center;color:var(--muted);font-size:14px;padding:8px 9px;border-radius:10px;cursor:pointer}
nav a:hover{background:var(--panel);color:var(--text)} nav a.on{color:var(--text);background:var(--panel2);box-shadow:inset 2px 0 0 var(--ember)}
nav a svg{width:16px;height:16px;flex:0 0 16px} nav .sp{flex:1}
#status{font-size:11.5px;color:var(--muted);padding:8px 9px;line-height:1.5}
#status i{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--mint);margin-right:6px}
main{position:relative;z-index:1;flex:1 1 auto;display:flex;flex-direction:column;min-width:0;min-height:0}
#topbar{display:grid;grid-template-columns:52px 1fr auto;align-items:start;gap:8px;padding:12px 14px 4px;position:relative;z-index:3;max-width:820px;width:100%;margin:0 auto}
#topbar .who{display:flex;flex-direction:column;align-items:center;gap:0;min-width:0;justify-self:center}
#topbar .namepill{margin-top:-11px;position:relative;z-index:2;background:rgba(46,42,38,.92);color:#fff;border-radius:999px;padding:3px 14px 4px;font-size:13.5px;font-weight:600;white-space:nowrap;box-shadow:0 4px 14px rgba(60,35,15,.25)}
#topstatus{color:var(--muted);font-size:11px;margin-top:3px;white-space:nowrap}
#topbar .icons{display:flex;gap:2px;flex:0 0 auto;background:rgba(255,252,247,.92);border:1px solid var(--line);border-radius:999px;padding:4px;box-shadow:0 6px 18px rgba(120,70,30,.12)}
#menubtn{width:48px;height:48px;border-radius:50%;background:rgba(255,252,247,.92);border:1px solid var(--line);box-shadow:0 6px 18px rgba(120,70,30,.12)}
.iconbtn{width:38px;height:38px;border-radius:50%;border:1px solid transparent;background:transparent;color:var(--text);display:grid;place-items:center;cursor:pointer;padding:0}
.iconbtn:hover{background:var(--panel2);border-color:var(--line)}
.iconbtn svg{width:19px;height:19px}
.iconbtn.live{background:var(--ember);color:#fff}
.avatar{position:relative;width:62px;height:62px;flex:0 0 62px;border-radius:50%;background:radial-gradient(circle at 35% 28%,#ffe3ba,#f59a4e 42%,#d95f26 72%,#8a3413);box-shadow:0 0 0 3px rgba(217,95,38,.16),0 8px 20px rgba(194,78,29,.35);animation:emberFloat 3.4s ease-in-out infinite}
.avatar:before{content:"";position:absolute;inset:-5px;border-radius:50%;border:1.5px solid rgba(217,95,38,.35);animation:emberPulse 2.6s ease-out infinite}
.avatar .eye{position:absolute;top:24px;width:4.5px;height:6px;border-radius:99px;background:#3a1c0c;animation:emberBlink 4.6s infinite}
.avatar .eye.l{left:19px}.avatar .eye.r{right:19px}
.avatar .mouth{position:absolute;left:50%;top:36px;width:13px;height:7px;border-bottom:2.5px solid #3a1c0c;border-radius:0 0 99px 99px;transform:translateX(-50%)}
.avatar .spark{position:absolute;inset:-8px;animation:emberOrbit 7s linear infinite}
.avatar .spark i{position:absolute;top:0;left:50%;width:5px;height:5px;border-radius:50%;background:#f59a4e;box-shadow:0 0 8px #f59a4e}
.avatar.listening{animation-duration:1.1s}
.avatar.talking{animation:emberTalk .55s ease-in-out infinite}
@keyframes emberFloat{0%,100%{transform:translateY(0)}50%{transform:translateY(-3px)}}
@keyframes emberPulse{0%{transform:scale(.92);opacity:.9}100%{transform:scale(1.18);opacity:0}}
@keyframes emberBlink{0%,92%,100%{transform:scaleY(1)}95%{transform:scaleY(.12)}}
@keyframes emberOrbit{to{transform:rotate(360deg)}}
@keyframes emberTalk{0%,100%{transform:scale(1)}50%{transform:scale(1.07)}}
@media(prefers-reduced-motion:reduce){.avatar,.avatar:before,.avatar .eye,.avatar .spark{animation:none}}
#menu{position:fixed;inset:0;z-index:25;background:rgba(90,55,25,.32);display:none}
#menu.open{display:block}
#menu .sheet{position:absolute;top:calc(70px + env(safe-area-inset-top));left:12px;width:min(300px,calc(100vw - 24px));background:rgba(255,252,247,.98);border:1px solid var(--line);border-radius:20px;padding:10px;box-shadow:0 24px 60px rgba(120,70,30,.28)}
#menu .sheet a{display:flex;gap:11px;align-items:center;padding:11px 12px;border-radius:13px;color:var(--text);cursor:pointer;font-size:15px}
#menu .sheet a:hover{background:var(--panel2)}
#menu .sheet svg{width:18px;height:18px;color:var(--ember)}
.wrap{flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden;-webkit-overflow-scrolling:touch;touch-action:pan-y;overscroll-behavior:contain;padding:30px 20px 18px;width:100%;max-width:820px;margin:0 auto;scrollbar-width:thin}
.viewhead{margin:4px 2px 18px}.viewhead h2{font-family:Georgia,serif;font-weight:500;font-size:clamp(27px,4.5vw,38px);margin:5px 0 6px}
.viewhead p{color:var(--muted);margin:0;line-height:1.55;max-width:620px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(230px,100%),1fr));gap:12px}
.card{background:linear-gradient(160deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:18px 18px 18px 5px;padding:15px 16px;margin:0 0 12px;backdrop-filter:blur(10px);line-height:1.55;font-size:14px;min-width:0;overflow-wrap:anywhere}
.card h3{margin:2px 0 6px;font-size:15.5px}.card .muted,.muted{color:var(--muted)}
.card .meta{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--ember);font-weight:700}
.card .row{display:flex;gap:8px;flex-wrap:wrap;margin-top:11px;align-items:center}
.pill{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:3px 10px;font-size:11.5px;color:var(--muted)}
.pill.open{color:var(--mint);border-color:rgba(31,122,85,.4)}
.empty{border:1px dashed rgba(226,112,58,.45);background:rgba(226,112,58,.06)}
input,textarea,select{width:100%;background:rgba(255,255,255,.78);border:1px solid var(--line);color:var(--text);border-radius:12px;padding:11px 13px;font:inherit;font-size:14px;margin:5px 0}
input:focus,textarea:focus{outline:none;border-color:var(--ember)}
form.inline{display:flex;gap:8px;flex-wrap:wrap}form.inline input{flex:1 1 160px;min-width:0;margin:0}form.inline .btn{flex:0 0 auto}
.progress{height:6px;background:rgba(143,163,179,.18);border-radius:99px;overflow:hidden;margin:10px 0}
.progress i{display:block;height:100%;background:linear-gradient(to right,var(--ember),var(--mint))}
#log{display:flex;flex-direction:column}
.hero{padding:8dvh 4px 26px}.hero h2{font-family:Georgia,serif;font-weight:500;font-size:clamp(32px,6vw,50px);line-height:1.08;margin:8px 0}
.hero p{color:#5d4632;line-height:1.6;max-width:560px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:18px}
.chip{background:var(--panel);border:1px solid var(--line);color:var(--text);border-radius:999px;padding:8px 14px;cursor:pointer;font-size:13px}
.chip:hover{border-color:var(--ember)}
.msg{margin:7px 0;max-width:84%;padding:12px 16px;border-radius:22px;white-space:pre-wrap;line-height:1.58;font-size:15px;overflow-wrap:anywhere;backdrop-filter:blur(8px)}
.me{background:linear-gradient(145deg,#1a8cff,#0070e8);color:#fff;margin-left:auto;border-radius:22px}
.ai{background:#2e2a26;color:#f7f1e8;border:1px solid rgba(46,42,38,.6);border-radius:22px}
.route{font-size:11px;color:var(--muted);margin:1px 5px 9px}
.msg img,.msg video{max-width:100%;border-radius:12px;display:block;margin-top:8px}.msg a{color:#b44a1e}
.typing i{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--ember);margin-right:4px;animation:blink 1s infinite}
.typing i:nth-child(2){animation-delay:.18s}.typing i:nth-child(3){animation-delay:.36s}
@keyframes blink{0%,100%{opacity:.25}50%{opacity:1}}
#composer{flex:0 0 auto;padding:10px 16px calc(14px + env(safe-area-inset-bottom));max-width:820px;width:100%;margin:0 auto}
#composer .box{display:flex;gap:4px;align-items:flex-end;background:rgba(255,252,247,.97);box-shadow:0 8px 28px rgba(120,70,30,.14);border:1px solid var(--line);border-radius:999px;padding:6px 8px;backdrop-filter:blur(12px)}
#composer textarea{flex:1 1 auto;min-width:0;width:auto;border:0;background:none;resize:none;max-height:130px;margin:0;padding:9px 10px;font-size:16px;line-height:1.35}
#composer button{display:grid;place-items:center;flex:0 0 auto;white-space:nowrap;border-radius:999px;border:0;cursor:pointer;font-weight:700;padding:10px;background:var(--ember);color:#fff}
#composer button.ghost{background:transparent;color:var(--text);border:0;padding:10px}
#attachname{font-size:12px;color:var(--muted);padding:0 10px 6px;display:none}
@media(max-width:680px){
 body{flex-direction:column}
 main{order:1;width:100%}
 nav{order:2;width:calc(100% - 20px);margin:0 auto calc(8px + env(safe-area-inset-bottom));flex:0 0 auto;flex-direction:row;overflow:hidden;gap:2px;padding:6px;background:rgba(255,252,247,.97);border:1px solid var(--line);border-radius:999px;box-shadow:0 10px 30px rgba(120,70,30,.16)}
 .brand,.group,#status,nav .sp,#install{display:none!important}
 nav a{flex:1 1 0;min-width:0;flex-direction:column;gap:2px;font-size:10px;line-height:1.15;padding:9px 1px;white-space:nowrap;overflow:hidden;text-align:center;border-radius:999px}
 nav a[data-view=search],nav a[data-view=memory],nav a[data-view=rooms],nav a[data-view=caps]{display:none}
 nav a span{max-width:100%;overflow:hidden;text-overflow:ellipsis}
 nav a svg{width:19px;height:19px;flex:0 0 19px}
 nav a.on{background:#2e2a26;color:#fff;box-shadow:none}
 #topbar{padding:calc(10px + env(safe-area-inset-top)) 12px 2px}
 .iconbtn{width:38px;height:38px}
 .wrap{padding:14px 14px 10px}.msg{max-width:92%}
 .hero{padding:3dvh 2px 18px}.hero h2{font-size:clamp(30px,9vw,42px)}
 #welcome h1{font-size:clamp(34px,11vw,52px)}
 #welcome .inner{padding:0 20px calc(7dvh + env(safe-area-inset-bottom))}
 input,textarea,select{font-size:16px}
 #composer{padding:6px 10px 8px}
 #composer .box{gap:5px;padding:6px;border-radius:22px}
 #composer button{padding:9px 13px;font-size:14px}
 #composer button.ghost{padding:9px 10px}
 #composer #mic{padding:9px 9px;font-size:13px}
 .chip{padding:8px 12px;font-size:12.5px}
 .card{padding:14px}
}
</style></head><body>
<div id="welcome"><img src="/tower.webp?v=all11" alt="A glowing ember before a dark tower">
<div class="veil"></div><div class="inner"><div class="kicker">Dovaria AI</div>
<h1 class="serif">Awake in the tower.</h1>
<p>Talk in fragments. It expands them, remembers per person, and keeps open loops until proof closes them.</p>
<button class="btn" id="enter">Enter</button>
<div class="honest">Still being built. Free routes only, so it may wake slowly.</div></div></div>
<nav id="nav"></nav>
<main><div id="topbar">
<button class="iconbtn" id="menubtn" title="Menu" aria-label="Menu"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 8h16M4 16h16"/></svg></button>
<div class="who"><span class="avatar" id="avatar"><span class="spark"><i></i></span><i class="eye l"></i><i class="eye r"></i><i class="mouth"></i></span><span class="namepill">Dovaria AI</span><span id="topstatus">Awake in the tower</span></div>
<div class="icons">
<button class="iconbtn" id="callbtn" title="Voice call" aria-label="Voice call"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.13.96.36 1.9.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.91.34 1.85.57 2.81.7A2 2 0 0 1 22 16.92z"/></svg></button>
<button class="iconbtn" id="giftbtn" title="Ideas" aria-label="Ideas"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="8" width="18" height="4"/><path d="M12 8v13M5 12v9h14v-9"/><path d="M7.5 8a2.5 2.5 0 0 1 0-5C11 3 12 8 12 8s1-5 4.5-5a2.5 2.5 0 0 1 0 5"/></svg></button>
</div></div>
<div id="menu"><div class="sheet" id="menusheet"></div></div>
<div class="wrap" id="wrap"></div>
<div id="composer"><div id="attachname"></div><div class="box">
<input type="file" id="file" style="display:none">
<button type="button" class="ghost" id="attach" title="Attach image or file" aria-label="Attach image or file"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg></button>
<textarea id="i" rows="1" placeholder="Message"></textarea>
<button type="button" class="ghost" id="mic" title="Dictate" aria-label="Dictate"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><path d="M12 19v3"/></svg></button>
<button type="button" id="sendbtn" title="Send" aria-label="Send"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg></button></div></div>
</main>
<script>
const wrap=document.getElementById('wrap'),inp=document.getElementById('i');
const person=localStorage.getItem('dovaria_person')||('p'+Math.random().toString(36).slice(2));
localStorage.setItem('dovaria_person',person);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const linkify=s=>esc(s).replace(/(https?:\/\/[^\s<]+)/g,'<a href="$1" target="_blank" rel="noopener">$1</a>');
const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}):'';
async function api(path,opts){const r=await fetch(path,opts);let j={};try{j=await r.json()}catch(e){}
 if(!r.ok)throw new Error(j.error||j.reply||('Request failed '+r.status));return j}
const post=(path,body)=>api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({person_id:person,...body})});
const ICONS={search:'<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',chat:'<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',feed:'<path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/>',ideas:'<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.4 1 2.3h6c0-.9.4-1.8 1-2.3A7 7 0 0 0 12 2z"/>',goals:'<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',memory:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',rooms:'<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/>',account:'<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6 8-6s8 2 8 6"/>',caps:'<path d="M12 2l2.4 4.9L20 8l-4 3.9.9 5.6L12 14.9 7.1 17.5 8 11.9 4 8l5.6-1.1z"/>'};
const NAV=[['Talk',[['chat','Chat'],['search','Search']]],['Yours',[['feed','Feed'],['ideas','Ideas'],['goals','Goals'],['memory','Memory']]],['Together',[['rooms','Rooms']]],['System',[['account','Account'],['caps','Abilities']]]];
let view='chat',chatStarted=false;
const nav=document.getElementById('nav');
nav.innerHTML='<div class="brand"><span class="dot">D</span><span><b class="serif">Dovaria AI</b><small>Awake in the tower</small></span></div>'+
 NAV.map(([g,items])=>'<div class="group">'+g+'</div>'+items.map(([v,label])=>
 '<a data-view="'+v+'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'+ICONS[v]+'</svg><span>'+label+'</span></a>').join('')).join('')+
 '<div class="sp"></div><div id="status"><i></i><span id="statustext">Checking the tower</span></div>'+
 '<button class="btn ghost small" id="install" style="display:none">Install app</button>';
nav.querySelectorAll('a').forEach(a=>a.onclick=()=>go(a.dataset.view));
function head(kicker,title,sub){return '<div class="viewhead"><div class="kicker">'+esc(kicker)+'</div><h2>'+esc(title)+'</h2><p>'+esc(sub)+'</p></div>'}
function loading(title){wrap.innerHTML=head('Dovaria AI',title,'Opening this room of the tower.')+'<div class="card typing"><i></i><i></i><i></i></div>'}
function fail(e){wrap.innerHTML+='<div class="card empty"><h3>That did not load</h3><span class="muted">'+esc(e.message||e)+'. The free host may be waking. Try again in a moment.</span><div class="row"><button class="btn small" onclick="go(view)">Try again</button></div></div>'}
async function go(v){view=v;nav.querySelectorAll('a').forEach(a=>a.classList.toggle('on',a.dataset.view===v));
 document.getElementById('composer').style.display=v==='chat'?'block':'none';
 ({chat:showChat,search:showSearch,feed:showFeed,ideas:showIdeas,goals:showGoals,memory:showMemory,rooms:showRooms,account:showAccount,caps:showCaps}[v]||showChat)();
 wrap.scrollTop=0}
/* ---------- Chat ---------- */
function showChat(){if(chatStarted)return;
 wrap.innerHTML='<div id="log"><div class="hero"><div class="kicker">Inside the tower</div>'+
 '<h2>Hey, I\'m Dovaria AI.</h2><p>Your agent in the tower. Talk to me in fragments, I expand them. I remember what matters for you only, I check before I conclude, and I keep loops open until proof closes them. Work or just talk, both fine. What is on your mind?</p>'+
 '<div class="chips">'+['Search for what changed in AI today','Weather in Southfield','Draw a tower at night','Add goal: finish one thing today','What do you remember about me?'].map(s=>'<button class="chip" data-say="'+esc(s)+'">'+esc(s)+'</button>').join('')+'</div></div></div>';
 wrap.querySelectorAll('[data-say]').forEach(b=>b.onclick=()=>send(b.dataset.say));}
function addMsg(t,c,route,attachments){chatStarted=true;const hero=wrap.querySelector('.hero');if(hero)hero.remove();
 let log=document.getElementById('log');if(!log){wrap.innerHTML='<div id="log"></div>';log=document.getElementById('log')}
 const d=document.createElement('div');d.className='msg '+c;d.innerHTML=linkify(t);
 (attachments||[]).forEach(a=>{if(a.kind==='image'){const i=document.createElement('img');i.src=a.url;i.alt='Generated image';d.appendChild(i)}
  if(a.kind==='audio'){const au=document.createElement('audio');au.controls=true;au.src=a.url;d.appendChild(au)}
  if(a.kind==='video'){const vd=document.createElement('video');vd.controls=true;vd.src=a.url;d.appendChild(vd)}
  const l=document.createElement('a');l.href=a.url;l.download=a.filename||'';l.textContent='Download '+(a.filename||'file');
  const w=document.createElement('div');w.appendChild(l);d.appendChild(w)});
 log.appendChild(d);
 if(route){const r=document.createElement('div');r.className='route';r.textContent=route;log.appendChild(r)}
 wrap.scrollTop=wrap.scrollHeight;return d}
let sending=false;
async function send(t,attachment){if(sending)return;sending=true;view='chat';
 nav.querySelectorAll('a').forEach(a=>a.classList.toggle('on',a.dataset.view==='chat'));
 document.getElementById('composer').style.display='block';showChat();
 addMsg(t||('[file] '+(attachment?attachment.name:'')),'me');
 const wait=addMsg('','ai');wait.innerHTML='<span class="typing"><i></i><i></i><i></i></span> Working in the tower';
 const started=Date.now();
 try{const payload={person_id:person,message:t};if(attachment)payload.attachment=attachment;
  const j=await api('/talk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  wait.remove();addMsg(j.reply,'ai',j.route?('via '+j.route+(j.revised?' · critic-checked':'')+' · '+Math.max(1,Math.round((Date.now()-started)/1000))+'s'):'',j.attachments);
  sending=false;return j.reply}
 catch(e){wait.remove();addMsg('I could not reach my server just now: '+e.message+'. Nothing was sent anywhere else. Try again in a moment.','ai');sending=false;return ''}}
function submitChat(){const t=inp.value.trim();if(!t)return;inp.value='';inp.style.height='auto';send(t)}
document.getElementById('sendbtn').onclick=submitChat;
inp.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submitChat()}});
inp.addEventListener('input',()=>{inp.style.height='auto';inp.style.height=Math.min(130,inp.scrollHeight)+'px'});
const fileInput=document.getElementById('file');
document.getElementById('attach').onclick=()=>fileInput.click();
fileInput.onchange=()=>{const f=fileInput.files[0];if(!f)return;
 if(f.size>4*1024*1024){addMsg('That file is over 4 MB, so I did not send it.','ai');return}
 const an=document.getElementById('attachname');an.style.display='block';an.textContent='Attaching '+f.name+' ('+Math.round(f.size/1024)+' KB)';
 const reader=new FileReader();
 reader.onload=()=>{an.style.display='none';send(inp.value.trim(),{name:f.name,data_base64:String(reader.result).split(',')[1]});inp.value=''};
 reader.readAsDataURL(f);fileInput.value=''};
document.getElementById('mic').onclick=()=>{const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
 if(!SR){addMsg('Voice input is not supported in this browser. Type instead, or open Dovaria AI in Chrome.','ai');return}
 const rec=new SR();rec.lang='en-US';inp.placeholder='Listening...';
 rec.onresult=async e=>{inp.placeholder='Message';const reply=await send(e.results[0][0].transcript);
  if(reply&&window.speechSynthesis)speechSynthesis.speak(new SpeechSynthesisUtterance(reply.slice(0,600)))};
 rec.onerror=()=>{inp.placeholder='Message';addMsg('I did not catch that. Tap Voice and try again, or type it.','ai')};
 rec.start()};
/* ---------- Top bar: menu, search, settings, voice call ---------- */
const avatar=document.getElementById('avatar'),topstatus=document.getElementById('topstatus');
const menu=document.getElementById('menu');
document.getElementById('menusheet').innerHTML=NAV.flatMap(([g,items])=>items).map(([v,label])=>
 '<a data-view="'+v+'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'+ICONS[v]+'</svg>'+label+'</a>').join('');
document.getElementById('menubtn').onclick=e=>{e.stopPropagation();menu.classList.toggle('open')};
menu.onclick=e=>{const a=e.target.closest('a');menu.classList.remove('open');if(a)go(a.dataset.view)};
document.getElementById('giftbtn').onclick=()=>go('ideas');
let callActive=false,callRec=null;
function setCall(on){callActive=on;document.getElementById('callbtn').classList.toggle('live',on);
 avatar.classList.toggle('listening',on);if(!on)avatar.classList.remove('talking');
 topstatus.textContent=on?'On a call, listening':'Awake in the tower';
 if(!on){if(callRec)try{callRec.stop()}catch(e){} if(window.speechSynthesis)speechSynthesis.cancel()}}
function callListen(){if(!callActive)return;const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
 callRec=new SR();callRec.lang='en-US';
 callRec.onresult=async e=>{const reply=await send(e.results[0][0].transcript);
  if(!callActive)return;
  if(reply&&window.speechSynthesis){avatar.classList.add('talking');
   const u=new SpeechSynthesisUtterance(reply.slice(0,700));
   u.onend=()=>{avatar.classList.remove('talking');callListen()};
   u.onerror=()=>{avatar.classList.remove('talking');callListen()};
   speechSynthesis.speak(u)}else callListen()};
 callRec.onerror=e=>{if(callActive&&e.error==='no-speech')callListen();
  else if(callActive){setCall(false);addMsg('The call dropped: '+(e.error||'microphone error')+'. Tap the call icon to try again.','ai')}};
 try{callRec.start()}catch(e){}}
document.getElementById('callbtn').onclick=()=>{if(callActive){setCall(false);return}
 const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
 if(!SR){addMsg('Voice calls need speech recognition, which this browser does not offer. Chrome has it. Typing works everywhere.','ai');return}
 go('chat');setCall(true);callListen()};
/* ---------- Search ---------- */
function showSearch(){wrap.innerHTML=head('Talk','Search','Real web search through free routes, relevance filtered. Junk is refused, sources stay attached.')+
 '<div class="card"><form class="inline" id="sf"><input id="sq" placeholder="What should I look up?" autocomplete="off"><button class="btn">Search</button></form>'+
 '<div class="chips">'+['AI news today','Solana perps funding explained','QNX 8.0 developer challenge','Southfield Michigan weather this week'].map(s=>'<button class="chip" data-q="'+esc(s)+'">'+esc(s)+'</button>').join('')+'</div></div><div id="sresults"></div>';
 const run=async q=>{if(!q)return;const box=document.getElementById('sresults');
  box.innerHTML='<div class="card typing"><i></i><i></i><i></i> Searching the open web</div>';
  try{const j=await post('/talk',{message:'search for '+q});
   box.innerHTML='<div class="card"><div class="meta">Results · via '+esc(j.route||'search')+'</div><div style="white-space:pre-wrap;margin-top:8px">'+linkify(j.reply)+'</div>'+
   '<div class="row"><button class="btn ghost small" id="sask">Ask Dovaria about this</button></div></div>';
   document.getElementById('sask').onclick=()=>send('About those search results for "'+q+'", what matters most?')}
  catch(e){box.innerHTML='<div class="card empty"><h3>Search did not answer</h3><span class="muted">'+esc(e.message)+'</span></div>'}};
 document.getElementById('sf').onsubmit=e=>{e.preventDefault();run(document.getElementById('sq').value.trim())};
 wrap.querySelectorAll('[data-q]').forEach(b=>b.onclick=()=>{document.getElementById('sq').value=b.dataset.q;run(b.dataset.q)});
 document.getElementById('sq').focus()}
/* ---------- Feed ---------- */
async function showFeed(){loading('Feed');
 try{const j=await api('/api/feed/home?person_id='+encodeURIComponent(person));
  let h=head('Yours','Feed','Your tower briefing: weather, open loops, recent activity, and a feed you can steer. Generated from your own data, never invented.');
  if(j.weather)h+='<div class="card"><div class="meta">Weather · '+esc(j.weather.place)+'</div><h3 class="serif" style="font-size:24px">'+esc(j.weather.summary)+'</h3><span class="muted">'+esc(j.weather.detail)+'</span></div>';
  else h+='<div class="card empty"><div class="meta">Weather</div><h3>Where should I watch the sky?</h3><span class="muted">Set your place once and every Feed opens with its weather.</span><form class="inline" id="locf" style="margin-top:11px"><input id="loc" placeholder="City, for example Southfield"><button class="btn small">Set place</button></form></div>';
  h+='<div class="card"><div class="meta">Feed prompt</div><h3>Steer your feed</h3><span class="muted">Tell it what to carry. Generating builds a real card from your loops, memory, ideas, and weather.</span>'+
   '<textarea id="fprompt" rows="2" placeholder="For example: overnight changes, my open loops, one idea worth pushing">'+esc(j.prompt||'')+'</textarea>'+
   '<div class="row"><button class="btn small" id="fgen">Generate feed card</button><span class="muted" id="fgenstate"></span></div></div>';
  if(j.open_loops.length)h+='<div class="card"><div class="meta">Open loops · '+j.open_loops.length+'</div>'+
   j.open_loops.map(t=>'<h3>'+esc(t.title)+'</h3><span class="pill open">'+esc(t.kind)+' · open</span>'+(t.due_at?' <span class="pill">due '+esc(when(t.due_at))+'</span>':'')).join('<hr style="border-color:var(--line);opacity:.4">')+
   '<div class="row"><button class="btn ghost small" onclick="go(\'goals\')">Work the loops</button></div></div>';
  if(j.ideas.length)h+='<div class="card"><div class="meta">Ideas worth pushing</div>'+j.ideas.map(i=>'<h3>'+esc(i.title)+'</h3><span class="muted">'+esc(i.body||'')+'</span>').join('')+
   '<div class="row"><button class="btn ghost small" onclick="go(\'ideas\')">Open Ideas</button></div></div>';
  if(j.notifications.length)h+='<div class="card"><div class="meta">Recent activity</div>'+j.notifications.map(n=>'<h3>'+esc(n.title)+'</h3><span class="muted">'+esc(n.body||'')+' · '+esc(when(n.created_at))+'</span>').join('')+
   '<div class="row"><button class="btn ghost small" id="seen">Mark seen</button></div></div>';
  h+='<div class="viewhead" style="margin-top:22px"><h2 style="font-size:24px">Feed cards</h2></div>';
  h+=j.items.length?j.items.map(i=>'<article class="card"><div class="meta">'+esc(i.source||'Feed')+' · '+esc(when(i.created_at))+'</div><h3>'+esc(i.title)+'</h3><div class="muted" style="white-space:pre-wrap">'+linkify(i.body||'')+'</div></article>').join('')
   :'<div class="card empty"><h3>No cards yet, and that is honest</h3><span class="muted">Generate one above, or add the first card yourself below. Nothing here is prefilled with fake news.</span></div>';
  h+='<div class="card"><div class="meta">Add a card</div><input id="ft" placeholder="Title"><textarea id="fb" rows="2" placeholder="What should this card carry?"></textarea><div class="row"><button class="btn small" id="fadd">Add to feed</button></div></div>';
  wrap.innerHTML=h;
  const locf=document.getElementById('locf');
  if(locf)locf.onsubmit=async e=>{e.preventDefault();await post('/api/feed/location',{place:document.getElementById('loc').value});showFeed()};
  document.getElementById('fgen').onclick=async()=>{const st=document.getElementById('fgenstate');st.textContent='Generating from your tower...';
   try{await post('/api/feed/generate',{prompt:document.getElementById('fprompt').value});showFeed()}
   catch(e){st.textContent='Could not generate: '+e.message}};
  const seen=document.getElementById('seen');if(seen)seen.onclick=async()=>{await post('/api/notifications/seen',{});showFeed()};
  document.getElementById('fadd').onclick=async()=>{const t=document.getElementById('ft').value.trim();if(!t)return;
   await post('/api/feed',{title:t,body:document.getElementById('fb').value});showFeed()};
 }catch(e){fail(e)}}
/* ---------- Ideas ---------- */
async function showIdeas(){loading('Ideas');
 try{const j=await api('/api/ideas?person_id='+encodeURIComponent(person));
  let h=head('Yours','Ideas','Fragments worth keeping. Each one can be pushed into chat and expanded into the full thing.');
  h+='<div class="card"><div class="meta">Capture</div><input id="it" placeholder="The idea, in one line"><textarea id="ib" rows="2" placeholder="Why it matters, what it could become (optional)"></textarea><div class="row"><button class="btn small" id="iadd">Keep this idea</button></div></div>';
  h+=j.items.length?'<div class="grid">'+j.items.map(i=>'<article class="card"><div class="meta">Idea · '+esc(when(i.created_at))+'</div><h3>'+esc(i.title)+'</h3><span class="muted">'+esc(i.body||'No detail yet. Push it and I will expand it.')+'</span>'+
   '<div class="row"><span class="pill '+(i.status==='open'?'open':'')+'">'+esc(i.status)+'</span>'+
   '<button class="btn small" data-push="'+i.id+'">Expand it</button>'+
   (i.status==='open'?'<button class="btn ghost small" data-done="'+i.id+'">Done</button>':'')+'</div></article>').join('')+'</div>'
   :'<div class="card empty"><h3>No ideas kept yet</h3><span class="muted">Your first fragment goes above. Or say it in chat and I will keep it here.</span></div>';
  wrap.innerHTML=h;
  document.getElementById('iadd').onclick=async()=>{const t=document.getElementById('it').value.trim();if(!t)return;
   await post('/api/ideas',{title:t,body:document.getElementById('ib').value});showIdeas()};
  wrap.querySelectorAll('[data-push]').forEach(b=>b.onclick=()=>{const i=j.items.find(x=>x.id==b.dataset.push);
   send('Expand this idea into a full plan with next steps: '+i.title+(i.body?'. '+i.body:''))});
  wrap.querySelectorAll('[data-done]').forEach(b=>b.onclick=async()=>{await post('/api/ideas/'+b.dataset.done+'/status',{status:'done'});showIdeas()});
 }catch(e){fail(e)}}
/* ---------- Goals ---------- */
async function showGoals(){loading('Goals');
 try{const j=await api('/api/tasks?person_id='+encodeURIComponent(person));
  const open=j.tasks.filter(t=>t.status==='open'),closed=j.tasks.filter(t=>t.status!=='open');
  const pct=j.tasks.length?Math.round(closed.length/j.tasks.length*100):0;
  let h=head('Yours','Goals','Tracked loops. Done means proof, not effort. A missed loop stays visible until you close or kill it.');
  h+='<div class="card"><div class="meta">Closure</div><h3>'+closed.length+' closed · '+open.length+' open</h3><div class="progress"><i style="width:'+pct+'%"></i></div><span class="muted">'+(open.length?'Next step: close the oldest open loop below, with proof.':'Nothing open. Set the next loop below.')+'</span></div>';
  h+='<div class="card"><div class="meta">New loop</div><form class="inline" id="gf"><input id="gt" placeholder="What must get closed?"><select id="gk" style="width:auto"><option value="goal">Goal</option><option value="task">Task</option></select><button class="btn small">Add</button></form></div>';
  h+=open.length?open.map(t=>'<article class="card"><div class="meta">'+esc(t.kind)+' · open'+(t.due_at?' · due '+esc(when(t.due_at)):'')+'</div><h3>'+esc(t.title)+'</h3>'+
   '<span class="muted">Next step: do the smallest real move, then close it with proof.</span>'+
   '<form class="inline" data-close="'+t.id+'" style="margin-top:11px"><input placeholder="Proof it is done"><button class="btn small">Close with proof</button></form>'+
   '<div class="row"><button class="btn ghost small" data-ask="'+t.id+'">Ask Dovaria how</button><button class="btn ghost small" data-del="'+t.id+'">Delete</button></div></article>').join('')
   :'<div class="card empty"><h3>No open loops</h3><span class="muted">That is a clean tower. Add one goal above when you are ready.</span></div>';
  if(closed.length)h+='<div class="viewhead" style="margin-top:22px"><h2 style="font-size:24px">Closed</h2></div>'+
   closed.map(t=>'<article class="card"><div class="meta">'+esc(t.kind)+' · '+esc(t.status)+'</div><h3>'+esc(t.title)+'</h3><span class="muted">'+esc(t.proof||t.detail||'')+'</span></article>').join('');
  wrap.innerHTML=h;
  document.getElementById('gf').onsubmit=async e=>{e.preventDefault();const t=document.getElementById('gt').value.trim();if(!t)return;
   await post('/api/tasks',{title:t,kind:document.getElementById('gk').value});showGoals()};
  wrap.querySelectorAll('[data-close]').forEach(f=>f.onsubmit=async e=>{e.preventDefault();
   const proof=f.querySelector('input').value.trim();if(!proof){f.querySelector('input').focus();return}
   await post('/api/tasks/'+f.dataset.close+'/complete',{proof});showGoals()});
  wrap.querySelectorAll('[data-del]').forEach(b=>b.onclick=async()=>{
   await api('/api/tasks/'+b.dataset.del+'?person_id='+encodeURIComponent(person),{method:'DELETE'});showGoals()});
  wrap.querySelectorAll('[data-ask]').forEach(b=>b.onclick=()=>{const t=open.find(x=>x.id==b.dataset.ask);
   send('Help me close this loop with the smallest real next step: '+t.title)});
 }catch(e){fail(e)}}
/* ---------- Memory ---------- */
async function showMemory(){loading('Memory');
 try{const j=await api('/api/memory?person_id='+encodeURIComponent(person));
  let h=head('Yours','Memory','What I hold for you, and only you. Organized, searchable, exportable, forgettable one by one.');
  h+='<div class="card"><div class="meta">Remember</div><form class="inline" id="mf"><input id="mt" placeholder="Remember that..."><button class="btn small">Keep it</button></form>'+
   '<input id="mq" placeholder="Search your memory" style="margin-top:10px"></div><div id="mlist"></div>';
  h+='<div class="card"><div class="meta">Your copy</div><h3>Export everything</h3><span class="muted">Memory and loops, as one JSON file you own.</span><div class="row"><button class="btn ghost small" id="mexp">Export JSON</button></div></div>';
  wrap.innerHTML=h;
  const render=q=>{const items=j.memories.filter(m=>!q||(m.text+' '+m.kind).toLowerCase().includes(q.toLowerCase()));
   document.getElementById('mlist').innerHTML=items.length?'<div class="grid">'+items.map(m=>'<article class="card"><div class="meta">'+esc(m.kind)+'</div><h3 style="font-size:14.5px">'+esc(m.text)+'</h3>'+
    '<div class="row"><button class="btn ghost small" data-forget="'+m.id+'">Forget this</button></div></article>').join('')+'</div>'
    :'<div class="card empty"><h3>'+(q?'Nothing matches that search':'Nothing stored yet')+'</h3><span class="muted">'+(q?'Try fewer words.':'Tell me one true thing above and I will keep it for you only.')+'</span></div>';
   wrap.querySelectorAll('[data-forget]').forEach(b=>b.onclick=async()=>{
    await api('/api/memory/'+b.dataset.forget+'?person_id='+encodeURIComponent(person),{method:'DELETE'});showMemory()})};
  render('');
  document.getElementById('mq').oninput=e=>render(e.target.value);
  document.getElementById('mf').onsubmit=async e=>{e.preventDefault();const t=document.getElementById('mt').value.trim();if(!t)return;
   await post('/api/memory',{text:t});showMemory()};
  document.getElementById('mexp').onclick=()=>{window.location='/api/memory/export?person_id='+encodeURIComponent(person)};
 }catch(e){fail(e)}}
/* ---------- Rooms ---------- */
async function showRooms(){loading('Rooms');
 try{const j=await api('/api/rooms?person_id='+encodeURIComponent(person));
  let h=head('Together','Rooms','Group spaces inside the tower. Create one, share its invite code, and talk there. Each person keeps their own memory outside the room.');
  h+='<div class="grid"><div class="card"><div class="meta">Start</div><h3>Create a room</h3><form class="inline" id="rc"><input id="rn" placeholder="Room name"><button class="btn small">Create</button></form></div>'+
   '<div class="card"><div class="meta">Join</div><h3>Have an invite code?</h3><form class="inline" id="rj"><input id="ri" placeholder="Invite code"><button class="btn small">Join</button></form><span class="muted" id="rjerr"></span></div></div><div id="rlist"></div>';
  wrap.innerHTML=h;
  const list=document.getElementById('rlist');
  if(!j.items.length)list.innerHTML='<div class="card empty"><h3>No rooms yet</h3><span class="muted">Create the first one above. You will get an invite code to share with whoever belongs in it.</span></div>';
  for(const r of j.items){const m=await api('/api/rooms/'+r.id+'/messages?person_id='+encodeURIComponent(person));
   const d=document.createElement('article');d.className='card';
   d.innerHTML='<div class="meta">Room</div><h3 class="serif" style="font-size:21px">'+esc(r.name)+'</h3>'+
    '<span class="pill">Invite code: '+esc(r.invite_code)+'</span> <button class="btn ghost small" data-copy="'+esc(r.invite_code)+'">Copy code</button>'+
    '<div style="margin-top:12px">'+((m.items||[]).length?m.items.map(x=>'<div class="msg ai" style="max-width:100%"><b>'+esc(x.display||'Member')+'</b><br>'+esc(x.text)+'<div class="route">'+esc(when(x.created_at))+'</div></div>').join('')
     :'<span class="muted">Quiet so far. Say the first thing below.</span>')+'</div>'+
    '<form class="inline" data-post="'+r.id+'" style="margin-top:11px"><input placeholder="Message this room"><button class="btn small">Post</button></form>';
   list.appendChild(d)}
  document.getElementById('rc').onsubmit=async e=>{e.preventDefault();const n=document.getElementById('rn').value.trim();if(!n)return;
   await post('/api/rooms',{name:n});showRooms()};
  document.getElementById('rj').onsubmit=async e=>{e.preventDefault();
   try{await post('/api/rooms/join',{invite_code:document.getElementById('ri').value.trim()});showRooms()}
   catch(err){document.getElementById('rjerr').textContent=err.message}};
  wrap.querySelectorAll('[data-copy]').forEach(b=>b.onclick=()=>{navigator.clipboard&&navigator.clipboard.writeText(b.dataset.copy);b.textContent='Copied'});
  wrap.querySelectorAll('[data-post]').forEach(f=>f.onsubmit=async e=>{e.preventDefault();
   const t=f.querySelector('input').value.trim();if(!t)return;
   await post('/api/rooms/'+f.dataset.post+'/messages',{text:t});showRooms()});
 }catch(e){fail(e)}}
/* ---------- Account ---------- */
async function showAccount(){loading('Account');
 try{const me=await api('/api/me');
  let h=head('System','Account','Your place in the tower. Guest data moves into your account when you create one.');
  if(me.user){h+='<div class="card"><div class="meta">Signed in</div><h3>'+esc(me.user.email)+'</h3>'+
    '<span class="pill open">Storage: '+esc(me.platform.storage)+(me.platform.durable?' · durable':' · ephemeral')+'</span> '+
    '<span class="pill">Push: '+(me.platform.push_configured?'configured':'not configured')+'</span>'+
    '<div class="row"><button class="btn small" id="push">Enable notifications</button><button class="btn ghost small" id="out">Sign out</button></div></div>'}
  else{h+='<div class="card"><div class="meta">Guest</div><h3>You are a guest in this browser</h3><span class="muted">Create an account and your guest memory, loops, and rooms move with you. Nothing is shared with anyone else.</span>'+
    '<input id="ae" type="email" placeholder="Email" autocomplete="email"><input id="ap" type="password" placeholder="Password, 8 characters or more" autocomplete="current-password">'+
    '<div class="row"><button class="btn small" id="reg">Create account</button><button class="btn ghost small" id="login">Sign in</button><span class="muted" id="aerr"></span></div></div>'}
  h+='<div class="card"><div class="meta">Hard lines</div><h3>What never happens here</h3><span class="muted">Free routes only. Nobody else\u2019s private access is duplicated into Dovaria AI. Each person connects only their own accounts. Sending, paying, signing, and deploying need an explicit go.</span></div>';
  wrap.innerHTML=h;
  const auth=path=>async()=>{try{await post(path,{email:document.getElementById('ae').value,password:document.getElementById('ap').value,guest_person_id:person});showAccount()}
   catch(e){document.getElementById('aerr').textContent=e.message}};
  const reg=document.getElementById('reg');if(reg){reg.onclick=auth('/api/auth/register');document.getElementById('login').onclick=auth('/api/auth/login')}
  const out=document.getElementById('out');if(out)out.onclick=async()=>{await post('/api/auth/logout',{});showAccount()};
  const push=document.getElementById('push');if(push)push.onclick=enablePush;
 }catch(e){fail(e)}}
/* ---------- Abilities ---------- */
const EXAMPLES={'Chat with memory':'Help me plan tomorrow','Voice in and out':'Tap Voice in chat','Image generation':'Draw a tower at night','Web search':'Search for AI news today','Read public pages':'Read https://example.com','Documents':'Make a document about my week','Calculator and data tools':'Calculate 17*25+9','Tasks, goals, reminders':'Add goal: finish one thing','Weather, places, maps':'Weather in Southfield','Office files':'Make a spreadsheet of my budget','Code execution':'Run python: print(17+25)','Group rooms':'Open Rooms and create one','Feed, ideas, tracking':'Open Feed and generate a card'};
async function showCaps(){loading('Abilities');
 try{const j=await api('/api/capabilities');
  let h=head('System','Abilities','Plain language. What you can ask for now, what needs your own account or a decision, and what is honestly not built.');
  h+='<div class="card"><form class="inline"><input id="cq" placeholder="Search abilities, for example weather or documents"></form></div><div id="clist"></div>';
  wrap.innerHTML=h;
  const groups=[['Ask me now',j.live,'open'],['Needs your account or a decision',j.needs_account_or_decision,''],['Not built yet',j.not_built,'']];
  const render=q=>{document.getElementById('clist').innerHTML=groups.map(([name,items,cls])=>{
   const shown=items.filter(c=>!q||(c.name+' '+c.detail).toLowerCase().includes(q.toLowerCase()));
   if(!shown.length)return '';
   return '<div class="viewhead" style="margin:20px 2px 10px"><h2 style="font-size:23px">'+esc(name)+'</h2></div><div class="grid">'+
    shown.map(c=>'<article class="card"><span class="pill '+cls+'">'+esc(name)+'</span><h3>'+esc(c.name)+'</h3><span class="muted">'+esc(c.detail)+'</span>'+
    (EXAMPLES[c.name]?'<div class="row"><button class="btn ghost small" data-try="'+esc(EXAMPLES[c.name])+'">Try: '+esc(EXAMPLES[c.name])+'</button></div>':'')+'</article>').join('')+'</div>'}).join('')+
   '<div class="card"><div class="meta">Hard lines</div>'+(j.hard_lines||[]).map(x=>'<span class="pill">'+esc(x)+'</span> ').join('')+'</div>';
   wrap.querySelectorAll('[data-try]').forEach(b=>b.onclick=()=>{const t=b.dataset.try;
    if(t.startsWith('Open '))go(t.includes('Feed')?'feed':'rooms');else if(t.startsWith('Tap '))go('chat');else send(t)})};
  render('');
  document.getElementById('cq').oninput=e=>render(e.target.value);
 }catch(e){fail(e)}}
/* ---------- shell ---------- */
let deferred;window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();deferred=e;
 document.getElementById('install').style.display='block'});
document.getElementById('install').onclick=async()=>{if(deferred){deferred.prompt();await deferred.userChoice;deferred=null}};
async function enablePush(){try{const me=await api('/api/me');
  if(!me.platform.vapid_public_key){addMsg('Push is not configured on the server yet.','ai');return}
  const reg=await navigator.serviceWorker.register('/sw.js');
  if(await Notification.requestPermission()!=='granted'){addMsg('Notification permission was not granted.','ai');return}
  const key=Uint8Array.from(atob(me.platform.vapid_public_key.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
  const sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
  await post('/api/push/subscribe',{subscription:sub.toJSON()});
  addMsg('Notifications enabled on this device.','ai')}
 catch(e){addMsg('Could not enable notifications: '+e.message,'ai')}}
if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js').catch(()=>{});
api('/health').then(j=>{document.getElementById('statustext').textContent='Tower awake · build '+j.build})
 .catch(()=>{document.getElementById('statustext').textContent='Tower waking, free host'});
const welcome=document.getElementById('welcome');
if(sessionStorage.getItem('dovaria_entered'))welcome.style.display='none';
document.getElementById('enter').onclick=()=>{sessionStorage.setItem('dovaria_entered','1');
 welcome.classList.add('gone');setTimeout(()=>welcome.style.display='none',450);if(window.innerWidth>680)inp.focus()};
go('chat');
</script></body></html>
"""

ICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        b'<rect width="100" height="100" rx="20" fill="#faf3ea"/>'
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



def _memory_kind(person, kind):
    prefix = kind + ": "
    for m in AGENT.memory.recall(person, limit=200):
        if m["text"].startswith(prefix):
            return m["text"][len(prefix):]
    return ""


def _weather_card(place):
    if not place:
        return None
    try:
        from .services import weather
        w = weather(place)
        if isinstance(w, dict):
            summary = str(w.get("summary") or w.get("condition") or
                          w.get("description") or "Weather checked")
            detail = str(w.get("detail") or w.get("text") or
                         ", ".join(f"{k}: {v}" for k, v in w.items()
                                   if k not in ("summary", "place")))
        else:
            summary, detail = str(w)[:160], ""
        return {"place": place, "summary": summary[:220],
                "detail": detail[:600]}
    except Exception:
        return {"place": place,
                "summary": "Weather could not be checked just now",
                "detail": "The free weather route did not answer. "
                          "Your place is saved; the next Feed open retries."}


def _feed_home(person):
    tasks = AGENT.tasks.list_all(person)
    return {
        "weather": _weather_card(_memory_kind(person, "location")),
        "prompt": _memory_kind(person, "feed_prompt"),
        "open_loops": [t for t in tasks if t["status"] == "open"][:6],
        "ideas": [i for i in PLATFORM.list_simple("ideas", person)
                  if i.get("status") == "open"][:4],
        "notifications": PLATFORM.notifications(person)[:6],
        "items": PLATFORM.list_simple("feed_items", person),
    }


def _generate_feed_card(person, prompt):
    prompt = (prompt or "").strip()[:500]
    if prompt:
        AGENT.memory.remember(person, "preference", "feed_prompt: " + prompt)
    home = _feed_home(person)
    lines = []
    if prompt:
        lines.append(f"Steered by: {prompt}")
    if home["weather"]:
        lines.append(f"Weather in {home['weather']['place']}: "
                     f"{home['weather']['summary']}. "
                     f"{home['weather']['detail']}".strip())
    if home["open_loops"]:
        lines.append("Open loops: " + "; ".join(
            t["title"] for t in home["open_loops"]))
    else:
        lines.append("Open loops: none. The tower is clean.")
    if home["ideas"]:
        lines.append("Ideas worth pushing: " + "; ".join(
            i["title"] for i in home["ideas"]))
    if home["notifications"]:
        lines.append("Recent activity: " + "; ".join(
            n["title"] for n in home["notifications"][:4]))
    body = "\n".join(lines)
    fid = PLATFORM.add_feed(person, "Tower briefing", body,
                            source="Generated feed")
    return {"id": fid, "title": "Tower briefing", "body": body}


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
        elif path == "/api/feed/home":
            self._json(_feed_home(person))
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
                "background_color": "#faf3ea", "theme_color": "#faf3ea",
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
        if self.path == "/api/feed/generate":
            self._json(_generate_feed_card(person, str(data.get("prompt", ""))), 201)
            return
        if self.path == "/api/feed/location":
            place = str(data.get("place", "")).strip()[:120]
            if not place:
                self._json({"error": "place required"}, 400); return
            AGENT.memory.remember(person, "preference", "location: " + place)
            self._json({"place": place, "weather": _weather_card(place)}, 201)
            return
        if self.path == "/api/memory":
            text = str(data.get("text", "")).strip()[:1000]
            if not text:
                self._json({"error": "text required"}, 400); return
            self._json({"id": AGENT.memory.remember(person, "fact", text)}, 201)
            return
        m_task = re.match(r"^/api/tasks/(\d+)/complete$", self.path)
        if m_task:
            proof = str(data.get("proof", "")).strip()[:1000]
            if not proof:
                self._json({"error": "Done means proof. Say what proves it."}, 400); return
            ok = AGENT.tasks.complete(person, int(m_task.group(1)), proof)
            self._json({"completed": ok}, 200 if ok else 404)
            return
        m_idea = re.match(r"^/api/ideas/(\d+)/status$", self.path)
        if m_idea:
            try:
                ok = PLATFORM.set_simple_status("ideas", person, int(m_idea.group(1)), str(data.get("status", "open")))
            except ValueError as exc:
                self._json({"error": str(exc)}, 400); return
            self._json({"updated": ok}, 200 if ok else 404)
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
