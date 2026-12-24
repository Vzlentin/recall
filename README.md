# recall

Bitter lesson pilled agent memory.

`recall` keeps every raw line of your agent sessions and makes it searchable. The agent searches, reads and judges for itself, so the memory gets better when the models do.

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
agent stops -> hook -> recall save --later -> new lines of the JSONL logs -> SQLite + FTS5
```

1. Agents already write each session to a JSONL log. `recall` only reads those logs.
2. Each time an agent stops, its hook runs `recall save --later`. That returns at once and saves in the background a second later.
3. A cursor for each log remembers how far it was read, so a save only parses what is new. It checks the logs of every agent, so if a stop is missed because an agent crashed or a server was away, the next save makes up for it.
4. A small parser for each agent turns the new entries into rows: time, project, session, line, text, and who said it (`user`, `agent`, `tool`, or `unsure`).
5. The rows go in one SQLite table, `lines`. Triggers keep an FTS5 index, `words`, in sync with it. The index ignores case and accents.
6. `recall search` ranks matches with BM25, and what you typed counts double. When too few lines have all the words, it adds lines that have some of them. Tool output is left out unless you add `--who tool`.

The databases and `later.log`, with the errors of the last save that a hook started, are in `~/.local/state/recall`.

To remove it:

```sh
claude plugin uninstall recall@recall
claude plugin marketplace remove recall
pi remove https://github.com/Vzlentin/recall
agy plugin uninstall recall
uv tool uninstall recall
```

## Where sessions go

Each session lives in one store. Its folder chooses which:

```text
recall where ~/work/acme     local:acme
recall where ~               server
```

`RECALL_STORE` names the store. Without it, `recall` uses the one in `~/.config/recall/store`:

- `server`, an SSH host. Sessions go there with their tool output, and it needs `recall` too.
- `local`, this machine. This is also what you get without either.

Export it in your shell profile to choose for all folders. To choose for one folder and everything in it, set it in an `.envrc` there, with [direnv](https://direnv.net):

```sh
export RECALL_STORE=local:acme
```

- Only the folder counts. If you talk about acme in another folder, that session goes to the server.
- One folder that stays home keeps the whole session home, also when the session enters it late. The lines that were on the server are deleted there.
- A save covers the sessions of all folders, and it looks up the `.envrc` of each one. An exported `RECALL_STORE` counts for all folders without their own, so do not set it for one project with another tool.
- An unknown folder stays home. So does a folder with an `.envrc` that is blocked, or that cannot be read because direnv is missing.
- direnv only reads the nearest `.envrc`. One that is deeper needs `source_up`, or its folder goes to the server.
- When the server is away, the next save sends what it missed.

A search only asks the store of the folder you are in. To search acme, run it from `~/work/acme`. An answer becomes part of the session that asked, so a wider search would carry acme lines to the server.

`recall search --here` asks `local` on this machine, where the sessions of unknown folders are.

After you change an `.envrc` or the file, run `recall save`. It moves the sessions, as long as their raw logs still exist.

## Tell your agents

One line in their global instructions is enough:

> Before you state a past decision, a rule or who said it, run `recall search WORDS`, then `recall read SESSION LINE` for the context. Quote the line with its date. If two lines conflict, show both. If you find nothing, say so.

## Add an agent

Add its parser to `src/recall/formats.py`: where its files are, the folders of a session, and which lines a person typed. Then give it a hook in `hooks/` that runs `recall save --later`, and add its install command to this file.

## Test

The tests need direnv and [uv](https://docs.astral.sh/uv/).

```sh
./check
```
