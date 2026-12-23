# recall

Search everything that was said in any agent session: Pi, Claude Code and Antigravity.

The raw session logs are the only source. `recall` puts them in SQLite files with full-text search. Nothing is summarized, so nothing goes stale.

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

`setup` links the command, and adds a hook to each agent that it finds:

| Agent | Event | Hook |
|---|---|---|
| Pi | `agent_settled` | `~/.pi/agent/extensions/recall.ts`, a link |
| Claude Code | `Stop`, `SessionEnd` | `~/.claude/skills/recall`, a link to a plugin |
| Antigravity | `Stop` | a plugin, which `agy` copies |

Run it again after you install another agent, and restart the agents that are open. It needs Python 3.11, and [direnv](https://direnv.net) to send sessions to a server.

## How it stays up to date

Each time an agent stops, its hook runs `recall save --later`. That returns at once, and a second later it indexes the new lines of every session. When a stop is missed, because an agent crashed or a server was away, the next one makes up for it.

`~/.local/state/recall/later.log` has the errors of the last save that a hook started.

To remove the hooks:

```sh
rm ~/.pi/agent/extensions/recall.ts ~/.claude/skills/recall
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

Add its parser to `formats.py`: where its files are, the folders of a session, and which lines a person typed. Then give it a hook in `hooks/` that runs `recall save --later`, and add that to `setup`.

## Test

The tests need direnv and [uv](https://docs.astral.sh/uv/).

```sh
npm ci && npm run check
```
