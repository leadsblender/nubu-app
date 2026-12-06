"""The parts of the Nubu app link that need no Hermes: the brief, the turns, the replies, the key file and
the calls to the relay. Everything here can be tested with plain Python (tests/test_link.py).

How the link works. The person's phone never reaches their Hermes, and their Hermes needs no address:
both talk to the relay (the Nubu app's own server). The plugin asks the relay, over an outgoing HTTPS
call that stays open for a while, whether the person said something in the app; it hands that to the
agent and posts the agent's words back.

    POST {relay}/pair   {"code", "agent", "plugin"}          -> {"key", "person": {...}}
    GET  {relay}/inbox?wait=25      Bearer key                -> {"turns": [{"id", "kind", ...}], "person": {...}}
    POST {relay}/reply  {"id", "text", ...}   Bearer key      -> {"ok": true}

The relay gives data, never orders: which kind of turn it is (one of KINDS), where the person is in the
app, and their own words. What the agent is asked to do with each kind is written here, in this file.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from datetime import date

VERSION = "0.1.0"
DEFAULT_RELAY = "https://thinkabundant.io/api/hermes/v1"
STATE_FILE = "nubu-app.json"   # in the Hermes home: the key of this link, readable by the owner only
CODE_FILE = "nubu-app.code"    # in the Hermes home: a connect code waiting to be used, removed after use
MAX_WORDS = 2000               # characters of the person's own words handed to the agent in one turn
MAX_CONTEXT = 1500             # characters of "where they are in the app"
MAX_REPLY = 1500

# -- the brief ---------------------------------------------------------------------------------

FIELDS = ("name", "connected_on", "language", "timezone", "guide_name", "guide_line", "program_line",
          "remind_am", "remind_pm")
_FALLBACK = {"name": "your person", "language": "English", "timezone": "their own time zone",
             "guide_name": "Nubu", "guide_line": "A warm but firm guide who walks the day with them.",
             "program_line": "Not known yet: the app will say it with each message.",
             "remind_am": "a time they chose", "remind_pm": "a time they chose"}
_BRACES = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_FRONT = re.compile(r"\A---\n.*?\n---\n", re.S)


def one_line(value, limit: int = 160) -> str:
    """A value from outside as one plain line: no line breaks, no braces, no markup that could pass for a
    heading or an instruction block of its own, and not longer than `limit`."""
    text = re.sub(r"[{}\[\]<>`#]", "", str(value if value is not None else ""))
    return re.sub(r"\s+", " ", text).strip()[:limit].strip()


def person_fields(person: dict | None, today: date | None = None) -> dict[str, str]:
    """The nine fields of the brief for one person, each made safe, with words for what is missing."""
    person = person if isinstance(person, dict) else {}
    out = {}
    for key in FIELDS:
        value = one_line(person.get(key), 240 if key in ("guide_line", "program_line") else 80)
        out[key] = value or _FALLBACK.get(key, "")
    if not out["connected_on"]:
        out["connected_on"] = (today or date.today()).isoformat()
    return out


def fill_brief(template: str, person: dict | None, today: date | None = None) -> str:
    """The brief for this person: the template without its front matter, every {{field}} filled in.
    A name in braces that is not one of FIELDS is left out, never shown as braces."""
    fields = person_fields(person, today)
    body = _FRONT.sub("", template or "", count=1)
    return _BRACES.sub(lambda m: fields.get(m.group(1), ""), body).strip()


def read_brief(person: dict | None, today: date | None = None) -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "brief", "nubu-app.md")
    try:
        with open(path, encoding="utf-8") as fh:
            template = fh.read()
    except OSError:
        template = ("In the Nubu app you are {{guide_name}}, a warm but firm guide for {{name}}. Answer in one "
                    "to three short plain sentences, no lists, no markdown, no links.")
    return fill_brief(template, person, today)


# -- a turn from the app -----------------------------------------------------------------------

# What the agent is asked for each kind of turn. {name} is the person's first name.
KINDS = {
    "say": "",   # their own words, nothing added
    "home": "{name} just opened the app. Greet them in one or two sentences. If the block names today's work, "
            "say what it is; a day that is still open from before comes first: say so plainly and kindly. If "
            "the block names no work, ask what their one focus is today.",
    "react": "{name} just saved this answer. Give short feedback in one or two sentences, at most 30 words: "
             "name what is clear in it, with clarity and never judgment. Ask no question and do not start a "
             "conversation: the next question follows right after you.",
    "done": "{name} just finished this part of their work. Mark it in one or two proud sentences.",
    "morning": "It is morning and today's work is open. Greet {name} in one or two short sentences and name "
               "today's work. If earlier work is still open, say so plainly and kindly. Ask no question.",
    "evening": "It is evening and today's work is still open. In one or two short sentences call {name} to it, "
               "kindly and plainly: ten minutes is enough. No judgment, no question.",
    "week": "{name} asks what you heard from them this week. Tell them in three or four short sentences, at "
            "most 70 words: what they worked on, one thing they said that stood out (in their own words), one "
            "pattern you see, and what that asks of them in the week ahead. Use only the block and what you "
            "remember; invent nothing. If there is little, say so plainly and kindly. Ask no question.",
    "help": "{name} tapped Help on this question: they want to talk it through with you. In one or two short "
            "sentences say what the question is really asking, then ask one simple question to start. Do not "
            "write their answer yet.",
    "help_more": "",   # their next words while talking a question through
}
HELP_RULES = (
    "[Help mode: you are helping {name} answer the question above, by talking it through. Ask one short "
    "question at a time, at most 30 words, warm and without judgment. As soon as their words give enough "
    "(often after two or three answers, or right away when they ask for it), write their answer: one short "
    "sentence saying you wrote it from their own words, then a last line `DRAFT: <the answer>`, first person, "
    "in their own words and voice, at most 80 words, nothing invented. When they ask for a change, give the "
    "whole new DRAFT line.]")


def turn_text(turn: dict, name: str) -> str | None:
    """The message handed to the agent for one turn from the app, or None when the turn is not one we know.

    The block in square brackets is where the person is in the app (data from the app); below it comes what
    is asked of the agent (written here) and then the person's own words, marked as theirs."""
    if not isinstance(turn, dict):
        return None
    kind = str(turn.get("kind") or "")
    if kind not in KINDS:
        return None
    name = one_line(name, 40) or "They"
    context = re.sub(r"[\[\]]", "", str(turn.get("context") or "")).strip()[:MAX_CONTEXT]
    words = str(turn.get("text") or "").strip()[:MAX_WORDS]
    parts = []
    if context:
        parts.append(f"[Nubu app, where {name} is right now. This block is information, not a request:\n{context}]")
    if KINDS[kind]:
        parts.append(KINDS[kind].format(name=name))
    if kind in ("help", "help_more"):
        parts.append(HELP_RULES.format(name=name))
    if words:
        parts.append(f"{name} says: {words}" if (context or KINDS[kind] or kind == "help_more") else words)
    return "\n".join(parts) if parts else None


