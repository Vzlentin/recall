# recall

Bitter lesson pilled agent memory.

No summaries, no embeddings, no model that decides what is worth remembering. `recall` keeps every raw line of your agent sessions and makes it searchable. The agent searches, reads and judges for itself, so the memory gets better when the models do.

```text
recall search WORDS         what you said comes first
recall read SESSION LINE    the conversation around a line
recall sql "select ..."     read-only
```

## Install

```sh
git clone https://github.com/Vzlentin/recall && ./recall/setup
recall save
```

`setup` links the command, and adds a hook to each agent that it finds in the following list:

| Agent | Event | Hook |
|---|---|---|
| Pi | `agent_settled` | `~/.pi/agent/extensions/recall.ts`, a link |
| Claude Code | `Stop`, `SessionEnd` | a plugin, `recall@recall`, from this repo on GitHub |
| Antigravity | `Stop` | a plugin, which `agy` copies |

Run it again after you install another agent, and restart the agents that are open. It needs Python 3.11, and [direnv](https://direnv.net) to send sessions to a server.

## How it works

```text
agent stops -> hook -> recall save --later -> new lines of the JSONL logs -> SQLite + FTS5
```

1. Agents already write each session to a JSONL log. `recall` only reads those logs.
2. Each time an agent stops, its hook runs `recall save --later`. That returns at once and saves in the background a second later.
3. A cursor for each log remembers how far it was read, so a save only parses what is new. It checks the logs of every agent, so if a stop is missed because an agent crashed or a server was away, the next save makes up for it.
4. A small parser for each agent turns the new entries into rows: time, project, session, line, text, and who said it (`user`, `agent`, `tool`, or `unsure`).
5. The rows go in one SQLite table, `lines`. Triggers keep an FTS5 index, `words`, in sync with it. The index ignores case and accents.
6. `recall search` ranks matches with BM25, and what you typed counts double. When too few lines have all the words, it adds lines that have some of them. Tool output is left out unless you add `--who tool`.

The databases and `later.log`, with the errors of the last save that a hook started, are in `~/.local/state/recall`.

To remove the hooks:

```sh
rm ~/.pi/agent/extensions/recall.ts
claude plugin uninstall recall@recall
claude plugin marketplace remove recall
agy plugin uninstall recall
```

## Where sessions go

Each session lives in one store. Its folder chooses which:

```text
recall where ~/work/acme     local:acme
recall where ~               server
```

`~/.config/recall/store` names the store for everything:

- `server`, an SSH host. Sessions go there with their tool output, and it needs `recall` too.
- `local`, this machine. This is also what you get without the file.

An `.envrc` keeps a folder home, with [direnv](https://direnv.net):

```sh
export RECALL_STORE=local:acme
```

- Only the folder counts. If you talk about acme in another folder, that session goes to the server.
- One folder that stays home keeps the whole session home, also when the session enters it late. The lines that were on the server are deleted there.
- An unknown folder and a blocked `.envrc` stay home.
- direnv only reads the nearest `.envrc`. One that is deeper needs `source_up`, or its folder goes to the server.
- When the server is away, the next save sends what it missed.

A search only asks the store of the folder you are in. To search acme, run it from `~/work/acme`. An answer becomes part of the session that asked, so a wider search would carry acme lines to the server.

`recall search --here` asks `local` on this machine, where the sessions of unknown folders are.

After you change an `.envrc` or the file, run `recall save`. It moves the sessions, as long as their raw logs still exist.

## Tell your agents

One line in their global instructions is enough:

> Before you state a past decision, a rule or who said it, run `recall search WORDS`, then `recall read SESSION LINE` for the context. Quote the line with its date. If two lines conflict, show both. If you find nothing, say so.

## Add an agent

Add its parser to `src/recall/formats.py`: where its files are, the folders of a session, and which lines a person typed. Then give it a hook in `hooks/` that runs `recall save --later`, and add that to `setup`.

## Test

The tests need direnv and [uv](https://docs.astral.sh/uv/).

```sh
./check
```
