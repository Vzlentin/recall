"""How each agent writes its sessions. One small parser per agent: a JSON line in, rows out.

A row is (uid, time, who, text). `who` is:
  user    a person typed it
  agent   a model wrote it, also when it was sent as a prompt to another agent
  tool    a tool call or its output
  unsure  sent as a user prompt in a session that no person may have opened
"""

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

HOME = Path.home()
AGY = HOME / ".gemini/antigravity-cli"

SKILL = re.compile(r'<skill name="([^"]+)".*?</skill>', re.DOTALL)
FILE = re.compile(r'<file name="([^"]+)">.*?</file>', re.DOTALL)
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
AGY_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
FROM_AGENT = re.compile(r"\s*(<hc from=|<agent-message|\[Subagent|<task-notification|<file name=\"[^\"]*/artifacts/)")
HEADLESS_DIR = re.compile(r"^/private/|^/tmp/|/\.worktrees/harness-")


class Row(NamedTuple):
    uid: str
    time: str
    who: str
    text: str


class Format(NamedTuple):
    pattern: str
    session: Callable[[Path], str]
    folders: Callable[[Path, list[dict]], list[str]]
    rows: Callable[[dict, str, str], Iterator[Row]]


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


FORMATS = {
    "pi": Format(str(HOME / ".pi/agent/sessions/**/*.jsonl"), pi_session, cwds, pi_rows),
    "claude": Format(str(HOME / ".claude/projects/**/*.jsonl"), lambda path: path.stem, cwds, claude_rows),
    "agy": Format(
        str(AGY / "brain/*/.system_generated/logs/transcript_full.jsonl"), agy_session, agy_folders, agy_rows
    ),
}
