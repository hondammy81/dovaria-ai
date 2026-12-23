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
BUILD = "all1"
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


PAGE = '<!doctype html><html lang="en"><head><meta charset="utf-8">\n<meta name="viewport" content="width=device-width,initial-scale=1">\n<title>Dovaria AI</title>\n<link rel="manifest" href="/manifest.json">\n<meta name="theme-color" content="#0d1117">\n<link rel="icon" href="/icon.svg" type="image/svg+xml">\n<style>\n:root{--ink:#0d1117;--panel:#131a22;--line:#22303d;--text:#e8eef4;--muted:#8fa3b3;--ember:#e2703a}\n*{box-sizing:border-box}\nbody{font-family:system-ui,-apple-system,sans-serif;margin:0;background:var(--ink);color:var(--text);display:flex;height:100dvh}\nnav{width:208px;flex:0 0 208px;border-right:1px solid var(--line);padding:14px 10px;display:flex;flex-direction:column;gap:2px}\n.brand{display:flex;align-items:center;gap:8px;padding:4px 8px 14px;font-weight:700;letter-spacing:.03em}\n.brand .dot{width:22px;height:22px;border-radius:6px;background:var(--ember);color:#fff;display:grid;place-items:center;font-size:13px}\nnav a{display:flex;align-items:center;gap:9px;color:var(--muted);text-decoration:none;font-size:14px;padding:7px 8px;border-radius:8px;cursor:pointer}\nnav a:hover{background:var(--panel);color:var(--text)}\nnav a.on{color:var(--text);background:var(--panel)}\nnav a svg{width:16px;height:16px;flex:0 0 16px}\nnav .sp{flex:1}\nnav button{background:none;border:1px solid var(--line);color:var(--muted);border-radius:8px;padding:7px 8px;font-size:13px;cursor:pointer;text-align:left}\nnav button:hover{color:var(--text);border-color:var(--ember)}\nmain{flex:1;display:flex;flex-direction:column;min-width:0}\n#log{flex:1;overflow:auto;padding:22px 18px;max-width:760px;width:100%;margin:0 auto}\n.msg{margin:8px 0;max-width:82%;padding:9px 13px;border-radius:13px;white-space:pre-wrap;line-height:1.45;font-size:15px;overflow-wrap:anywhere}\n.me{background:var(--ember);color:#fff;margin-left:auto}\n.ai{background:var(--panel)}\n.route{font-size:11px;color:var(--muted);margin:2px 4px 10px}\n.msg img{max-width:100%;border-radius:10px;display:block;margin-top:8px}\n.msg a{color:var(--ember)}\nform{display:flex;gap:8px;padding:12px 14px;max-width:760px;width:100%;margin:0 auto}\ninput[type=text]{flex:1;padding:11px 13px;border-radius:11px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:15px;min-width:0}\ninput:focus{outline:none;border-color:var(--ember)}\nform button{padding:11px 15px;border-radius:11px;border:0;background:var(--ember);color:#fff;font-weight:600;cursor:pointer;font-size:14px}\nform button.ghost{background:var(--panel);color:var(--text);border:1px solid var(--line)}\n#panel{display:none;flex:1;overflow:auto;padding:22px 18px;max-width:760px;width:100%;margin:0 auto}\n#panel h2{font-size:17px;margin:4px 0 12px}\n#panel .card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin:8px 0;font-size:14px;line-height:1.5}\n#panel .card b{display:block}\n#panel .muted{color:var(--muted)}\n#panel button{background:none;border:1px solid var(--line);color:var(--text);border-radius:8px;padding:5px 10px;cursor:pointer;font-size:13px;margin-left:8px}\n#panel button:hover{border-color:var(--ember)}\n@media(max-width:640px){nav{width:56px;flex-basis:56px;padding:14px 6px}nav a span,nav .brand b,nav button span{display:none}nav a{justify-content:center}}\n</style></head><body>\n<nav>\n <div class="brand"><span class="dot">D</span><b>Dovaria AI</b></div>\n <a data-view="search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/></svg><span>Search</span></a>\n <a data-view="chat" class="on"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg><span>Chat</span></a>\n <a data-view="feed"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1" fill="currentColor"/></svg><span>Feed</span></a>\n <a data-view="ideas"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.4 1 2.3h6c0-.9.4-1.8 1-2.3A7 7 0 0 0 12 2z"/></svg><span>Ideas</span></a>\n <a data-view="goals"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></svg><span>Goals</span></a>\n <a data-view="memory"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg><span>Memory</span></a>\n <a data-view="caps"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2l2.4 4.9L20 8l-4 3.9.9 5.6L12 14.9 7.1 17.5 8 11.9 4 8l5.6-1.1z"/></svg><span>Abilities</span></a>\n <div class="sp"></div>\n <button id="install" style="display:none"><span>Install app</span></button>\n</nav>\n<main>\n <div id="log"></div>\n <div id="panel"></div>\n <form id="f"><input type="text" id="i" placeholder="Talk to Dovaria AI" autocomplete="off">\n <input type="file" id="file" style="display:none">\n <button type="button" id="attach" class="ghost" title="Attach image or file">+</button>\n <button type="button" id="mic" class="ghost">Voice</button><button>Send</button></form>\n</main>\n<script>\nconst log=document.getElementById(\'log\'),inp=document.getElementById(\'i\'),panel=document.getElementById(\'panel\');\nconst person=localStorage.getItem(\'dovaria_person\')||(\'p\'+Math.random().toString(36).slice(2));\nlocalStorage.setItem(\'dovaria_person\',person);\nfunction add(t,c,route,attachments){const d=document.createElement(\'div\');d.className=\'msg \'+c;d.textContent=t;\n (attachments||[]).forEach(a=>{if(a.kind===\'image\'){const img=document.createElement(\'img\');img.src=a.url;img.alt=\'Generated image\';d.appendChild(img);}\n  const link=document.createElement(\'a\');link.href=a.url;link.download=a.filename||\'\';link.textContent=\'Download \'+(a.filename||\'file\');\n  const wrap=document.createElement(\'div\');wrap.appendChild(link);d.appendChild(wrap);});\n log.appendChild(d);\n if(route){const r=document.createElement(\'div\');r.className=\'route\';r.textContent=route;log.appendChild(r);}\n log.scrollTop=log.scrollHeight;return d;}\nasync function send(t,attachment){add(t||(\'[file] \'+(attachment?attachment.name:\'\')),\'me\');\n const wait=add(\'Working...\',\'ai\');\n try{const payload={person_id:person,message:t};if(attachment)payload.attachment=attachment;\n  const r=await fetch(\'/talk\',{method:\'POST\',headers:{\'Content-Type\':\'application/json\'},body:JSON.stringify(payload)});\n  const j=await r.json();wait.remove();\n  add(j.reply,\'ai\',j.route?(\'via \'+j.route+(j.revised?\' · critic-checked\':\'\')):\'\',j.attachments);return j.reply;}\n catch(e){wait.remove();add(\'I could not reach my server just now. Try again in a moment.\',\'ai\');return \'\';}}\ndocument.getElementById(\'f\').onsubmit=e=>{e.preventDefault();const t=inp.value.trim();if(t){inp.value=\'\';showChat();send(t);}};\nconst fileInput=document.getElementById(\'file\');\ndocument.getElementById(\'attach\').onclick=()=>fileInput.click();\nfileInput.onchange=()=>{const f=fileInput.files[0];if(!f)return;\n if(f.size>4*1024*1024){add(\'That file is over 4 MB.\',\'ai\');return;}\n const reader=new FileReader();\n reader.onload=()=>{const b64=String(reader.result).split(\',\')[1];\n  send(inp.value.trim(),{name:f.name,data_base64:b64});inp.value=\'\';};\n reader.readAsDataURL(f);fileInput.value=\'\';};\nfunction showChat(){panel.style.display=\'none\';log.style.display=\'block\';}\nfunction card(title,body,actions){const d=document.createElement(\'div\');d.className=\'card\';\n const b=document.createElement(\'b\');b.textContent=title;d.appendChild(b);\n const s=document.createElement(\'span\');s.className=\'muted\';s.textContent=body;d.appendChild(s);\n (actions||[]).forEach(([label,fn])=>{const btn=document.createElement(\'button\');btn.textContent=label;btn.onclick=fn;d.appendChild(btn);});\n panel.appendChild(d);}\nasync function showPanel(view){log.style.display=\'none\';panel.style.display=\'block\';panel.innerHTML=\'\';\n const h=document.createElement(\'h2\');panel.appendChild(h);\n try{\n  if(view===\'goals\'){h.textContent=\'Tasks and goals\';\n   const j=await (await fetch(\'/api/tasks?person_id=\'+encodeURIComponent(person))).json();\n   if(!j.tasks.length)card(\'Nothing open\',\'Say: add task: ... or add goal: ...\');\n   j.tasks.forEach(t=>card((t.kind===\'goal\'?\'Goal \':\'Task \')+t.id+\': \'+t.title,\n    t.status+(t.due_at?\' · due \'+new Date(t.due_at*1000).toLocaleString():\'\'),\n    t.status===\'open\'?[[\'Delete\',async()=>{await fetch(\'/api/tasks/\'+t.id+\'?person_id=\'+encodeURIComponent(person),{method:\'DELETE\'});showPanel(\'goals\');}]]:[]));\n   card(\'Reminder limit\',\'Reminders show here and in chat when due. Phone push is not wired yet.\');}\n  else if(view===\'memory\'){h.textContent=\'Your memory\';\n   const j=await (await fetch(\'/api/memory?person_id=\'+encodeURIComponent(person))).json();\n   if(!j.memories.length)card(\'Nothing stored\',\'Say: remember that ...\');\n   j.memories.forEach(m=>card(\'[\'+m.id+\'] \'+m.kind,m.text,\n    [[\'Forget\',async()=>{await fetch(\'/api/memory/\'+m.id+\'?person_id=\'+encodeURIComponent(person),{method:\'DELETE\'});showPanel(\'memory\');}]]));\n   card(\'Export\',\'Download everything I hold for you.\',\n    [[\'Export JSON\',()=>{window.location=\'/api/memory/export?person_id=\'+encodeURIComponent(person);}]]);}\n  else if(view===\'caps\'){h.textContent=\'Abilities, honestly\';\n   const j=await (await fetch(\'/api/capabilities\')).json();\n   const section=(name,items)=>{const s=document.createElement(\'h2\');s.textContent=name;panel.appendChild(s);\n    items.forEach(c=>card(c.name,c.detail));};\n   section(\'Live now\',j.live);section(\'Needs your account or a decision\',j.needs_account_or_decision);\n   section(\'Not built\',j.not_built);}\n }catch(e){card(\'Could not load\',\'Try again in a moment.\');}}\ndocument.querySelectorAll(\'nav a\').forEach(a=>a.onclick=()=>{\n document.querySelectorAll(\'nav a\').forEach(x=>x.classList.remove(\'on\'));a.classList.add(\'on\');\n const v=a.dataset.view;\n if(v===\'goals\'||v===\'memory\'||v===\'caps\')showPanel(v);\n else{showChat();\n  if(v===\'feed\')send("What\'s open?");\n  else if(v===\'ideas\'){inp.value=\'Give me ideas for \';inp.focus();}\n  else if(v===\'search\'){inp.value=\'Search for \';inp.focus();}\n  else inp.focus();}});\ndocument.getElementById(\'mic\').onclick=()=>{\n const SR=window.SpeechRecognition||window.webkitSpeechRecognition;\n if(!SR){add(\'Voice input is not supported in this browser. Type instead.\',\'ai\');return;}\n const rec=new SR();rec.lang=\'en-US\';\n rec.onresult=async e=>{const t=e.results[0][0].transcript;showChat();const reply=await send(t);\n  if(reply)speechSynthesis.speak(new SpeechSynthesisUtterance(reply));};\n rec.start();};\nlet deferred;window.addEventListener(\'beforeinstallprompt\',e=>{e.preventDefault();deferred=e;\n document.getElementById(\'install\').style.display=\'block\';});\ndocument.getElementById(\'install\').onclick=async()=>{if(deferred){deferred.prompt();await deferred.userChoice;deferred=null;}};\nadd("Dovaria AI here. Talk, tap Voice, attach a file, or ask me to draw, search, calculate, or make a document.",\'ai\');\n</script></body></html>\n'

ICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        b'<rect width="100" height="100" rx="20" fill="#0d1117"/>'
        b'<text x="50" y="68" font-size="58" text-anchor="middle" fill="#e2703a" '
        b'font-family="sans-serif" font-weight="bold">D</text></svg>')

_PERSON_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _person(raw) -> str:
    value = str(raw or "guest")
    return value if _PERSON_RE.match(value) else "guest"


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
        person = _person((qs.get("person_id") or ["guest"])[0])
        if path == "/health":
            self._json({"ok": True, "brain": "live", "build": BUILD})
        elif path == "/api/capabilities":
            report = capability_report()
            report["extensions"] = EXTENSIONS.status()
            self._json(report)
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
        elif path in ("/", "/index.html"):
            self._send(PAGE.encode(), "text/html; charset=utf-8")
        else:
            self._send(b"not found", "text/plain", 404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        person = _person((qs.get("person_id") or ["guest"])[0])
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
        person = _person(data.get("person_id"))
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
    port = int(os.environ.get("PORT", "8791"))
    print(f"Dovaria AI live on 0.0.0.0:{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
