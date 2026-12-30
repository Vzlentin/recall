"""How each agent writes its sessions. One small parser per agent: a JSON entry in, rows out.

A row is (uid, time, who, text). `who` is:
  user    a person typed it
  agent   a model wrote it, also when it was sent as a prompt to another agent
  tool    a tool call or its output
  unsure  sent as a user prompt in a session that no person may have opened
"""

import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

HOME = Path.home()
AGY = HOME / ".gemini/antigravity-cli"
DATA = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share")
ROAM = HOME / "Library/Application Support/Pi/pis" if sys.platform == "darwin" else DATA / "pi/pis"

SKILL = re.compile(r'<skill name="([^"]+)".*?</skill>', re.DOTALL)
FILE = re.compile(r'<file name="([^"]+)">.*?</file>', re.DOTALL)
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
AGY_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
FROM_AGENT = re.compile(r"\s*(<hc from=|<agent-message|\[Subagent|<task-notification|<file name=\"[^\"]*/artifacts/)")
ROAM_MAIN = "1"  # the conversation of the main agent
HEADLESS_DIR = re.compile(r"^/private/|^/tmp/|/\.worktrees/harness-")


class Row(NamedTuple):
    uid: str
    time: str
    who: str
    text: str
    subagent: str = ""  # its id, when its lines are in the log of the main agent


class Format(NamedTuple):
    pattern: str
    session: Callable[[Path], str]
    folders: Callable[[Path, list[dict]], list[str]]
    rows: Callable[[dict, str, str], Iterator[Row]]
    query: str = ""  # for a log in a SQLite file: the id and the JSON of each entry of :session after the id :after
    sessions: str = ""  # for a SQLite file with many sessions: the query of their ids. Each one is a log, FILE/ID

    def file(self, log: Path) -> Path:
        return log.parent if self.sessions else log


def typed(text: str) -> str:
    """What the person typed, without the text that a harness adds around it."""
    text = SKILL.sub(r"/\1", text)
    text = FILE.sub(r"[file \1]", text)
    return REMINDER.sub("", text).strip()


def blocks(content: object, kind: str, key: str) -> str:
    if isinstance(content, str):
        return content if kind == "text" else ""
    if not isinstance(content, list):
        return ""
    return "\n".join(str(b.get(key) or "") for b in content if isinstance(b, dict) and b.get("type") == kind).strip()


def calls(content: object, kind: str, key: str) -> str:
    if not isinstance(content, list):
        return ""
    found = [b for b in content if isinstance(b, dict) and b.get("type") == kind]
    return "\n".join(f"{b.get('name')} {json.dumps(b.get(key), ensure_ascii=False)}" for b in found)


def cwds(path: Path, entries: list[dict]) -> list[str]:
    return [entry["cwd"] for entry in entries if entry.get("cwd")]


def pi_session(path: Path) -> str:
    return path.stem.rsplit("_", 1)[-1]


def pi_rows(entry: dict, session: str, project: str) -> Iterator[Row]:
    uid, time = f"{entry.get('id')}@{entry.get('timestamp')}", str(entry.get("timestamp") or "")
    if entry.get("type") == "custom_message":
        yield Row(uid, time, "agent", blocks(entry.get("content"), "text", "text"))
        return
    if entry.get("type") != "message":
        return
    message = entry.get("message")
    if not isinstance(message, dict):
        return
    role, content = message.get("role"), message.get("content")
    text = blocks(content, "text", "text")
    if role == "user":
        who = "agent" if FROM_AGENT.match(text) else "unsure" if HEADLESS_DIR.search(project) else "user"
        yield Row(uid, time, who, typed(text))
    elif role == "assistant":
        yield Row(uid, time, "agent", text)
        yield Row(uid + "#call", time, "tool", calls(content, "toolCall", "arguments"))
    elif role == "toolResult":
        yield Row(uid, time, "tool", text)
    elif role == "bashExecution":
        yield Row(uid, time, "tool", f"{message.get('command')}\n{message.get('output')}")


