"""The split is a promise to clients: what is private never leaves the machine."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RECALL = Path(__file__).parent.parent / "recall.py"
CONFIG = '''machine = "laptop"
peer = "nowhere"
[private.acme]
paths = ["/work/acme/"]
words = ["acme", "wile coyote"]
'''


def entry(number: int, role: str, text: str) -> str:
    message = {"role": role, "content": [{"type": "text", "text": text}]}
    return json.dumps({"type": "message", "id": f"e{number}", "timestamp": f"2026-01-01T00:00:{number:02}Z", "message": message})


def call(number: int, command: str) -> str:
    content = [{"type": "toolCall", "name": "bash", "arguments": {"command": command}}]
    message = {"role": "assistant", "content": content}
    return json.dumps({"type": "message", "id": f"e{number}", "timestamp": f"2026-01-01T00:00:{number:02}Z", "message": message})


class Split(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp())
        self.logs = self.home / ".pi/agent/sessions/x"
        self.logs.mkdir(parents=True)
        self.config = self.home / "spaces.toml"
        self.config.write_text(CONFIG)

    def recall(self, *args: str, stdin: str = "", db: str = "a") -> str:
        env = {**os.environ, "HOME": str(self.home), "RECALL_DB": str(self.home / db), "RECALL_CONFIG": str(self.config), "PI_SESSION_ID": ""}
        return subprocess.run([sys.executable, str(RECALL), *args], input=stdin, capture_output=True, text=True, env=env, check=True).stdout

    def log(self, name: str, cwd: str, *lines: str) -> None:
        with (self.logs / f"t_{name}.jsonl").open("a") as file:
            if cwd:
                file.write(json.dumps({"type": "session", "cwd": cwd}) + "\n")
            file.writelines(line + "\n" for line in lines)
        self.recall("save")

    def assert_only_control_leaves(self) -> None:
        """An open session leaves, so an empty result cannot pass for a kept secret."""
        self.log("control", "/home/me/app", entry(50, "user", "control line"))
        sent = [json.loads(line)["row"][-1] for line in self.recall("push", "--dry").splitlines()]
        self.assertEqual(sent, ["control line"])

    def test_session_that_turns_private_is_dropped(self) -> None:
        self.log("s1", "/home/me/app", entry(1, "user", "alpha"))
        self.log("s1", "", entry(2, "user", "now for acme"))
        self.assert_only_control_leaves()

    def test_a_machine_that_keeps_no_private_lines_forgets_them(self) -> None:
        self.config.write_text("keep_private = false\n" + CONFIG)
        self.log("s1", "/home/me/app", entry(1, "user", "zebra"), entry(2, "user", "for acme"))
        self.log("s2", "", entry(3, "user", "zebra at acme"))
        self.log("s3", "/home/me/app", entry(4, "user", "zebra stays"))
        self.assertEqual(self.recall("sql", "select text from lines").split("\n")[1:-1], ["zebra stays"])

    def test_the_sql_example_of_the_help_works(self) -> None:
        self.log("s1", "/home/me/app", entry(1, "user", "invoice rounding"))
        example = self.recall("--help").split("is slow:")[1].split("positional")[0].strip()
        self.assertIn("invoice rounding", self.recall("sql", example))

    def test_a_folder_that_is_known_late_frees_or_keeps_the_whole_session(self) -> None:
        self.log("s1", "", entry(1, "user", "first line"))
        self.log("s2", "", entry(2, "user", "acme said so"))
        self.assertEqual(self.recall("push", "--dry").strip(), "")
        self.log("s1", "/home/me/app", entry(3, "user", "second line"))
        self.log("s2", "/home/me/app", entry(4, "user", "third line"))
        sent = [json.loads(line)["row"][-1] for line in self.recall("push", "--dry").splitlines()]
        self.assertEqual(sent, ["first line", "second line"])

    def test_open_speech_leaves_without_tool_output(self) -> None:
        self.log("s1", "/home/me/app", entry(1, "user", "use tabs"), entry(2, "toolResult", "secret dump"))
        self.assertIn("use tabs", self.recall("push", "--dry"))
        self.assertNotIn("secret dump", self.recall("push", "--dry"))

    def test_client_folder_word_and_path_stay(self) -> None:
        self.log("s1", "/work/acme/api", entry(1, "user", "alpha"))
        self.log("s2", "/home/me/app", entry(2, "user", "beta"), entry(3, "assistant", "as Wile Coyote said"))
        self.log("s3", "/home/me/app", entry(4, "user", "gamma"), call(5, "cat /work/acme/rules.md"))
        self.assert_only_control_leaves()

    def test_unknown_folder_and_missing_rules_stay(self) -> None:
        self.log("s1", "", entry(1, "user", "alpha"))
        self.config.unlink()
        self.log("s2", "/home/me/app", entry(2, "user", "beta"))
        self.config.write_text(CONFIG)
        self.assert_only_control_leaves()

    def test_receiver_refuses_private_lines_and_forgets_the_session(self) -> None:
        good = ["u1", "2026", "mac", "pi", "/home/me/app", "s1", 1, "user", "zebra"]
        bad = ["u2", "2026", "mac", "pi", "/home/me/app", "s1", 2, "user", "zebra for acme"]
        self.recall("take", stdin="\n".join(json.dumps({"row": row}) for row in (good, bad)), db="b")
        self.assertNotIn("zebra", self.recall("search", "zebra", "--here", db="b"))

    def test_receiver_forgets_a_session_that_turned_private(self) -> None:
        row = ["u1", "2026", "mac", "pi", "/home/me/app", "s1", 1, "user", "zebra"]
        self.recall("take", stdin=json.dumps({"row": row}), db="b")
        self.assertIn("zebra", self.recall("search", "zebra", "--here", db="b"))
        self.recall("take", stdin=json.dumps({"drop": ["pi", "s1"]}), db="b")
        self.assertNotIn("zebra", self.recall("search", "zebra", "--here", db="b"))


if __name__ == "__main__":
    unittest.main()
