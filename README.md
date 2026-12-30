# recall

`recall` installs a hook in your agent that logs each turn into a FTS5 SQLite db for every session. 

## CLI

```text
recall search WORDS         what you said comes first
recall read SESSION LINE    the conversation around a line
recall sql "select ..."     read-only
```

## Install

On macOS, Linux and WSL, with [uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/Vzlentin/recall
```

Then add the hook to each agent that you use, and restart it:

```sh
claude plugin install recall --marketplace Vzlentin/recall
pi install https://github.com/Vzlentin/recall
agy plugin install https://github.com/Vzlentin/recall/tree/main/hooks/agy
pi-roam plugin install git:github.com/Vzlentin/recall
opencode plugin add github:Vzlentin/recall
```

`recall save` indexes the sessions that you already have.

## Update

```sh
uv tool upgrade recall
```

The command is a copy, so a `git pull` in a clone does not update it.

To work on the code, install it from your clone. The command then runs your files, and each edit counts at once:

```sh
git clone https://github.com/Vzlentin/recall && cd recall
uv tool install --force -e .
```

To go back to the released one, run `uv tool install --force git+https://github.com/Vzlentin/recall`.

## How it works

```text
turn ends -> hook -> recall save --later -> new lines of the session log -> SQLite + FTS5
```

1. Agents already write each session to a log: JSONL, or SQLite in Pi Roam and OpenCode. `recall` only reads those logs.
2. After each turn, the hook of the agent runs `recall save --later` with the log of its session. That returns at once and saves in the background a second later.
3. A cursor for each log remembers how far it was read, so a save only parses what is new. If a save fails, the next one of that session catches up. `recall save` does it for all logs.
4. A small parser for each agent turns the new entries into rows: time, project, session, line, text, and who said it (`user`, `agent`, `tool`, or `unsure`).
5. The rows go in one SQLite table, `lines`. Triggers keep an FTS5 index, `words`, in sync with it. The index ignores case and accents.
6. `recall search` ranks matches with BM25, and what you typed counts double. When too few lines have all the words, it adds lines that have some of them. Tool output is left out unless you add `--who tool`.

`~/.local/state/recall/later.log` has the errors of the last save that a hook started.

To remove it:

```sh
claude plugin uninstall recall@recall
claude plugin marketplace remove recall
pi remove https://github.com/Vzlentin/recall
agy plugin uninstall recall
pi-roam plugin remove git:github.com/Vzlentin/recall
opencode plugin remove github:Vzlentin/recall
uv tool uninstall recall
```

## The store

The store is one SQLite file, `$XDG_STATE_HOME/recall/store.sqlite`. To use another one, name it in `$XDG_CONFIG_HOME/recall/config.toml`:

```toml
store = "~/recall.sqlite"
```

`RECALL_STORE` wins over the config. An agent saves and searches in the store of its environment, so set the variable where you want a different one:

```sh
export RECALL_STORE=~/work.sqlite
```

OpenCode runs its agents in one background server, so the environment of that server counts, not the one of your terminal. `opencode --standalone` uses the environment of the terminal.

The store can be on another machine that has `recall`, over SSH: `HOST:PATH`, or `HOST:` for the store that it uses itself.

`recall where` shows the store in use.

## Tell your agents

One line in their global instructions is enough:

> Before you state a past decision, a rule or who said it, run `recall search WORDS`, then `recall read SESSION LINE` for the context. Quote the line with its date. If two lines conflict, show both. If you find nothing, say so.

## Add an agent

Add its parser to `src/recall/formats.py`: where its files are, the folders of a session, and which lines a person typed. Then give it a hook in `hooks/` that runs `recall save --later` with the log of the session, and add its install command to this file.

## Test

```sh
uv run pre-commit install          # once per clone, then each commit runs the checks
uv run pre-commit run --all-files
```
