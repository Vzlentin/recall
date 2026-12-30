"""Two homes stand for two machines, and a fake ssh runs the command in the home of the other."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

RECALL = Path(sys.executable).parent / "recall"
TEXTS = "select text from lines order by text"


def entry(number: int, role: str, text: str) -> str:
    message = {"role": role, "content": [{"type": "text", "text": text}]}
    return json.dumps(
        {"type": "message", "id": f"e{number}", "timestamp": f"2026-01-01T00:00:{number:02}Z", "message": message}
    )


def said(uid: str, text: str) -> str:
    message = {"role": "user", "content": text}
    return json.dumps({"type": "user", "uuid": uid, "timestamp": "2026", "cwd": "/app", "message": message})


def roam_entry(conversation: int, role: str, *parts: str, **data: object) -> dict:
    content = [{"type": "text", "text": part} for part in parts]
    message = {"role": role, "content": content, "timestamp": 1767225600000}
    return {"conversationId": conversation, "model": [message], "data": data}


def opencode_message(kind: str, *parts: dict, done: bool = True, **data: object) -> tuple[str, dict, tuple[dict, ...]]:
    return kind, {**data, "time": {"completed": 1767225600000} if done else {}}, parts


class Stores(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.server = self.home / "server"
        self.default = self.home / ".local/state/recall/store.sqlite"
        for folder in (self.home / "bin", self.server / ".local/bin"):
            folder.mkdir(parents=True)
        (self.server / ".local/bin/recall").symlink_to(RECALL)
        self.fake_ssh(f"for command; do :; done\nHOME='{self.server}' sh -c \"$command\"")

    def recall(self, *args: str, store: str = "", stdin: str = "", check: bool = True, **extra: str) -> str:
        env = {"HOME": str(self.home), "PATH": f"{self.home}/bin:{os.environ['PATH']}", "RECALL_STORE": store, **extra}
        command = [str(RECALL), *args]
        return subprocess.run(command, input=stdin, capture_output=True, text=True, env=env, check=check).stdout

    def texts(self, store: str = "") -> list[str]:
        return self.recall("sql", TEXTS, store=store).splitlines()[1:]

    def fake_ssh(self, script: str) -> None:
        ssh = self.home / "bin/ssh"
        ssh.write_text(f"#!/bin/sh\n{script}\n")
        ssh.chmod(0o755)

    def log(self, name: str, *lines: str) -> Path:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(line + "\n" for line in lines))
        return path

    def pi(self, name: str, *lines: str) -> Path:
        return self.log(f".pi/agent/sessions/x/t_{name}.jsonl", *lines)

    def test_the_variable_wins_over_the_config_and_the_config_over_the_default(self) -> None:
        self.assertEqual(self.recall("where").strip(), str(self.default))
        self.assertEqual(self.recall("where", XDG_STATE_HOME="/state").strip(), "/state/recall/store.sqlite")
        self.log(".config/recall/config.toml", 'store = "~/config.sqlite"')
        self.assertEqual(self.recall("where").strip(), f"{self.home}/config.sqlite")
        self.assertEqual(self.recall("where", store="~/env.sqlite").strip(), f"{self.home}/env.sqlite")
        self.assertEqual(self.recall("where", store="server:").strip(), "server:")

    def test_a_hook_saves_its_own_session_in_the_store_of_its_environment(self) -> None:
        one, two = self.pi("s1", entry(1, "user", "alpha")), self.pi("s2", entry(2, "user", "beta"))
        self.recall("save", str(one))
        self.recall("save", str(two), store="~/work.sqlite")
        self.assertEqual(self.texts(), ["alpha"])
        self.assertEqual(self.texts("~/work.sqlite"), ["beta"])
        self.recall("save")
        self.assertEqual(self.texts(), ["alpha"])

    def test_the_claude_hook_also_saves_the_subagents(self) -> None:
        log = self.log(".claude/projects/x/c1.jsonl", said("u1", "alpha"))
        self.log(".claude/projects/x/c1/subagents/a1.jsonl", said("u2", "beta"))
        self.log(".claude/projects/x/c2.jsonl", said("u3", "gamma"))
        self.recall("save", "-", stdin=json.dumps({"transcript_path": str(log)}))
        self.assertEqual(self.texts(), ["alpha", "beta"])

    def test_the_agy_hook_saves_the_full_log(self) -> None:
        folder = ".gemini/antigravity-cli/brain/g1/.system_generated/logs"
        line = {"type": "USER_INPUT", "source": "USER_EXPLICIT", "step_index": 1, "content": "alpha"}
        self.log(f"{folder}/transcript_full.jsonl", json.dumps(line))
        event = {"transcriptPath": f"{self.home}/{folder}/transcript.jsonl"}
        self.recall("save", "-", stdin=json.dumps(event))
        self.assertEqual(self.texts(), ["alpha"])

    def roam(self, session: str, *entries: dict) -> Path:
        pis = "Library/Application Support/Pi/pis" if sys.platform == "darwin" else ".local/share/pi/pis"
        pi = self.home / pis / "default"
        path = pi / f"workers/{session}/store.sqlite"
        for folder in (path.parent, pi / "server"):
            folder.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(pi / "server/store.sqlite") as db:
            db.execute(
                'create table if not exists "pi.sessions.store:pi.sessions.agents" (session text, location text)'
            )
            location = json.dumps({"folder": "/app"})
            db.execute('insert into "pi.sessions.store:pi.sessions.agents" values (?, ?)', (session, location))
        path.unlink(missing_ok=True)
        with sqlite3.connect(path) as db:
            db.execute('create table "pi.harness.durable:entries" (id integer primary key, record text)')
            for number, record in enumerate(entries, 1):
                raw = json.dumps({**record, "id": number})
                db.execute('insert into "pi.harness.durable:entries" values (?, ?)', (number, raw))
        return path

    def test_roam_says_who_wrote_an_input_and_keeps_subagents_apart(self) -> None:
        person, agent = {"kind": "person", "name": "Ann"}, {"kind": "conversation", "name": "main"}
        log = self.roam(
            "r1",
            roam_entry(1, "user", "<sender/>", "alpha @a.txt", "<mention>", author=person, mentions=[{"blocks": 1}]),
            roam_entry(1, "user", "<sender/>", "<chat/>", "beta", author=person, chat={"messages": 1}),
            roam_entry(1, "assistant", "gamma"),
            roam_entry(7, "user", "<sender/>", "delta", author=agent),
            roam_entry(1, "user", "a summary"),
        )
        self.recall("save", str(log))
        rows = self.recall("sql", "select who, project, session, text from lines order by line").splitlines()[1:]
        expected = [
            ("user", "/app", "r1", "alpha @a.txt"),
            ("user", "/app", "r1", "beta"),
            ("agent", "/app", "r1", "gamma"),
            ("agent", "/app", "7@r1", "delta"),
            ("agent", "/app", "r1", "a summary"),
        ]
        self.assertEqual([tuple(row.split("\t")) for row in rows], expected)

    def test_a_roam_store_that_grows_or_loses_its_end_gives_each_line_once(self) -> None:
        alpha, beta, gamma = (roam_entry(1, "assistant", text) for text in ("alpha", "beta", "gamma"))
        self.roam("r1", alpha)
        self.recall("save")
        self.roam("r1", alpha, beta, beta)
        self.recall("save")
        self.assertEqual(self.texts(), ["alpha", "beta", "beta"])
        self.roam("r1", alpha, {**gamma, "model": [{**gamma["model"][0], "timestamp": 1767225601000}]})
        self.recall("save")
        self.assertEqual(self.texts(), ["alpha", "beta", "beta", "gamma"])

    def opencode(
        self,
        session: str,
        *messages: tuple[str, dict, tuple[dict, ...]],
        parent: str | None = None,
        fork: str | None = None,
        copied: int = 0,
    ) -> Path:
        file = self.home / ".local/share/opencode/opencode.db"
        file.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(file) as db:
            db.executescript("""
                create table if not exists session_v2 (
                  id text primary key, parent_id text, directory text, fork_session_id text, time_created integer
                );
                create table if not exists session_message (id text, session_id text, type text, seq, time_created, data);
                create table if not exists session_part (message_id text, ordinal integer, data text);
            """)
            db.execute("insert or replace into session_v2 values (?, ?, '/app', ?, 1000)", (session, parent, fork))
            db.execute("delete from session_part where message_id like ?", (f"{session}.%",))
            db.execute("delete from session_message where session_id = ?", (session,))
            for seq, (kind, data, parts) in enumerate(messages, 1):
                message = (f"{session}.{seq}", session, kind, seq, 999 if seq <= copied else 1000, json.dumps(data))
                db.execute("insert into session_message values (?, ?, ?, ?, ?, ?)", message)
                for ordinal, part in enumerate(parts):
                    db.execute("insert into session_part values (?, ?, ?)", (message[0], ordinal, json.dumps(part)))
        return file / session

    def test_opencode_says_who_wrote_each_line(self) -> None:
        state = {"status": "completed", "input": {"path": "a"}, "content": [{"type": "text", "text": "delta"}]}
        failed = {"status": "error", "input": {}, "error": {"message": "epsilon"}}
        answer = opencode_message(
            "assistant",
            {"type": "reasoning", "text": "hidden"},
            {"type": "text", "text": "gamma"},
            {"type": "tool", "name": "read", "state": state},
            {"type": "tool", "name": "shell", "state": failed},
        )
        prompt = opencode_message("user", text="alpha <system-reminder>x</system-reminder>")
        self.opencode("s1", prompt, answer, opencode_message("idle"))
        self.opencode("s2", opencode_message("user", text="beta"), parent="s1")
        self.recall("save")
        query = "select who, project, session, line, text from lines order by session, id"
        rows = [tuple(row.split("\t")) for row in self.recall("sql", query).splitlines()[1:]]
        expected = [
            ("user", "/app", "s1", "1", "alpha"),
            ("agent", "/app", "s1", "2", "gamma"),
            ("tool", "/app", "s1", "2", 'read {"path": "a"} shell {}'),
            ("tool", "/app", "s1", "2", "delta epsilon"),
            ("agent", "/app", "s2", "1", "beta"),
        ]
        self.assertEqual(rows, expected)

    def test_an_opencode_hook_saves_its_session_and_waits_for_the_message_that_is_not_complete(self) -> None:
        prompt = opencode_message("user", text="alpha")
        half, whole = {"type": "text", "text": "be"}, {"type": "text", "text": "beta"}
        self.opencode("s2", opencode_message("user", text="other"))
        log = self.opencode("s1", prompt, opencode_message("assistant", half, done=False))
        self.recall("save", str(log))
        self.assertEqual(self.texts(), ["alpha"])
        self.opencode("s1", prompt, opencode_message("assistant", whole))
        self.recall("save", str(log))
        self.assertEqual(self.texts(), ["alpha", "beta"])

    def test_an_opencode_message_that_never_ended_does_not_block_the_next_ones(self) -> None:
        dead = opencode_message("assistant", {"type": "text", "text": "alpha"}, done=False)
        self.recall("save", str(self.opencode("s1", dead, opencode_message("user", text="beta"))))
        self.assertEqual(self.texts(), ["alpha", "beta"])

    def test_an_opencode_fork_does_not_repeat_the_lines_of_its_first_session(self) -> None:
        alpha, beta = opencode_message("user", text="alpha"), opencode_message("user", text="beta")
        self.opencode("s1", alpha)
        self.opencode("s2", alpha, beta, fork="s1", copied=1)
        self.recall("save")
        self.assertEqual(self.texts(), ["alpha", "beta"])

    def test_the_claude_code_log_of_an_opencode_session_is_left_out(self) -> None:
        copy = json.dumps({**json.loads(said("u1", "alpha")), "entrypoint": "opencode"})
        self.log(".claude/projects/x/c1.jsonl", copy)
        self.log(".claude/projects/x/c2.jsonl", said("u2", "beta"))
        self.recall("save")
        self.assertEqual(self.texts(), ["beta"])

    def test_an_opencode_file_that_recall_cannot_read_does_not_block_the_others(self) -> None:
        self.log(".local/share/opencode/opencode.db", "not a database, but long enough to have a header" * 9)
        self.pi("s1", entry(1, "user", "alpha"))
        self.recall("save")
        self.assertEqual(self.texts(), ["alpha"])

    def test_a_store_on_another_machine(self) -> None:
        self.pi("s1", entry(1, "user", "zebra it's"))
        self.recall("save", store="server:")
        self.assertIn("[zebra] it's", self.recall("search", "zebra", store="server:"))
        self.assertTrue((self.server / ".local/state/recall/store.sqlite").exists())
        self.assertFalse(self.default.exists())
        self.pi("s2", entry(2, "user", "beta"))
        self.recall("save", store="server:~/other.sqlite")
        self.assertEqual(self.texts("server:~/other.sqlite"), ["beta"])
        self.assertTrue((self.server / "other.sqlite").exists())

    def test_a_store_that_is_away_gets_the_lines_later(self) -> None:
        up = (self.home / "bin/ssh").read_text()
        self.fake_ssh("exit 255")
        log = self.pi("s1", entry(1, "user", "alpha"))
        self.recall("save", str(log), store="server:", check=False)
        self.fake_ssh(up)
        self.recall("save", str(log), store="server:")
        self.assertEqual(self.texts("server:"), ["alpha"])

    def test_a_log_that_grows_or_is_rewritten_gives_each_line_once(self) -> None:
        self.pi("s1", entry(1, "user", "alpha"))
        self.recall("save")
        self.pi("s1", entry(1, "user", "alpha"), entry(2, "user", "beta"))
        self.recall("save")
        self.pi("s1", entry(3, "user", "gamma"), entry(1, "user", "alpha"))
        self.recall("save")
        self.assertEqual(self.texts(), ["alpha", "beta", "gamma"])

    def test_a_save_for_later_returns_first_and_still_saves(self) -> None:
        self.pi("s1", entry(1, "user", "beta"))
        self.recall("save")
        log = self.pi("s2", entry(2, "user", "alpha"))
        self.recall("save", "--later", str(log))
        self.assertNotIn("alpha", self.texts())
        stop = time.monotonic() + 10
        while "alpha" not in self.texts():
            self.assertLess(time.monotonic(), stop, "the save never came")
            time.sleep(0.1)

    def test_one_bad_log_does_not_block_the_others(self) -> None:
        self.pi("a", entry(1, "user", "half an emoji \ud83d"))
        self.pi("b", entry(2, "user", "alpha")).chmod(0)
        self.pi("c", json.dumps({"type": "message", "id": "e3"}), entry(4, "user", "beta"))
        self.recall("save", check=False)
        self.assertEqual(self.texts(), ["beta", "half an emoji ?"])

    def test_the_sql_example_of_the_help_works(self) -> None:
        self.pi("s1", entry(1, "user", "invoice rounding"))
        self.recall("save")
        example = self.recall("--help").split("is slow:")[1].split("positional")[0].strip()
        self.assertIn("invoice rounding", self.recall("sql", example))


if __name__ == "__main__":
    unittest.main()
