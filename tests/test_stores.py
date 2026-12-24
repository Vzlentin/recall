"""The split is a promise to clients: the sessions of a client folder never leave the machine.

Two homes stand for two machines, and a fake ssh runs the command in the home of the other. direnv is the real one.
"""

import json
import os
import shutil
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


class Stores(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.server = self.home / "server"
        self.app, self.acme, self.other = (self.home / name for name in ("app", "work/acme", "work/other"))
        self.logs, self.claude_logs = self.home / ".pi/agent/sessions/x", self.home / ".claude/projects/x"
        remote_bin, config = self.server / ".local/bin", self.home / ".config/recall"
        for folder in (
            self.app,
            self.acme / "api",
            self.other,
            self.home / "bin",
            remote_bin,
            config,
            self.logs,
            self.claude_logs,
        ):
            folder.mkdir(parents=True)
        (remote_bin / "recall").symlink_to(RECALL)
        self.default = config / "store"
        self.default.write_text("server\n")
        self.server_is_up()
        self.envrc(self.acme, "local:acme")
        self.envrc(self.other, "local:other")

    def run_in(self, home: Path, *command: str, cwd: Path | None = None, check: bool = True) -> str:
        env = {
            "HOME": str(home),
            "XDG_DATA_HOME": str(self.home / "data"),
            "PATH": f"{self.home}/bin:{Path(sys.executable).parent}:{os.environ['PATH']}",
        }
        return subprocess.run(command, capture_output=True, text=True, env=env, cwd=cwd or self.app, check=check).stdout

    def recall(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        return self.run_in(self.home, str(RECALL), *args, cwd=cwd, check=check)

    def envrc(self, folder: Path, store: str) -> None:
        (folder / ".envrc").write_text(f"export RECALL_STORE={store}\n")
        self.run_in(self.home, "direnv", "allow", str(folder / ".envrc"))

    def fake_ssh(self, script: str) -> None:
        ssh = self.home / "bin/ssh"
        ssh.write_text(f"#!/bin/sh\necho asked >> '{self.home}/asked'\n{script}\n")
        ssh.chmod(0o755)

    def server_is_up(self, then: str = "") -> None:
        self.fake_ssh(f"for command; do :; done\nHOME='{self.server}' sh -c \"$command\"\n{then}")

    def pi(self, name: str, cwd: Path | None, *lines: str) -> Path:
        path = self.logs / f"t_{name}.jsonl"
        header = [json.dumps({"type": "session", "cwd": str(cwd)})] if cwd else []
        path.write_text("".join(line + "\n" for line in [*header, *lines]))
        return path

    def claude(self, *turns: tuple[Path, str]) -> None:
        lines = [
            {
                "type": "user",
                "uuid": f"c{number}",
                "timestamp": "2026",
                "cwd": str(cwd),
                "message": {"role": "user", "content": text},
            }
            for number, (cwd, text) in enumerate(turns)
        ]
        (self.claude_logs / "c1.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))

    def on_server(self) -> list[str]:
        """Saves, with one more open session, so that an empty server cannot pass for a kept secret."""
        self.pi("control", self.app, entry(50, "user", "control"))
        self.recall("save", check=False)
        texts = self.run_in(self.server, str(RECALL), "sql", "--here", TEXTS).splitlines()[1:]
        self.assertIn("control", texts)
        return [text for text in texts if text != "control"]

    def in_acme(self) -> list[str]:
        return self.recall("sql", TEXTS, cwd=self.acme).splitlines()[1:]

    def test_a_client_folder_stays_and_the_rest_goes_to_the_server(self) -> None:
        self.pi("s1", self.acme / "api", entry(1, "user", "alpha"))
        self.pi("s2", self.app, entry(2, "user", "beta"), entry(3, "toolResult", "gamma"))
        self.assertEqual(self.on_server(), ["beta", "gamma"])
        self.assertEqual(self.in_acme(), ["alpha"])

    def test_a_shell_in_a_client_folder_does_not_choose_for_the_others(self) -> None:
        self.pi("s1", self.app, entry(1, "user", "alpha"))
        self.pi("s2", self.other, entry(2, "user", "beta"))
        self.run_in(self.home, "direnv", "exec", str(self.acme), str(RECALL), "save")
        self.assertEqual(self.on_server(), ["alpha"])
        self.assertFalse((self.home / ".local/state/recall/acme.sqlite").exists())

    def test_an_exported_store_counts_for_the_folders_without_their_own(self) -> None:
        self.pi("s1", self.app, entry(1, "user", "alpha"))
        self.pi("s2", self.acme, entry(2, "user", "beta"))
        for direnv in (["direnv", "exec", str(self.acme)], []):
            self.run_in(self.home, "env", "RECALL_STORE=local:notes", *direnv, str(RECALL), "save")
            notes = self.run_in(self.home, "env", "RECALL_STORE=local:notes", str(RECALL), "sql", TEXTS)
            self.assertEqual(notes.splitlines()[1:], ["alpha"])
            self.assertEqual(self.in_acme(), ["beta"])
        self.assertFalse((self.home / "asked").exists())

    def test_a_deleted_client_folder_stays(self) -> None:
        self.pi("s1", self.acme / "gone/deep", entry(1, "user", "alpha"))
        self.assertEqual(self.on_server(), [])

    def test_a_blocked_envrc_and_an_unknown_folder_stay(self) -> None:
        (self.acme / ".envrc").write_text("export RECALL_STORE=local:acme # an edit blocks the file\n")
        self.pi("s1", self.acme, entry(1, "user", "alpha"))
        self.pi("s2", None, entry(2, "user", "beta"))
        self.assertEqual(self.on_server(), [])

    def test_without_direnv_only_the_folders_with_an_envrc_stay(self) -> None:
        self.pi("s1", self.acme / "api", entry(1, "user", "alpha"))
        self.pi("s2", self.app, entry(2, "user", "beta"))
        for name in ("sh", "env"):
            (self.home / "bin" / name).symlink_to(str(shutil.which(name)))
        self.run_in(self.home, "env", f"PATH={self.home}/bin", str(RECALL), "save")
        self.assertEqual(self.run_in(self.server, str(RECALL), "sql", "--here", TEXTS).splitlines()[1:], ["beta"])
        self.assertIn("alpha", self.recall("sql", "--here", TEXTS))

    def test_without_a_default_nothing_leaves(self) -> None:
        self.default.unlink()
        self.pi("s1", self.app, entry(1, "user", "alpha"))
        self.recall("save")
        self.assertIn("alpha", self.recall("search", "alpha"))
        self.assertFalse((self.home / "asked").exists())

    def test_a_session_that_enters_a_client_folder_comes_home(self) -> None:
        self.claude((self.app, "alpha"))
        self.assertEqual(self.on_server(), ["alpha"])
        self.claude((self.app, "alpha"), (self.acme / "api", "beta"), (self.app, "gamma"))
        self.assertEqual(self.on_server(), [])
        self.assertEqual(self.in_acme(), ["alpha", "beta", "gamma"])

    def test_a_session_comes_home_after_a_delivery_that_broke(self) -> None:
        self.claude((self.app, "alpha"))
        self.server_is_up(then="exit 255")
        self.assertEqual(self.recall("save", check=False).count("claude: 1 files, 0 lines"), 1)
        self.server_is_up()
        self.claude((self.app, "alpha"), (self.acme, "beta"))
        self.assertEqual(self.on_server(), [])
        self.assertEqual(self.in_acme(), ["alpha", "beta"])

    def test_a_server_that_is_away_gets_the_lines_later(self) -> None:
        self.fake_ssh("exit 255")
        self.pi("s1", self.app, entry(1, "user", "alpha"))
        self.pi("s2", self.acme, entry(2, "user", "beta"))
        self.recall("save", check=False)
        self.assertEqual(self.in_acme(), ["beta"])
        self.server_is_up()
        self.assertEqual(self.on_server(), ["alpha"])

    def test_a_rewritten_log_replaces_its_lines(self) -> None:
        self.claude((self.app, "alpha"), (self.app, "beta"))
        self.recall("save")
        self.claude((self.app, "gamma"))
        self.assertEqual(self.on_server(), ["gamma"])

    def test_a_client_folder_only_asks_its_own_store(self) -> None:
        self.pi("s1", self.app, entry(1, "user", "zebra one"))
        self.pi("s2", self.acme, entry(2, "user", "zebra two"))
        self.pi("s3", self.other, entry(3, "user", "zebra three"))
        self.recall("save")
        (self.home / "asked").unlink()
        found = self.recall("search", "zebra", cwd=self.acme)
        self.assertIn("[zebra] two", found)
        self.assertNotIn("[zebra] one", found)
        self.assertNotIn("[zebra] three", found)
        self.assertFalse((self.home / "asked").exists())

    def test_the_other_folders_only_ask_the_server(self) -> None:
        """Their sessions go to the server, so a client line that they find would go there too."""
        self.pi("s1", self.app, entry(1, "user", "zebra one"))
        self.pi("s2", self.acme, entry(2, "user", "zebra two"))
        self.recall("save")
        found = self.recall("search", "zebra")
        self.assertIn("[zebra] one", found)
        self.assertNotIn("[zebra] two", found)
        self.assertIn("zebra one", self.recall("read", "s1", "2"))

    def test_here_finds_a_session_of_an_unknown_folder(self) -> None:
        self.pi("s1", None, entry(1, "user", "zebra"))
        self.recall("save")
        self.assertIn("[zebra]", self.recall("search", "--here", "zebra"))

    def test_a_save_for_later_returns_first_and_still_saves(self) -> None:
        self.default.unlink()
        self.pi("s1", self.app, entry(1, "user", "beta"))
        self.recall("save")
        self.pi("s2", self.app, entry(2, "user", "alpha"))
        self.recall("save", "--later")
        self.assertNotIn("alpha", self.recall("sql", TEXTS))
        stop = time.monotonic() + 10
        while "alpha" not in self.recall("sql", TEXTS):
            self.assertLess(time.monotonic(), stop, "the save never came")
            time.sleep(0.1)

    def test_one_bad_log_does_not_block_the_others(self) -> None:
        self.pi("a", self.app, entry(1, "user", "half an emoji \ud83d"))
        self.pi("b", self.app, entry(2, "user", "alpha")).chmod(0)
        self.pi("c", self.app, json.dumps({"type": "message", "id": "e3"}), entry(4, "user", "beta"))
        self.assertEqual(self.on_server(), ["beta", "half an emoji ?"])

    def test_the_sql_example_of_the_help_works(self) -> None:
        self.pi("s1", Path("/home/me/app"), entry(1, "user", "invoice rounding"))
        self.recall("save")
        example = self.recall("--help").split("is slow:")[1].split("positional")[0].strip()
        self.assertIn("invoice rounding", self.recall("sql", example))


if __name__ == "__main__":
    unittest.main()
