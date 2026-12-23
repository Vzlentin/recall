# recall

Search everything that was said in any agent session: Pi, Claude Code and agy.

The raw session logs are the only source. `recall` puts them in SQLite files with full-text search. Nothing is summarized, so nothing goes stale.

```text
recall search WORDS         what you said comes first
recall read SESSION LINE    the conversation around a line
recall sql "select ..."     read-only
```

## How it stays up to date

```text
agent-stops | recall follow
```

Each time an agent stops, `agent-stops` prints its name and its session, with a tab between them. `recall follow` indexes the new lines of that session. Anything that prints the same lines can feed it.

Run `setup`, then `recall/service`. It installs that pipe as a service, with launchd or systemd, and restarts it when you run it again. With `--if-installed` it only restarts, for an update script. On Linux the service stops when you log out, unless you run `loginctl enable-linger`. A server that only receives sessions doesn't need the service.

To remove it:

```sh
launchctl bootout gui/$(id -u)/local.recall; rm ~/Library/LaunchAgents/local.recall.plist   # macOS
systemctl --user disable --now recall; rm ~/.config/systemd/user/recall.service             # Linux
```

An agent that runs outside Rex and Herdr is indexed at the next start of the service, or with `recall save`.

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
- When the server is away, the next `recall save` sends what it missed.

A search only asks the store of the folder you are in. To search acme, run it from `~/work/acme`. An answer becomes part of the session that asked, so a wider search would carry acme lines to the server.

`recall search --here` asks `local` on this machine, where the sessions of unknown folders are.

After you change an `.envrc` or the file, run `recall save`. It moves the sessions, as long as their raw logs still exist.

## Tell your agents

One line in their global instructions is enough:

> Before you state a past decision, a rule or who said it, run `recall search WORDS`, then `recall read SESSION LINE` for the context. Quote the line with its date. If two lines conflict, show both. If you find nothing, say so.

## Add an agent

Add its parser to `formats.py`: where its files are, the folders of a session, and which lines a person typed.

## Test

The tests need direnv.

```sh
python3 -m unittest discover -s recall/tests
```