def claude_rows(entry: dict, session: str, project: str) -> Iterator[Row]:
    kind, message = entry.get("type"), entry.get("message")
    if kind not in ("user", "assistant") or not isinstance(message, dict):
        return
    if entry.get("entrypoint") == "opencode":  # OpenCode runs Claude Code as a model, and has the session itself
        return
    uid, time, content = str(entry.get("uuid")), str(entry.get("timestamp") or ""), message.get("content")
    text = blocks(content, "text", "text")
    if kind == "assistant":
        yield Row(uid, time, "agent", text)
        yield Row(uid + "#call", time, "tool", calls(content, "tool_use", "input"))
        return
    if isinstance(content, list):
        results = [b.get("content") for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
        yield Row(uid + "#result", time, "tool", "\n".join(blocks(r, "text", "text") for r in results))
    if text.startswith(("<command-name>", "<local-command")):
        return
    machine_made = entry.get("isSidechain") or entry.get("isMeta") or FROM_AGENT.match(text)
    yield Row(uid, time, "agent" if machine_made else "user", typed(text))


def agy_session(path: Path) -> str:
    return path.relative_to(AGY / "brain").parts[0]


def agy_folders(path: Path, entries: list[dict]) -> list[str]:
    """agy keeps the folders of a conversation in its own index."""
    query = "select workspace_uris from conversation_summaries where conversation_id = ?"
    for mode in ("mode=ro", "immutable=1"):  # the first one fails while agy is closed
        try:
            db = sqlite3.connect(f"file:{AGY}/conversation_summaries.db?{mode}", uri=True)
            row = db.execute(query, (agy_session(path),)).fetchone()
            db.close()
        except sqlite3.Error:
            continue
        if row and row[0]:
            return [unquote(uri.removeprefix("file://")) for uri in json.loads(row[0])]
    return []


def agy_rows(entry: dict, session: str, project: str) -> Iterator[Row]:
    kind, text = entry.get("type"), str(entry.get("content") or "")
    uid, time = f"{session}/{entry.get('step_index')}/{kind}", str(entry.get("created_at") or "")
    if kind == "USER_INPUT":
        request = AGY_REQUEST.search(text)
        yield Row(
            uid,
            time,
            "user" if entry.get("source") == "USER_EXPLICIT" else "agent",
            typed(request.group(1) if request else text),
        )
    elif kind in ("SYSTEM_MESSAGE", "PLANNER_RESPONSE", "CHECKPOINT"):
        yield Row(uid, time, "agent", text)
        if entry.get("tool_calls"):
            yield Row(uid + "#call", time, "tool", json.dumps(entry["tool_calls"], ensure_ascii=False))
    elif kind == "GENERIC":
        yield Row(uid, time, "tool", text)


def roam_session(path: Path) -> str:
    return path.parent.name


def roam_folders(path: Path, entries: list[dict]) -> list[str]:
    """The server of Pi Roam keeps the folder of each session in its own store."""
    query = """select location ->> 'folder' from "pi.sessions.store:pi.sessions.agents" where session = ?"""
    try:
        db = sqlite3.connect(f"{(path.parents[2] / 'server/store.sqlite').as_uri()}?mode=ro", uri=True)
        row = db.execute(query, (roam_session(path),)).fetchone()
        db.close()
    except sqlite3.Error:
        return []
    return [row[0]] if row and row[0] else []


def iso(milliseconds: int | None) -> str:
    if milliseconds is None:
        return ""
    return datetime.fromtimestamp(milliseconds / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def roam_said(entry: dict, content: object) -> object:
    """An input has the sender first, then maybe a chat, what the sender said, and the text of each mention."""
    data = entry.get("data")
    if not isinstance(data, dict) or "author" not in data or not isinstance(content, list):
        return content
    mentioned = sum(mention["blocks"] for mention in data.get("mentions") or [])
    return content[2 if data.get("chat") else 1 : len(content) - mentioned]


def roam_rows(entry: dict, session: str, project: str) -> Iterator[Row]:
    data, conversation = entry.get("data"), str(entry.get("conversationId"))
    author = data.get("author") if isinstance(data, dict) else None
    person = isinstance(author, dict) and author.get("kind") == "person"
    subagent = "" if conversation == ROAM_MAIN else conversation
    for part, message in enumerate(entry.get("model") or []):
        time = iso(message.get("timestamp"))
        uid = f"{session}/{entry.get('id')}.{part}@{time}"
        role, content = message.get("role"), message.get("content")
        if role == "user":
            text = blocks(roam_said(entry, content), "text", "text")
            yield Row(uid, time, "user" if person else "agent", typed(text), subagent)
        elif role == "assistant":
            yield Row(uid, time, "agent", blocks(content, "text", "text"), subagent)
            yield Row(uid + "#call", time, "tool", calls(content, "toolCall", "arguments"), subagent)
        elif role == "toolResult":
            yield Row(uid, time, "tool", blocks(content, "text", "text"), subagent)


def opencode_folders(path: Path, entries: list[dict]) -> list[str]:
    db = sqlite3.connect(f"{path.parent.as_uri()}?mode=ro", uri=True)
    row = db.execute("select directory from session_v2 where id = ?", (path.name,)).fetchone()
    db.close()
    return [row[0]] if row else []


def opencode_result(part: dict) -> str:
    state = part.get("state") or {}
    error = (state.get("error") or {}).get("message") or ""
    return "\n".join(text for text in (blocks(state.get("content"), "text", "text"), error) if text)


def opencode_rows(entry: dict, session: str, project: str) -> Iterator[Row]:
    kind, data, parts = entry["type"], entry["data"], entry["parts"]
    uid, time, text = entry["id"], iso(entry["time"]), str(data.get("text") or "")
    if kind == "user":
        yield Row(uid, time, "agent" if entry["parent"] or FROM_AGENT.match(text) else "user", typed(text))
    elif kind == "synthetic":
        yield Row(uid, time, "agent", text)
    elif kind == "compaction":
        yield Row(uid, time, "agent", str(data.get("summary") or ""))
    elif kind == "shell":
        yield Row(uid, time, "tool", f"{data.get('command')}\n{(data.get('output') or {}).get('output') or ''}")
    elif kind == "assistant":
        tools = [{**part, "input": (part.get("state") or {}).get("input")} for part in parts if part["type"] == "tool"]
        yield Row(uid, time, "agent", blocks(parts, "text", "text"))
        yield Row(uid + "#call", time, "tool", calls(tools, "tool", "input"))
        yield Row(uid + "#result", time, "tool", "\n".join(filter(None, map(opencode_result, tools))))


# OpenCode adds a message when it starts, and fills it. So the last message waits until it is complete.
# A fork starts with copies of the messages of its first session. They are older than the fork, and left out.
OPENCODE_ENTRIES = """
select seq, json_object(
  'id', id, 'type', type, 'time', time_created, 'data', json(data),
  'parent', (select parent_id from session_v2 where id = :session),
  'parts', (select json_group_array(json(data)) from (
    select data from session_part where message_id = session_message.id order by ordinal
  ))
)
from session_message where session_id = :session and seq > :after and (
  seq < (select max(seq) from session_message where session_id = :session)
  or case when type in ('assistant', 'shell') then data ->> '$.time.completed' is not null
     else data ->> '$.status' is not 'running' end
)
and time_created >= (select iif(fork_session_id is null, 0, time_created) from session_v2 where id = :session)
order by seq
"""

FORMATS = {
    "pi": Format(str(HOME / ".pi/agent/sessions/**/*.jsonl"), pi_session, cwds, pi_rows),
    "claude": Format(str(HOME / ".claude/projects/**/*.jsonl"), lambda path: path.stem, cwds, claude_rows),
    "agy": Format(
        str(AGY / "brain/*/.system_generated/logs/transcript_full.jsonl"), agy_session, agy_folders, agy_rows
    ),
    "roam": Format(
        str(ROAM / "*/workers/*/store.sqlite"),
        roam_session,
        roam_folders,
        roam_rows,
        'select id, record from "pi.harness.durable:entries" where id > :after order by id',
    ),
    "opencode": Format(
        str(DATA / "opencode/opencode.db"),
        lambda path: path.name,
        opencode_folders,
        opencode_rows,
        OPENCODE_ENTRIES,
        "select id from session_v2 order by id",
    ),
}
