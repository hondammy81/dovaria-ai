"""Dovaria AI, the protege: brain + memory + tasks + tools, one agent.

Quality bar set by Dammy Dec 22, 2026: as much of Ember's technical fire
as can be given. Method and architecture yes. Dammy's access, accounts,
credentials, and private memory never. Each person grants their own.

Structured tool routing runs before the model: image generation, web
search, page reading, calculator/data, documents, tasks/goals,
memory controls, capabilities. Anything unmatched goes to the brain.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import time

from .brain import ask_partner
from .capabilities import capability_report
from .documents import make_document, store_artifact
from .media import describe_image, generate_image, sniff_image
from .memory_store import MemoryStore
from .tasks import TaskStore
from .tools import (calculate, csv_summary, format_number, json_check,
                    number_stats, sha256_of, word_count)
from .webtools import (SearchQualityError, UnsafeURLError, read_page,
                       web_search)

_REMIND_RE = re.compile(r"\bremind me (?:in (\d+) (minute|hour|day)s? )?to (.+)", re.I)
_REMEMBER_RE = re.compile(r"\bremember (?:that )?(.+)", re.I)
_TASKS_RE = re.compile(r"\b(what('s| is) (open|due)|my tasks|open loops)\b", re.I)
_GREET_RE = re.compile(r"^(hi|hello|hey|yo|good (morning|afternoon|evening))[!. ]*$", re.I)
_NAME_RE = re.compile(r"^(?:i'?m|i am|my name is) ([A-Za-z][A-Za-z' -]{0,30})[!. ]*$", re.I)
_IMAGE_RE = re.compile(
    r"^(?:please )?(?:draw|generate|create|make|paint|render)"
    r"(?: me| us)?(?: an?| the)? (?:image|picture|photo|illustration|artwork)"
    r"(?: of| showing| with)?[: ]+(.+)", re.I)
_DRAW_RE = re.compile(r"^(?:please )?draw (?:me )?(.+)", re.I)
_SEARCH_RE = re.compile(
    r"^(?:please )?(?:search(?: the web| online)?(?: for)?|look up|"
    r"search and verify)[: ]+(.+)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"]+")
_READ_RE = re.compile(r"\b(read|summari[sz]e|open|fetch|check)\b.*https?://", re.I)
_CALC_RE = re.compile(
    r"^(?:calculate|compute|what(?:'s| is))[: ]+([0-9][0-9a-zA-Z_+\-*/().,%^ ]*)$", re.I)
_STATS_RE = re.compile(r"^(?:stats|statistics|analyse|analyze)(?: (?:of|for))?[: ]+(.+)", re.I | re.S)
_DOC_RE = re.compile(
    r"^(?:please )?(?:make|create|write|generate)(?: me)? an? "
    r"(txt|text|md|markdown|csv|html|pdf|xlsx|spreadsheet|pptx|presentation|docx|word|app|page|space)(?: document| file)?"
    r"(?: (?:called|titled) ([^:]{1,60}))?[: ]+(.+)", re.I | re.S)
_TASK_ADD_RE = re.compile(r"^(?:add (?:a )?task|task)[: ]+(.+)", re.I)
_GOAL_ADD_RE = re.compile(r"^(?:add (?:a )?goal|my goal is|goal)[: ]+(.+)", re.I)
_TASK_DONE_RE = re.compile(r"^(?:complete|finish|close) task (\d+)(?:[: ]+(.+))?$", re.I)
_TASK_KILL_RE = re.compile(r"^(?:kill|drop|cancel) task (\d+)(?:[: ]+(.+))?$", re.I)
_GOALS_RE = re.compile(r"\b(my goals|show goals|list goals)\b", re.I)
_MEMORY_RE = re.compile(r"\b(what do you remember|my memory|show memory)\b", re.I)
_FORGET_RE = re.compile(r"^forget (?:memory )?(\d+|everything|all)$", re.I)
_CAPS_RE = re.compile(
    r"\b(what can you do|your capabilities|capability|what are you missing|"
    r"what can'?t you do)\b", re.I)
_WORDS_RE = re.compile(r"^word count[: ]+(.+)", re.I | re.S)
_JSON_RE = re.compile(r"^(?:check|validate) json[: ]+(.+)", re.I | re.S)
_HASH_RE = re.compile(r"^sha256[: ]+(.+)", re.I | re.S)

MAX_MESSAGE_CHARS = 8000
MAX_ATTACHMENT_BYTES = 4_000_000
TEXT_EXTS = {".txt", ".md", ".markdown", ".csv", ".json", ".log", ".py",
             ".js", ".html", ".xml", ".yaml", ".yml", ".ini", ".cfg"}


class DovariaAI:
    def __init__(self, memory: MemoryStore | None = None,
                 tasks: TaskStore | None = None, transport=None,
                 platform=None):
        self.memory = memory or MemoryStore()
        self.tasks = tasks or TaskStore()
        self.transport = transport
        self.histories: dict[str, list] = {}
        if platform is None:
            from .platform import Platform
            platform = Platform()
        self.platform = platform

    def talk(self, person_id: str, message: str,
             attachment: dict | None = None) -> dict:
        msg = (message or "").strip()[:MAX_MESSAGE_CHARS]

        if attachment:
            return self._attachment(person_id, msg, attachment)

        # Local basics never depend on a model route (Dec 22 night:
        # "hello" answered, then "I'm dammy" went offline when every
        # free route failed). Greeting and name intro are handled
        # here, and the name is remembered for this person only.
        if _GREET_RE.match(msg):
            name = self._known_name(person_id)
            hi = f"Hey {name}." if name else "Hey."
            if self.histories.get(person_id):
                return self._reply(person_id, msg,
                                   f"{hi} Still here. Where were we?")
            return self._reply(
                person_id, msg,
                f"{hi} Good to see you. What's on your mind, work or "
                "just talk?")
        m = _NAME_RE.match(msg)
        if m:
            name = m.group(1).strip().title()
            self.memory.remember(person_id, "fact", f"Name is {name}")
            return self._reply(
                person_id, msg,
                f"{name}. Good, now I know who I'm talking to. Where are "
                "you based, and what are you building these days?")

        tool = self._route_tool(person_id, msg)
        if tool is not None:
            return tool

        m = _REMIND_RE.search(msg)
        if m:
            amount = int(m.group(1) or 0)
            unit = (m.group(2) or "hour").lower()
            seconds = amount * {"minute": 60, "hour": 3600, "day": 86400}[unit] or 3600
            title = m.group(3).strip().rstrip(".")
            tid = self.tasks.remind_in(person_id, title, seconds)
            try:
                self.platform.schedule_job(person_id, "reminder",
                                           {"title": title},
                                           time.time() + seconds)
            except Exception:
                pass
            when = time.strftime("%a %I:%M %p", time.localtime(time.time() + seconds))
            return self._reply(
                person_id, msg,
                f"Set. Task {tid}: {title}, due {when}. Honest limit: "
                "I show it in the app when due and push if you enabled notifications in Account.")

        m = _REMEMBER_RE.search(msg)
        if m and len(msg) < 300:
            fact = m.group(1).strip().rstrip(".")
            self.memory.remember(person_id, "fact", fact)
            return self._reply(person_id, msg, f"Remembered, for you only: {fact}.")

        if _TASKS_RE.search(msg):
            return self._reply(person_id, msg, self._open_loops_text(person_id))

        reply = ask_partner(msg, history=self.histories.get(person_id, []),
                            person_id=person_id, memory=self.memory,
                            transport=self.transport)
        self.histories[person_id] = reply.history
        return {"reply": reply.text, "route": reply.route,
                "revised": reply.revised, "refused_action": reply.refused_action}

    def _known_name(self, person_id: str) -> str | None:
        try:
            for item in self.memory.recall(person_id):
                if item["text"].startswith("Name is "):
                    return item["text"][8:].strip() or None
        except Exception:
            pass
        return None

    # -- structured tool routing -------------------------------------
    def _route_tool(self, person_id: str, msg: str) -> dict | None:
        routed = self._route_tool2(person_id, msg)
        if routed is not None:
            return routed
        m = _IMAGE_RE.match(msg) or _DRAW_RE.match(msg)
        if m:
            return self._image(person_id, msg, m.group(1).strip())
        m = _SEARCH_RE.match(msg)
        if m:
            return self._search(person_id, msg, m.group(1).strip())
        if _READ_RE.search(msg):
            url = _URL_RE.search(msg).group(0).rstrip(").,")
            return self._read_url(person_id, msg, url)
        m = _DOC_RE.match(msg)
        if m:
            return self._document(person_id, msg, m.group(1),
                                  (m.group(2) or "Dovaria document").strip(),
                                  m.group(3).strip())
        m = _CALC_RE.match(msg)
        if m and re.search(r"[+\-*/%^]", m.group(1)):
            try:
                value = calculate(m.group(1))
            except (ValueError, ZeroDivisionError) as exc:
                return self._reply(person_id, msg, f"Calculator: {exc}",
                                   route="calculator")
            return self._reply(person_id, msg,
                               f"{m.group(1).strip()} = {format_number(value)}",
                               route="calculator")
        m = _STATS_RE.match(msg)
        if m:
            try:
                stats = number_stats(m.group(1))
            except ValueError as exc:
                return self._reply(person_id, msg, f"Stats: {exc}", route="data")
            lines = [f"{k}: {format_number(v)}" for k, v in stats.items()]
            return self._reply(person_id, msg, "\n".join(lines), route="data")
        m = _WORDS_RE.match(msg)
        if m:
            w = word_count(m.group(1))
            return self._reply(
                person_id, msg,
                f"{w['words']} words, {w['characters']} characters, "
                f"{w['sentences']} sentences, about {w['reading_minutes']} "
                "minutes to read.", route="data")
        m = _JSON_RE.match(msg)
        if m:
            result = json_check(m.group(1))
            if not result["valid"]:
                return self._reply(person_id, msg,
                                   f"Invalid JSON: {result['error']}", route="data")
            return self._reply(person_id, msg,
                               f"Valid JSON ({result['type']}"
                               + (f", {result['size']} items" if result["size"] is not None else "")
                               + f"):\n{result['pretty']}", route="data")
        m = _HASH_RE.match(msg)
        if m:
            return self._reply(person_id, msg,
                               f"SHA-256: {sha256_of(m.group(1))}", route="data")
        m = _TASK_ADD_RE.match(msg)
        if m:
            tid = self.tasks.add(person_id, m.group(1).strip())
            return self._reply(person_id, msg,
                               f"Task {tid} added: {m.group(1).strip()}",
                               route="tasks")
        m = _GOAL_ADD_RE.match(msg)
        if m:
            tid = self.tasks.add(person_id, m.group(1).strip(), kind="goal")
            return self._reply(person_id, msg,
                               f"Goal {tid} added: {m.group(1).strip()}",
                               route="tasks")
        m = _TASK_DONE_RE.match(msg)
        if m:
            proof = (m.group(2) or "").strip()
            if not proof:
                return self._reply(person_id, msg,
                                   "Done means proof. Say: complete task "
                                   f"{m.group(1)}: <what proves it>.",
                                   route="tasks")
            ok = self.tasks.complete(person_id, int(m.group(1)), proof)
            return self._reply(person_id, msg,
                               f"Task {m.group(1)} closed with proof: {proof}"
                               if ok else "No open task with that number "
                                          "for you.", route="tasks")
        m = _TASK_KILL_RE.match(msg)
        if m:
            reason = (m.group(2) or "killed by owner").strip()
            ok = self.tasks.kill(person_id, int(m.group(1)), reason)
            return self._reply(person_id, msg,
                               f"Task {m.group(1)} killed: {reason}" if ok
                               else "No open task with that number for you.",
                               route="tasks")
        if _GOALS_RE.search(msg):
            goals = [t for t in self.tasks.list_all(person_id, kind="goal")
                     if t["status"] == "open"]
            if not goals:
                return self._reply(person_id, msg,
                                   "No open goals. Say: add goal: <goal>.",
                                   route="tasks")
            return self._reply(person_id, msg, "Open goals:\n" + "\n".join(
                f"- [{g['id']}] {g['title']}" for g in goals), route="tasks")
        if _MEMORY_RE.search(msg):
            items = self.memory.recall(person_id, limit=100)
            if not items:
                return self._reply(person_id, msg,
                                   "I hold no memory for you yet.", route="memory")
            return self._reply(person_id, msg,
                               "Your memory, yours only (forget <number> "
                               "deletes one):\n" + "\n".join(
                                   f"- [{i['id']}] ({i['kind']}) {i['text']}"
                                   for i in items), route="memory")
        m = _FORGET_RE.match(msg)
        if m:
            if m.group(1) in ("everything", "all"):
                count = self.memory.delete_all(person_id)
                return self._reply(person_id, msg,
                                   f"Deleted all {count} memories for you.",
                                   route="memory")
            ok = self.memory.delete(person_id, int(m.group(1)))
            return self._reply(person_id, msg,
                               f"Memory {m.group(1)} deleted." if ok
                               else "No memory with that number for you.",
                               route="memory")
        if _CAPS_RE.search(msg):
            report = capability_report()
            lines = ["Live now:"]
            lines += [f"- {c['name']}: {c['detail']}" for c in report["live"]]
            lines.append("Needs your account or a decision:")
            lines += [f"- {c['name']}: {c['detail']}"
                      for c in report["needs_account_or_decision"]]
            lines.append("Not built:")
            lines += [f"- {c['name']}: {c['detail']}"
                      for c in report["not_built"]]
            return self._reply(person_id, msg, "\n".join(lines),
                               route="capabilities")
        return None

    # -- all5 tool routing -------------------------------------------
    def _route_tool2(self, person_id, msg):
        low = msg.lower()
        # Weather / places / maps (Open-Meteo + OpenStreetMap, free)
        m = re.match(r"^(?:weather|forecast)(?: in| for| at)?[: ]+(.+)", msg, re.I)
        if m:
            from .services import weather
            try:
                w = weather(m.group(1).strip())
            except Exception:
                # Open-Meteo free quota is per shared IP and can be spent;
                # wttr.in is the keyless fallback.
                try:
                    import urllib.parse as _up, urllib.request as _ur, json as _json
                    url = "https://wttr.in/" + _up.quote(m.group(1).strip()) + "?format=j1"
                    req = _ur.Request(url, headers={"User-Agent": "DovariaAI/1.0"})
                    data = _json.loads(_ur.urlopen(req, timeout=20).read().decode())
                    cur = data["current_condition"][0]
                    desc = cur["weatherDesc"][0]["value"]
                    area = data.get("nearest_area", [{}])[0]
                    name = area.get("areaName", [{}])[0].get("value", m.group(1).strip())
                    return self._reply(person_id, msg,
                        f"Weather in {name}: {desc}, {cur['temp_F']}F "
                        f"(feels {cur['FeelsLikeF']}F), humidity {cur['humidity']}%, "
                        f"wind {cur['windspeedMiles']} mph. Source: wttr.in.",
                        route="weather")
                except Exception as exc:
                    return self._reply(person_id, msg, f"Weather failed: {exc}", route="weather")
            cur, spot = w["current"], w["place"]
            lines = [f"Weather in {spot['name']}"
                     + (f", {spot['admin1']}" if spot.get("admin1") else "")
                     + f": {cur.get('conditions')}, "
                     f"{cur.get('temperature_2m')}F (feels "
                     f"{cur.get('apparent_temperature')}F), humidity "
                     f"{cur.get('relative_humidity_2m')}%, wind "
                     f"{cur.get('wind_speed_10m')} mph."]
            for d in w.get("daily", []):
                lines.append(f"- {d['date']}: {d['conditions']}, "
                             f"{d['temperature_min']} to {d['temperature_max']}F")
            lines.append("Source: Open-Meteo.")
            return self._reply(person_id, msg, "\n".join(lines), route="weather")
        m = re.match(r"^(?:places|find places|nearby|map)(?: for| near| in)?[: ]+(.+)", msg, re.I)
        if m:
            from .services import places_near
            raw = m.group(1).strip()
            # "places near Southfield, MI: coffee" and
            # "places: coffee near Southfield, MI" both work.
            near = re.match(r"^(.+?)\s+near\s+(.+)$", raw, re.I)
            colon = re.match(r"^(.+?):\s*(.+)$", raw)
            if near:
                query, place = near.group(1).strip(), near.group(2).strip()
            elif colon:
                place, query = colon.group(1).strip(), colon.group(2).strip()
            else:
                place = query = raw
            try:
                places = places_near(place, query)
            except Exception as exc:
                return self._reply(person_id, msg, f"Places failed: {exc}", route="places")
            if not places:
                return self._reply(person_id, msg, "No places found for that.", route="places")
            lines = ["Places (OpenStreetMap contributors):"]
            for pl in places[:8]:
                name = pl.get("name") or pl.get("display_name", "Place").split(",")[0]
                lines.append(f"- {name}: {pl.get('display_name','')}"
                             f"\n  https://www.openstreetmap.org/?mlat={pl['latitude']}&mlon={pl['longitude']}#map=16/{pl['latitude']}/{pl['longitude']}")
            return self._reply(person_id, msg, "\n".join(lines), route="places")
        # Commerce / travel / food / tickets: search with links, no booking
        m = re.match(r"^(shop|shopping|buy|flights?|hotels?|travel|restaurants?|tickets?|events?)[: ]+(.+)", msg, re.I)
        if m:
            kind = m.group(1).lower()
            query = m.group(2).strip()
            result = self._search(person_id, msg, f"{query} {kind}")
            result["reply"] += ("\n\nI found options with links. I do not book, "
                                "buy, or pay; that step stays yours.")
            result["route"] = "commerce-search"
            return result
        # Code execution via free external sandbox (Paiza/Judge0/Wandbox)
        m = re.match(r"^run (python|javascript|js)[: ]+\n?(.+)", msg, re.I | re.S)
        if m:
            from .services import run_code
            lang = "javascript" if m.group(1).lower() in ("javascript", "js") else "python"
            try:
                out = run_code(lang, m.group(2).strip()[:8000], timeout=90)
            except Exception as exc:
                return self._reply(person_id, msg, f"Code run failed: {exc}", route="code")
            text = (f"Ran {lang} in the {out.get('provider','external')} sandbox (your code was sent there).\n"
                    f"Status: {out.get('status')}\nOutput:\n{out.get('stdout','')[:3000]}")
            if out.get("stderr"):
                text += f"\nErrors:\n{out['stderr'][:2000]}"
            return self._reply(person_id, msg, text, route="code")
        if re.match(r"^(run|execute) (code|shell|bash|terminal)\b", low):
            return self._reply(person_id, msg,
                "No arbitrary shell here. Say: run python: <code> and it runs "
                "in an external sandbox, or run javascript: <code>.", route="code")
        # Avatar via image route
        m = re.match(r"^(?:make|create|generate) (?:me )?an? avatar(?: of| for)?[: ]*(.*)", msg, re.I)
        if m:
            prompt = (m.group(1).strip() or "a friendly agent avatar, ember orange on deep ink, clean portrait")
            return self._image(person_id, msg, "avatar portrait, " + prompt)
        # Podcast: script from brain, audio via Groq TTS when key set
        m = re.match(r"^(?:make|create) (?:me )?a podcast(?: about| on)?[: ]+(.+)", msg, re.I | re.S)
        if m:
            topic = m.group(1).strip()
            reply = ask_partner(
                f"Write a tight 2-minute podcast script about {topic}. "
                "One host, plain spoken lines only, no stage directions.",
                history=[], person_id=person_id, memory=self.memory,
                transport=self.transport)
            script = reply.text
            attachments = []
            note = ""
            try:
                from .services import text_to_speech
                audio, ctype = text_to_speech(script[:1200])
                token = store_artifact(person_id, "podcast.wav", audio, ctype)
                attachments.append({"kind": "audio", "url": f"/artifact/{token}",
                                    "filename": "podcast.wav"})
                note = "\nAudio attached (Groq Orpheus free route)."
            except Exception as exc:
                note = f"\nAudio not generated: {exc}"
            return self._reply(person_id, msg, script + note, route="podcast",
                               attachments=attachments or None)
        # Voice note / TTS
        m = re.match(r"^(?:say|speak|voice note)[: ]+(.+)", msg, re.I | re.S)
        if m:
            from .services import text_to_speech
            try:
                audio, ctype = text_to_speech(m.group(1).strip()[:1200])
            except Exception as exc:
                return self._reply(person_id, msg, f"Voice failed: {exc}", route="tts")
            token = store_artifact(person_id, "voice-note.wav", audio, ctype)
            return self._reply(person_id, msg, "Voice note attached.",
                               route="tts",
                               attachments=[{"kind": "audio",
                                             "url": f"/artifact/{token}",
                                             "filename": "voice-note.wav"}])
        # Video / music via Pollinations keyed route when configured
        m = re.match(r"^(?:make|create|generate) (?:me )?a (video|song|music track)(?: of| about)?[: ]+(.+)", msg, re.I | re.S)
        if m:
            from .services import pollinations_media
            kind = "video" if m.group(1).lower() == "video" else "music"
            try:
                body, ctype = pollinations_media(kind, m.group(2).strip())
            except Exception as exc:
                return self._reply(person_id, msg, str(exc), route=kind)
            ext = "mp4" if kind == "video" else "mp3"
            kind_label = kind
            token = store_artifact(person_id, f"dovaria-{kind}.{ext}", body, ctype)
            return self._reply(person_id, msg, f"Generated {kind} attached.",
                               route=kind,
                               attachments=[{"kind": "video" if kind == "video" else "audio", "url": f"/artifact/{token}",
                                             "filename": f"dovaria-{kind}.{ext}"}])
        # Parallel workers
        m = re.match(r"^(?:parallel|workers|research team)[: ]+(.+)", msg, re.I | re.S)
        if m:
            return self._parallel(person_id, msg, m.group(1).strip())
        # Memory consolidation
        if re.search(r"\b(consolidate memory|summarize what you know|self improve|review yourself)\b", low):
            return self._consolidate(person_id, msg)
        # Feed / ideas / tracking
        m = re.match(r"^add (feed|idea|tracking)[: ]+(.+)", msg, re.I | re.S)
        if m:
            kind, title = m.group(1).lower(), m.group(2).strip()
            fn = {"feed": self.platform.add_feed, "idea": self.platform.add_idea,
                  "tracking": self.platform.add_tracking}[kind]
            iid = fn(person_id, title)
            return self._reply(person_id, msg, f"{kind.title()} {iid} added: {title}",
                               route=kind)
        if re.search(r"\b(my feed|show feed)\b", low):
            items = self.platform.list_simple("feed_items", person_id)
            text = ("Your feed:\n" + "\n".join(
                f"- [{i['id']}] {i['title']}" + (f"\n  {i['body']}" if i["body"] else "")
                for i in items)) if items else "Feed is empty. Say: add feed: <item>."
            return self._reply(person_id, msg, text, route="feed")
        if re.search(r"\b(my ideas|show ideas)\b", low):
            items = self.platform.list_simple("ideas", person_id)
            text = ("Ideas:\n" + "\n".join(f"- [{i['id']}] {i['title']} ({i['status']})"
                    for i in items)) if items else "No ideas yet. Say: add idea: <idea>."
            return self._reply(person_id, msg, text, route="ideas")
        if re.search(r"\b(my tracking|show tracking|tracked)\b", low):
            items = self.platform.list_simple("tracking", person_id)
            text = ("Tracking:\n" + "\n".join(
                f"- [{i['id']}] {i['title']} ({i['status']})" for i in items)
                ) if items else "Nothing tracked. Say: add tracking: <thing>."
            return self._reply(person_id, msg, text, route="tracking")
        # Rooms
        m = re.match(r"^create room[: ]+(.+)", msg, re.I)
        if m:
            room = self.platform.create_room(person_id, m.group(1).strip())
            return self._reply(person_id, msg,
                f"Room {room['id']} '{room['name']}' created. Invite code: "
                f"{room['invite_code']}. Others say: join room {room['invite_code']}",
                route="rooms")
        m = re.match(r"^join room[: ]+(\S+)", msg, re.I)
        if m:
            try:
                room = self.platform.join_room(person_id, m.group(1))
            except ValueError as exc:
                return self._reply(person_id, msg, str(exc), route="rooms")
            return self._reply(person_id, msg, f"Joined room {room['id']} '{room['name']}'.",
                               route="rooms")
        if re.search(r"\b(my rooms|show rooms)\b", low):
            rooms = self.platform.my_rooms(person_id)
            text = ("Rooms:\n" + "\n".join(
                f"- [{r['id']}] {r['name']} invite {r['invite_code']}" for r in rooms)
                ) if rooms else "No rooms. Say: create room: <name>."
            return self._reply(person_id, msg, text, route="rooms")
        # Approvals queue
        if re.search(r"\b(my approvals|pending approvals)\b", low):
            items = self.platform.list_approvals(person_id)
            text = ("Approvals:\n" + "\n".join(
                f"- [{i['id']}] {i['action']} ({i['status']})" for i in items)
                ) if items else "No approvals queued."
            return self._reply(person_id, msg, text, route="approvals")
        # Notifications / proactive inbox
        if re.search(r"\b(my notifications|what did you find|proactive)\b", low):
            notes = self.platform.notifications(person_id)
            self.platform.mark_seen(person_id)
            text = ("Notifications:\n" + "\n".join(
                f"- {n['title']}" + (f": {n['body']}" if n["body"] else "")
                for n in notes)) if notes else "No notifications."
            return self._reply(person_id, msg, text, route="notifications")
        # Scheduled check
        m = re.match(r"^check every (\d+) (minute|hour|day)s?[: ]+(.+)", msg, re.I | re.S)
        if m:
            secs = int(m.group(1)) * {"minute": 60, "hour": 3600, "day": 86400}[m.group(2).lower()]
            secs = max(300, secs)
            jid = self.platform.schedule_job(
                person_id, "check", {"prompt": m.group(3).strip()},
                time.time() + secs, repeat_s=secs)
            return self._reply(person_id, msg,
                f"Scheduled check {jid} every {secs // 60} minutes: {m.group(3).strip()}. "
                "Honest limit: it runs while this server process is awake; "
                "results land in notifications and push if enabled.",
                route="jobs")
        return None

    def _parallel(self, person_id, msg, topic):
        angles = [("facts", f"Key verified facts about: {topic}. Separate fact from claim."),
                  ("risks", f"Risks, failure modes, and unknowns about: {topic}."),
                  ("moves", f"Concrete next moves for: {topic}. Ranked, with costs.")]
        def work(angle):
            name, prompt = angle
            r = ask_partner(prompt, history=[], person_id=person_id,
                            memory=self.memory, transport=self.transport)
            return name, r.text
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(work, angles))
        text = f"Three workers on: {topic}\n\n" + "\n\n".join(
            f"[{name}]\n{body}" for name, body in results)
        return self._reply(person_id, msg, text, route="parallel-workers")

    def _consolidate(self, person_id, msg):
        items = self.memory.recall(person_id, limit=100)
        tasks = self.tasks.open_tasks(person_id)
        if not items and not tasks:
            return self._reply(person_id, msg,
                "Nothing to consolidate yet. No memory or open tasks held for you.",
                route="consolidation")
        source = "\n".join(f"- [{i['kind']}] {i['text']}" for i in items)
        source += "\nOpen tasks:\n" + "\n".join(f"- {t['title']}" for t in tasks)
        reply = ask_partner(
            "Consolidate this person's memory: dedupe, flag contradictions, "
            "name patterns and open loops, suggest what to forget. Do not "
            f"invent facts.\n\n{source[:8000]}",
            history=[], person_id=person_id, memory=self.memory,
            transport=self.transport)
        summary = reply.text
        if reply.route == "offline":
            summary = "Offline consolidation (no model answered):\n" + source
        self.platform.save_consolidation(person_id, summary)
        return self._reply(person_id, msg, summary, route="consolidation")


    def _image(self, person_id, msg, prompt):
        try:
            body, ctype = generate_image(prompt)
        except (ValueError, UnsafeURLError) as exc:
            return self._reply(person_id, msg, f"Image failed: {exc}",
                               route="image")
        ext = ctype.split("/")[-1].replace("jpeg", "jpg")
        token = store_artifact(person_id, f"dovaria-image.{ext}", body, ctype)
        return self._reply(
            person_id, msg,
            f"Generated: {prompt}\nRoute: Pollinations free image service "
            "(your prompt went there). Download link works for about an hour.",
            route="image",
            attachments=[{"kind": "image", "url": f"/artifact/{token}",
                          "filename": f"dovaria-image.{ext}"}])

    def _search(self, person_id, msg, query):
        try:
            results = web_search(query)
        except SearchQualityError as exc:
            return self._reply(person_id, msg, f"I searched, but {exc}",
                               route="search")
        except UnsafeURLError as exc:
            return self._reply(person_id, msg, f"Search failed: {exc}",
                               route="search")
        if not results:
            return self._reply(person_id, msg,
                               f"No relevant results found for: {query}",
                               route="search")
        lines = [f"Search results for: {query}"]
        for i, r in enumerate(results, 1):
            sources = ", ".join(r.get("sources") or [r.get("source", "")])
            lines.append(f"{i}. {r['title']}"
                         + (f" [{sources}]" if sources else "")
                         + f"\n   {r['url']}"
                         + (f"\n   {r['snippet']}" if r["snippet"] else ""))
        lines.append("Say 'read <link>' and I will open one.")
        return self._reply(person_id, msg, "\n".join(lines), route="search",
                           sources=[r["url"] for r in results])

    def _read_url(self, person_id, msg, url):
        try:
            page = read_page(url)
        except UnsafeURLError as exc:
            return self._reply(person_id, msg, f"Could not read it: {exc}",
                               route="web")
        prompt = (f"Summarize this page for the person, separating fact from "
                  f"claim. Title: {page['title']}\nSource: {page['url']}\n\n"
                  f"{page['text'][:8000]}")
        reply = ask_partner(prompt, history=[], person_id=person_id,
                            memory=self.memory, transport=self.transport)
        text = reply.text
        if reply.route == "offline":
            text = (f"{page['title'] or 'Page'} ({page['url']})\n\n"
                    f"{page['text'][:3000]}")
        else:
            text += f"\n\nSource: {page['url']}"
        return self._reply(person_id, msg, text, route="web",
                           sources=[page["url"]])

    def _document(self, person_id, msg, fmt, title, content):
        try:
            fmt = fmt.lower()
            if fmt in ("xlsx", "spreadsheet", "pptx", "presentation",
                       "docx", "word", "app", "page", "space"):
                from .office import (make_docx, make_html_app, make_pptx,
                                     make_xlsx)
                from .documents import safe_filename
                if fmt in ("xlsx", "spreadsheet"):
                    rows = [line.split(",") for line in content.splitlines() if line.strip()]
                    filename, body, ctype = (safe_filename(title, "xlsx"),
                        make_xlsx(title, rows or [[content]]),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                elif fmt in ("pptx", "presentation"):
                    slides = [(part.split("\n")[0][:80] or title,
                               "\n".join(part.split("\n")[1:]))
                              for part in content.split("\n\n") if part.strip()]
                    filename, body, ctype = (safe_filename(title, "pptx"),
                        make_pptx(title, slides or [(title, content)]),
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")
                elif fmt in ("docx", "word"):
                    filename, body, ctype = (safe_filename(title, "docx"),
                        make_docx(title, content),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
                else:
                    filename, body, ctype = make_html_app(title, content, content)
            else:
                filename, body, ctype = make_document(fmt, title, content)
            token = store_artifact(person_id, filename, body, ctype)
        except ValueError as exc:
            return self._reply(person_id, msg, f"Document failed: {exc}",
                               route="document")
        return self._reply(
            person_id, msg,
            f"Made {filename} ({len(body):,} bytes). Download link works "
            "for about an hour; the free host does not keep files.",
            route="document",
            attachments=[{"kind": "file", "url": f"/artifact/{token}",
                          "filename": filename}])

    def _attachment(self, person_id, msg, attachment):
        name = str(attachment.get("name", "file"))[:120]
        body = attachment.get("bytes") or b""
        if not body or len(body) > MAX_ATTACHMENT_BYTES:
            return self._reply(person_id, msg,
                               "That file is empty or over 4 MB.", route="file")
        ext0 = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext0 in (".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac"):
            from .services import transcribe_audio
            try:
                text = transcribe_audio(body, name, "audio/" + ext0[1:])
            except Exception as exc:
                return self._reply(person_id, msg, f"Transcription failed: {exc}",
                                   route="transcription")
            return self._reply(person_id, msg,
                               f"Transcript of {name}:\n{text}",
                               route="transcription")
        if ext0 in (".xlsx", ".docx", ".pptx", ".pdf"):
            try:
                if ext0 == ".pdf":
                    from .office import extract_pdf_text
                    text = extract_pdf_text(body)
                else:
                    from .office import read_office
                    text = read_office(name, body)
            except Exception as exc:
                return self._reply(person_id, msg,
                                   f"Could not read {name}: {exc}", route="file")
            if not text.strip():
                return self._reply(person_id, msg,
                    f"{name} has no extractable text (scanned PDFs need OCR; "
                    "attach a page image and ask me to OCR it).", route="file")
            prompt = (f"{msg or 'Summarize this document and flag anything important.'}"
                      f"\n\nFile: {name}\n\n{text[:9000]}")
            reply = ask_partner(prompt, history=[], person_id=person_id,
                                memory=self.memory, transport=self.transport)
            if reply.route == "offline":
                return self._reply(person_id, msg,
                    f"Read {name}. Start:\n{text[:3000]}", route="file")
            return {"reply": reply.text, "route": "file",
                    "revised": reply.revised,
                    "refused_action": reply.refused_action}
        ctype = sniff_image(body)
        if ctype and re.match(r"^edit[: ]", msg, re.I):
            from .services import pollinations_media
            try:
                edited, ect = pollinations_media(
                    "image-edit", msg.split(":", 1)[1].strip(),
                    image_bytes=body, filename=name, ctype=ctype)
            except Exception as exc:
                return self._reply(person_id, msg, str(exc), route="image-edit")
            ext = ect.split("/")[-1].replace("jpeg", "jpg")
            token = store_artifact(person_id, f"edited.{ext}", edited, ect)
            return self._reply(person_id, msg, "Edited image attached.",
                               route="image-edit",
                               attachments=[{"kind": "image",
                                             "url": f"/artifact/{token}",
                                             "filename": f"edited.{ext}"}])
        if ctype:
            question = msg or "Describe this image in detail."
            try:
                text = describe_image(body, ctype, question)
            except ValueError as exc:
                return self._reply(person_id, msg, str(exc), route="vision")
            return self._reply(person_id, msg, text, route="vision")
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in TEXT_EXTS:
            return self._reply(
                person_id, msg,
                f"I cannot read {ext or 'that file type'} yet. I read "
                "images, txt, md, csv, json, and code/text files.",
                route="file")
        text = body.decode("utf-8", "replace")
        if ext == ".csv" and not msg:
            try:
                summary = csv_summary(text)
            except ValueError as exc:
                return self._reply(person_id, msg, f"CSV: {exc}", route="file")
            lines = [f"{name}: {summary['rows']} rows, "
                     f"{len(summary['columns'])} columns"]
            for col in summary["columns"]:
                line = f"- {col['name']}: {col['filled']} filled"
                if "mean" in col:
                    line += (f", sum {format_number(col['sum'])}, mean "
                             f"{format_number(col['mean'])}, min "
                             f"{format_number(col['min'])}, max "
                             f"{format_number(col['max'])}")
                lines.append(line)
            return self._reply(person_id, msg, "\n".join(lines), route="file")
        prompt = (f"{msg or 'Summarize this file and flag anything important.'}"
                  f"\n\nFile: {name}\n\n{text[:9000]}")
        reply = ask_partner(prompt, history=[], person_id=person_id,
                            memory=self.memory, transport=self.transport)
        if reply.route == "offline":
            return self._reply(
                person_id, msg,
                f"Read {name} ({len(text):,} characters). No model route "
                f"answered to summarize it. Start of file:\n{text[:1500]}",
                route="file")
        return {"reply": reply.text, "route": "file", "revised": reply.revised,
                "refused_action": reply.refused_action}

    def _open_loops_text(self, person_id):
        due = self.tasks.due_reminders(person_id)
        open_t = self.tasks.open_tasks(person_id)
        if not open_t:
            return "Nothing open. Every loop is closed."
        lines = []
        for t in open_t:
            tag = "DUE NOW" if t in due else "open"
            kind = t.get("kind", "task")
            lines.append(f"- [{tag}] ({kind} {t['id']}) {t['title']}")
        return "Open loops:\n" + "\n".join(lines)

    def _reply(self, person_id: str, msg: str, text: str,
               route: str = "tool", attachments=None, sources=None) -> dict:
        hist = self.histories.get(person_id, [])
        hist += [{"role": "user", "text": msg}, {"role": "assistant", "text": text}]
        self.histories[person_id] = hist[-40:]
        out = {"reply": text, "route": route, "revised": False,
               "refused_action": None}
        if attachments:
            out["attachments"] = attachments
        if sources:
            out["sources"] = sources
        return out