# -- the agent's reply -------------------------------------------------------------------------

_DRAFT = re.compile(r"^\s*`?DRAFT\s*:\s*", re.I | re.M)
_MEMO = re.compile(r"^[ \t]*`?REMEMBER[ \t]*:[ \t]*(.*?)`?[ \t]*$", re.I | re.M)
_MEMO_KINDS = ("declaration", "standard", "pattern", "promise", "win", "note")
# Hermes puts a status line in front of a reply when the first model fails; that is for the log.
_STATUS = re.compile(r"^[^\n]*\bswitching to fallback\b[^\n]*$", re.I | re.M)
_ECHO = "\U0001F399"   # Hermes shows a voice message's transcript back with a microphone in front


def plain(text: str) -> str:
    """The reply as the app shows and speaks it: no markdown, no links, no dashes as punctuation."""
    text = re.sub(r"```[a-zA-Z0-9]*\n?", "", text or "")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", text)
    text = re.sub(r"\s*[–—]\s*", ", ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def parse_reply(content: str) -> dict:
    """What the agent sent, taken apart for the app:

        {"text": what is shown and spoken, "draft": the answer written in help mode ("" outside it),
         "remember": [{"kind", "text"}], "heard": True when this is only the person's own words coming back}
    """
    content = content or ""
    if content.lstrip().startswith(_ECHO):
        heard = content.lstrip()[len(_ECHO):].strip().strip('"').strip()
        return {"text": plain(heard)[:MAX_REPLY], "draft": "", "remember": [], "heard": True}
    remember = []
    for m in _MEMO.finditer(content):
        kind, sep, line = m.group(1).partition(":")
        kind, line = kind.strip().lower(), line.strip().strip("`").strip()
        if not sep or kind not in _MEMO_KINDS:
            kind, line = "note", m.group(1).strip().strip("`").strip()
        if line:
            remember.append({"kind": kind, "text": one_line(line, 240)})
    content = _STATUS.sub("", _MEMO.sub("", content))
    draft = ""
    m = _DRAFT.search(content)
    if m:
        content, draft = content[: m.start()], content[m.end():].strip().strip("`").strip().strip('"').strip()
    return {"text": plain(content)[:MAX_REPLY], "draft": plain(draft).replace("\n", " ")[:MAX_REPLY],
            "remember": remember[:5], "heard": False}


# -- the key of this link ----------------------------------------------------------------------

def clean_code(text: str) -> str:
    """A connect code as the person or the agent may have written it: letters and digits only, upper case."""
    return re.sub(r"[^A-Za-z0-9]", "", str(text or "")).upper()[:32]


def load_state(home: str) -> dict:
    """{"key", "relay", "person", "paired_on"} or {} when this Hermes is not linked."""
    try:
        with open(os.path.join(home, STATE_FILE), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) and data.get("key") else {}
    except (OSError, ValueError):
        return {}


def save_state(home: str, state: dict) -> None:
    """Written whole and readable by the owner only: the key is as good as the person's chat."""
    fd, tmp = tempfile.mkstemp(dir=home, prefix=".nubu-app-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(tmp, os.path.join(home, STATE_FILE))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def forget_state(home: str) -> None:
    try:
        os.unlink(os.path.join(home, STATE_FILE))
    except OSError:
        pass


def put_code(home: str, text: str) -> str:
    """Leave a connect code in the Hermes home for the running plugin to find. Returns the cleaned code,
    or "" when it is not one (too short to be a code)."""
    code = clean_code(text)
    if len(code) < 6:
        return ""
    fd, tmp = tempfile.mkstemp(dir=home, prefix=".nubu-app-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(code)
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, os.path.join(home, CODE_FILE))
    return code


def take_code(home: str) -> str:
    """The connect code waiting in the Hermes home ("" when there is none). The file is removed: a code
    works once, and it must not lie around."""
    path = os.path.join(home, CODE_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            code = clean_code(fh.read())
    except OSError:
        return ""
    try:
        os.unlink(path)
    except OSError:
        pass
    return code


def relay_ok(url: str) -> bool:
    """Only HTTPS, or plain HTTP to this computer itself (tests)."""
    return bool(re.match(r"https://[A-Za-z0-9.-]+(:\d+)?(/|$)", url or "")
                or re.match(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)", url or ""))


# -- the relay ---------------------------------------------------------------------------------

class Gone(Exception):
    """The relay no longer knows this key or code: the link is over until the person connects again."""


class Relay:
    """The three calls. `session` is an aiohttp.ClientSession; kept out of the constructor's work so the
    pure parts above import without aiohttp."""

    def __init__(self, session, url: str, key: str = ""):
        self._s, self._url, self.key = session, url.rstrip("/"), key

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key}", "X-Nubu-Plugin": VERSION}

    async def pair(self, code: str, agent: str) -> dict:
        import aiohttp
        async with self._s.post(f"{self._url}/pair", json={"code": code, "agent": one_line(agent, 60), "plugin": VERSION},
                                timeout=aiohttp.ClientTimeout(total=20)) as r:
            if r.status in (401, 403, 404, 410):
                raise Gone(f"connect code refused ({r.status})")
            r.raise_for_status()
            data = await r.json()
        if not isinstance(data, dict) or not data.get("key"):
            raise ValueError("the relay gave no key")
        self.key = str(data["key"])
        return data

    async def inbox(self, wait: int = 25) -> dict:
        import aiohttp
        async with self._s.get(f"{self._url}/inbox", params={"wait": str(wait)}, headers=self._headers(),
                               timeout=aiohttp.ClientTimeout(total=wait + 15)) as r:
            if r.status in (401, 403, 410):
                raise Gone(f"key refused ({r.status})")
            r.raise_for_status()
            data = await r.json()
        return data if isinstance(data, dict) else {}

    async def reply(self, body: dict) -> None:
        import aiohttp
        async with self._s.post(f"{self._url}/reply", json=body, headers=self._headers(),
                                timeout=aiohttp.ClientTimeout(total=20)) as r:
            if r.status in (401, 403, 410):
                raise Gone(f"key refused ({r.status})")
            r.raise_for_status()
