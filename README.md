# Quartermaster

A personal agent: a daily digest, a Notion-mirrored memory, and one
conversation you can reach from Discord or from Claude Code.

![How Quartermaster fits together](docs/architecture.svg)

The diagram's source is `docs/architecture.drawio` (draw.io); `qm web` shows it
at `/architecture`.
`docs/GUIDE.md` is how to use it (`qm web` serves it too). `CLAUDE.md` explains
what exists and why; `docs/IDEAS.md` lists possible additions.

## Three rules

1. **One source of truth per thing.** Notion is human-authored — knowledge,
   todos, wishlists. The vault mirrors it and adds what the agent learns.
   Nothing is authored twice, so there is no sync conflict to resolve.
2. **Mute is permanent, reminding is the default.** Everything nudge-able has an
   ID. It keeps surfacing until you say stop; then it never comes back.
3. **Markdown for what you read, SQLite for what the machine counts.** The
   database never holds the only copy of anything you'd miss.

## Profiles

The bot can sit in a shared server, so who is talking decides which *profile*
answers — and the profile, not a prompt rule, decides what can be reached.
A prompt instruction is not a boundary against someone who can send arbitrary
text. Different working directories, tool lists and a path-checking hook are.
Details in `CLAUDE.md`.

The **vault lives outside this repo** (set via `QM_VAULT_PATH`) and is its own
private git repo. Code and personal data version separately.

## Setup

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[bot,integrations,dev]"
cp .env.example .env          # then fill it in
./.venv/Scripts/qm.exe doctor # tells you what's still missing
./.venv/Scripts/qm.exe init   # create the vault
./.venv/Scripts/qm.exe sync   # pull Notion
git config core.hooksPath .githooks
```

The hook scans staged content for credentials and personal identifiers and
blocks the commit. This repo is public and git history is permanent.

## Status

**v1.0.0**, complete and running daily: the Notion mirror, the Discord bot
and moderation, Google, Microsoft To Do and ListenBrainz, the daily digest, the
service and night chores, backups, game servers over Tailscale, and the
knowledge upkeep (lessons, decisions, reconcile, Notion hygiene). Things get
added as they're wanted; [docs/IDEAS.md](docs/IDEAS.md) lists possibilities.

## Tests

```bash
./.venv/Scripts/python.exe -m pytest tests/ -q
```
