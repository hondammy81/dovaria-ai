"""Dovaria AI, the protege: brain + memory + tasks + tools, one agent.

Quality bar set by Dammy Dec 22, 2026: as much of Ember's technical fire
as can be given. Method and architecture yes. Dammy's access, accounts,
credentials, and private memory never. Each person grants their own.

Structured tool routing runs before the model: image generation, web
search, page reading, calculator/data, documents, tasks/goals,
memory controls, capabilities. Anything unmatched goes to the brain.
"""
from __future__ import annotations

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
    r"(txt|text|md|markdown|csv|html|pdf)(?: document| file)?"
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
                 tasks: TaskStore | None = None, transport=None):
        self.memory = memory or MemoryStore()
        self.tasks = tasks or TaskStore()
        self.transport = transport
        self.histories: dict[str, list] = {}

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
            return self._reply(person_id, msg,
                               "Hello. Dovaria AI here. What are we working on?")
        m = _NAME_RE.match(msg)
        if m:
            name = m.group(1).strip().title()
            self.memory.remember(person_id, "fact", f"Name is {name}")
            return self._reply(person_id, msg,
                               f"Good to meet you, {name}. I have that saved "
                               "for you only. What are we working on?")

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
            when = time.strftime("%a %I:%M %p", time.localtime(time.time() + seconds))
            return self._reply(
                person_id, msg,
                f"Set. Task {tid}: {title}, due {when}. Honest limit: "
                "I show it in the app when due; phone push is not wired yet.")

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

    # -- structured tool routing -------------------------------------
    def _route_tool(self, person_id: str, msg: str) -> dict | None:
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
        ctype = sniff_image(body)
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
