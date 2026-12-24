"""Two homes stand for two machines, and a fake ssh runs the command in the home of the other."""

import json
import os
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
