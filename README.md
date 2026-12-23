# recall

Search everything that was said in any agent session: Pi, Claude Code and agy.

The raw session logs are the only source. `recall` puts them in one SQLite file with full-text search. Nothing is summarized, so nothing goes stale. You can delete the index at any time, `recall save` builds it again.

```text
recall search WORDS         what you said comes first
recall read SESSION LINE    the conversation around a line
recall sql "select ..."     read-only
```

## How it stays up to date

```text
mux watch | recall follow
```

Each time an agent stops, `mux watch` prints its name and its session, with a tab between them. `recall follow` indexes the new lines of that session. Anything that prints the same lines can feed it.

An agent that runs outside Rex and Herdr is indexed at the next start of the service, or with `recall save`.

## Two machines

`recall` can send sessions to another machine, and `search` then asks both. `~/.config/recall/spaces.toml` says what stays home:

```toml
machine = "laptop"       # a fixed name, hostnames change with the network
peer = "server"          # an SSH host, leave it out to send nothing
keep_private = true      # false on a machine that must not hold private sessions

[private.acme]
paths = ["/work/acme/"]
words = ["acme"]
```

- One private word, folder or command keeps the whole session home. So does an unknown folder.
- Only the conversation leaves, never tool output.
- Without this file nothing leaves.
- The other machine needs the same `[private]` part, it checks every line again.

A word list can miss something, so look at `recall push --dry` before the first push.

A new word only counts for new lines. To apply it to old ones, delete `~/.local/state/recall/recall.sqlite` on both machines and run `setup` again.

## Tell your agents

One line in their global instructions is enough:

> Before you state a past decision, a rule or who said it, run `recall search WORDS`, then `recall read SESSION LINE` for the context. Quote the line with its date. If two lines conflict, show both. If you find nothing, say so.

## Add an agent

Add its parser to `formats.py`: where its files are, and which lines a person typed.

## Test

```sh
python3 -m unittest discover -s recall/tests
```
