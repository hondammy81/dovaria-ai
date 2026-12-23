"""Dovaria AI live face: chat + voice in the browser, stdlib only, $0.

Standalone. No platform banner, no third-party branding. Voice uses the
browser's own speech recognition and synthesis (Web Speech API), so it
costs nothing and needs no key. The brain reads OPENROUTER_API_KEY from
the environment only; with no key it answers in honest offline mode.

Run: python3 -m dovaria_ai.server   (binds 0.0.0.0:$PORT, default 8791)
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .agent import DovariaAI

AGENT = DovariaAI()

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
nav{width:208px;flex:0 0 208px;border-right:1px solid var(--line);padding:14px 10px;display:flex;flex-direction:column;gap:2px}
.brand{display:flex;align-items:center;gap:8px;padding:4px 8px 14px;font-weight:700;letter-spacing:.03em}
.brand .dot{width:22px;height:22px;border-radius:6px;background:var(--ember);color:#fff;display:grid;place-items:center;font-size:13px}
nav a{display:flex;align-items:center;gap:9px;color:var(--muted);text-decoration:none;font-size:14px;padding:7px 8px;border-radius:8px;cursor:pointer}
nav a:hover{background:var(--panel);color:var(--text)}
nav a.on{color:var(--text);background:var(--panel)}
nav a svg{width:16px;height:16px;flex:0 0 16px}
nav .sp{flex:1}
nav button{background:none;border:1px solid var(--line);color:var(--muted);border-radius:8px;padding:7px 8px;font-size:13px;cursor:pointer;text-align:left}
nav button:hover{color:var(--text);border-color:var(--ember)}
main{flex:1;display:flex;flex-direction:column;min-width:0}
#log{flex:1;overflow:auto;padding:22px 18px;max-width:760px;width:100%;margin:0 auto}
.msg{margin:8px 0;max-width:82%;padding:9px 13px;border-radius:13px;white-space:pre-wrap;line-height:1.45;font-size:15px}
.me{background:var(--ember);color:#fff;margin-left:auto}
.ai{background:var(--panel)}
.route{font-size:11px;color:var(--muted);margin:2px 4px 10px}
form{display:flex;gap:8px;padding:12px 14px;max-width:760px;width:100%;margin:0 auto}
input{flex:1;padding:11px 13px;border-radius:11px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:15px}
input:focus{outline:none;border-color:var(--ember)}
form button{padding:11px 15px;border-radius:11px;border:0;background:var(--ember);color:#fff;font-weight:600;cursor:pointer;font-size:14px}
form button.ghost{background:var(--panel);color:var(--text);border:1px solid var(--line)}
@media(max-width:640px){nav{width:56px;flex-basis:56px;padding:14px 6px}nav a span,nav .brand b,nav button span{display:none}nav a{justify-content:center}}
</style></head><body>
<nav>
 <div class="brand"><span class="dot">D</span><b>Dovaria AI</b></div>
 <a data-view="search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg><span>Search</span></a>
 <a data-view="chat" class="on"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg><span>Chat</span></a>
 <a data-view="feed"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1" fill="currentColor"/></svg><span>Feed</span></a>
 <a data-view="ideas"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.4 1 2.3h6c0-.9.4-1.8 1-2.3A7 7 0 0 0 12 2z"/></svg><span>Ideas</span></a>
 <a data-view="goals"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></svg><span>Goals</span></a>
 <div class="sp"></div>
 <button id="install" style="display:none"><span>Install app</span></button>
</nav>
<main>
 <div id="log"></div>
 <form id="f"><input id="i" placeholder="Talk to Dovaria AI" autocomplete="off">
 <button type="button" id="mic" class="ghost">Voice</button><button>Send</button></form>
</main>
<script>
const log=document.getElementById('log'),inp=document.getElementById('i');
const person=localStorage.getItem('dovaria_person')||('p'+Math.random().toString(36).slice(2));
localStorage.setItem('dovaria_person',person);
function add(t,c,route){const d=document.createElement('div');d.className='msg '+c;d.textContent=t;log.appendChild(d);
 if(route){const r=document.createElement('div');r.className='route';r.textContent=route;log.appendChild(r);}
 log.scrollTop=log.scrollHeight;}
async function send(t){add(t,'me');
 try{const r=await fetch('/talk',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({person_id:person,message:t})});const j=await r.json();
  add(j.reply,'ai',j.route?('via '+j.route+(j.revised?' · critic-checked':'')):'');return j.reply;}
 catch(e){add('I could not reach my server just now. Try again in a moment.','ai');return '';}}
document.getElementById('f').onsubmit=e=>{e.preventDefault();const t=inp.value.trim();if(t){inp.value='';send(t);}};
document.querySelectorAll('nav a').forEach(a=>a.onclick=()=>{
 document.querySelectorAll('nav a').forEach(x=>x.classList.remove('on'));a.classList.add('on');
 const v=a.dataset.view;
 if(v==='goals')send("What's open?");
 else if(v==='feed')send('What is due today?');
 else if(v==='ideas'){inp.value='Give me ideas for ';inp.focus();}
 else if(v==='search'){inp.value='Search and verify: ';inp.focus();}
 else inp.focus();});
document.getElementById('mic').onclick=()=>{
 const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
 if(!SR){add('Voice input is not supported in this browser. Type instead.','ai');return;}
 const rec=new SR();rec.lang='en-US';
 rec.onresult=async e=>{const t=e.results[0][0].transcript;const reply=await send(t);
  if(reply)speechSynthesis.speak(new SpeechSynthesisUtterance(reply));};
 rec.start();};
let deferred;window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();deferred=e;
 document.getElementById('install').style.display='block';});
document.getElementById('install').onclick=async()=>{if(deferred){deferred.prompt();await deferred.userChoice;deferred=null;}};
add("Dovaria AI here. Talk to me, or tap Voice.",'ai');
</script></body></html>"""

ICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        b'<rect width="100" height="100" rx="20" fill="#0d1117"/>'
        b'<text x="50" y="68" font-size="58" text-anchor="middle" fill="#e2703a" '
        b'font-family="sans-serif" font-weight="bold">D</text></svg>')


class Handler(BaseHTTPRequestHandler):
    def _send(self, body: bytes, content_type: str, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send(json.dumps({
                "ok": True,
                # Keyless Kilo/OVH fallbacks answer even with no
                # OpenRouter key, so the brain is live either way.
                "brain": "live",
                "build": "keyless40",
            }).encode(), "application/json")
        elif self.path == "/manifest.json":
            self._send(json.dumps({
                "name": "Dovaria AI", "short_name": "Dovaria",
                "start_url": "/", "display": "standalone",
                "background_color": "#0d1117", "theme_color": "#0d1117",
                "icons": [{"src": "/icon.svg", "sizes": "any",
                           "type": "image/svg+xml"}],
            }).encode(), "application/manifest+json")
        elif self.path == "/icon.svg":
            self._send(ICON, "image/svg+xml")
        elif self.path in ("/", "/index.html"):
            self._send(PAGE.encode(), "text/html; charset=utf-8")
        else:
            self._send(b"not found", "text/plain", 404)

    def do_POST(self):
        if self.path != "/talk":
            self._send(b"not found", "text/plain", 404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._send(json.dumps({"reply": "That message did not parse.",
                                   "route": "error"}).encode(),
                       "application/json", 400)
            return
        result = AGENT.talk(str(data.get("person_id", "guest")),
                            str(data.get("message", "")))
        self._send(json.dumps(result).encode(), "application/json")

    def log_message(self, *args):
        pass


def main():
    port = int(os.environ.get("PORT", "8791"))
    print(f"Dovaria AI live on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
