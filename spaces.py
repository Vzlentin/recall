"""Which sessions may leave this machine.

A session belongs to one space. `open` may go to the peer. Everything else stays here:
  <client>   it ran in a folder of the client, a command used one, or somebody named the client
  unsorted   nobody knows where it ran
The rules are in ~/.config/recall/spaces.toml. Without that file nothing leaves.
"""

import os
import platform
import re
import tomllib
from pathlib import Path
from typing import NamedTuple

CONFIG = Path(os.environ.get("RECALL_CONFIG", Path.home() / ".config/recall/spaces.toml"))
# A laptop can change its hostname with the network, so give it a fixed name with `machine`.
HOSTNAME = platform.node().split(".")[0]
OPEN, UNSORTED = "open", "unsorted"
SCRATCH = re.compile(r"^(/private)?/(tmp|var)/")


class Rules(NamedTuple):
    known: bool
    machine: str
    peer: str
    keep_private: bool
    paths: dict[str, re.Pattern]
    words: dict[str, re.Pattern]


def load() -> Rules:
    if not CONFIG.exists():
        return Rules(False, HOSTNAME, "", True, {}, {})
    raw = tomllib.loads(CONFIG.read_text())
    private = raw.get("private", {})
    return Rules(
        True,
        raw.get("machine", HOSTNAME),
        raw.get("peer", ""),
        raw.get("keep_private", True),
        {name: re.compile("|".join(rule["paths"]), re.I) for name, rule in private.items()},
        {name: re.compile("|".join(rule["words"]), re.I) for name, rule in private.items()},
    )


def of_folder(rules: Rules, folder: str) -> str:
    if not rules.known or not folder or SCRATCH.search(folder):
        return UNSORTED
    return next((name for name, paths in rules.paths.items() if paths.search(folder + "/")), OPEN)


def of_line(rules: Rules, who: str, text: str, is_call: bool) -> str:
    """Speech counts for words and paths. A tool call counts for paths: the agent acted on the folder.

    Tool output does not count. It never leaves, and a plain listing would taint personal sessions.
    """
    speech = who != "tool"
    for name, paths in rules.paths.items():
        if (speech or is_call) and paths.search(text) or speech and rules.words[name].search(text):
            return name
    return OPEN
