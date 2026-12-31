<h1 align="center">attnroute</h1>

<p align="center">See where your Claude Code usage goes, and waste less of it.</p>

<p align="center">
  <a href="https://pypi.org/project/attnroute/"><img src="https://img.shields.io/pypi/v/attnroute.svg" alt="PyPI"></a>
  <a href="https://github.com/jeranaias/attnroute/actions/workflows/ci.yml"><img src="https://github.com/jeranaias/attnroute/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/jeranaias/attnroute/blob/master/LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>

<img src="https://raw.githubusercontent.com/jeranaias/attnroute/master/docs/dashboard.jpg" alt="The attnroute dashboard: total cost, where you could spend less, and cost by day (sample data)" width="100%">
<p align="center"><sub>Sample data</sub></p>

```bash
pipx install attnroute
attnroute ui
```

That reads the transcripts Claude Code already keeps on your computer and shows what they cost.
Nothing is installed into Claude Code yet, and nothing leaves your machine.

To start saving, add the hooks:

```bash
attnroute init
```

From then on you don't have to run anything. Ask Claude **"show me my usage"**: it opens the
dashboard, tells you the largest item, and offers to change the setting for you.

`attnroute uninstall` takes it all out again.

## What it does

**Shows where the money goes.** By day, model and project, with your own sessions apart from
subagents. It names specific waste with a dollar amount and the setting that fixes it: subagents
on an expensive model, sessions left idle until their cache expired, contexts that grew too
large. Nothing is changed unless you say so.

**Shortens long command output.** A 40,000-character test log is sent again with every later
message. attnroute keeps the start and the end, keeps the full text for up to a day, and
tells Claude where it is. Exit codes stay the same.

**Keeps decisions.** Notes Claude saves during a session come back when the context is compacted,
along with the files edited and the last test result. Notes you save yourself belong to the
project folder, and every new session there starts with them.

```bash
attnroute note add --kind ruling "Prices are stored in cents"
```

## Does it work?

Measured on one developer's daily work with Claude Code, not in a lab:

| | |
|---|---|
| Bash output sent back to the model | **24.9% less** (95% interval 16.9% to 29.4%) |
| How | Randomized: 14,890 commands with the cap, 15,078 without, 18 sessions, from 20 November 2026 |
| Since 4 November 2026 | 1,366 long results shortened, about 5.7 million tokens removed |

That is Bash output, not the whole bill. Our rough estimate for the bill is about 3% of
cache-read tokens, and we haven't proved an effect on the total. The larger savings usually come
from what the dashboard finds. In one week of the same developer's work, 57% of the cost was
subagents, nearly all on a top model.

You can check it on your own sessions. One command in ten is left alone on purpose, so there is
always something to compare with:

```bash
python scripts/cap_trial.py --since 2026-12-01    # from a clone of this repository
```

## Works with

| | Spend report | Notes | Shorter output |
|---|---|---|---|
| Claude Code | yes | automatic | automatic |
| Antigravity | no | automatic | macOS and Linux, when you approve the command |
| Cursor, Codex, Claude Desktop, VS Code and other MCP apps | Claude Code's | on request | no |
| ChatGPT and claude.ai in a browser | no | no | no |

For an app that supports MCP, add this to its configuration (`mcp.json` in Cursor,
`claude_desktop_config.json` in Claude Desktop):

```json
{ "mcpServers": { "attnroute": { "command": "attnroute", "args": ["mcp"] } } }
```

Codex: `codex mcp add attnroute -- attnroute mcp`. If the app can't find the command, use the full
path that `attnroute status` prints.

A note saved from Cursor is there in Codex, and in the next Claude Code session in that project.
You can ask any of these apps to open the dashboard too. Notes Claude Code saves during a session
stay with that session. An MCP server can't
shorten the output of another tool, which is why that column says no.

## Commands

| | |
|---|---|
| `attnroute ui` | The dashboard |
| `attnroute spend` | The same report in the terminal. `--days 30`, `--json` |
| `attnroute init` | Install the hooks for Claude Code and Antigravity |
| `attnroute uninstall` | Take them out. Notes and logs stay |
| `attnroute note add "..."` | Save a decision |
| `attnroute state handback` | See what the next compaction will bring back |
| `attnroute lever set cap_act off` | Turn the output cap off, in running sessions too |
| `attnroute savings` | Compare sessions with and without, with an interval |
| `attnroute mcp` | MCP server |

`attnroute --help` lists the rest. There is also an optional [context router with plugins](https://github.com/jeranaias/attnroute/blob/master/docs/ROUTER.md)
and a [status board](https://github.com/jeranaias/attnroute/blob/master/docs/go-active.md) for people who run many sessions at once.

## Good to know

- **Prices** are Anthropic's list prices. On a subscription, read the totals as usage, not as a
  bill. A model without a known price is listed and left out of the total.
- **Private.** The reports, the hooks and the MCP server make no network connections, and the
  dashboard only answers to your own computer. The optional parts can: memory compression calls the Claude API,
  semantic search downloads its model once, and the shared team board uses your git remote.
- **No dependencies.** Python 3.10 or newer, on Windows, macOS and Linux.
- **Your settings are safe.** `init` keeps your other hooks, makes a backup, and stops without
  changing anything if the settings file has an error in it.

## Contributing

```bash
git clone https://github.com/jeranaias/attnroute.git
cd attnroute
pip install -e ".[dev]"
pytest tests/
```

A number in this README needs a script or a test behind it. Report security problems as described
in [SECURITY.md](https://github.com/jeranaias/attnroute/blob/master/SECURITY.md). Changes are in the [changelog](https://github.com/jeranaias/attnroute/blob/master/CHANGELOG.md).

MIT licensed. The router builds on ideas from [Aider](https://github.com/paul-gauthier/aider)'s
repository map, [bm25s](https://github.com/xhluca/bm25s) and
[model2vec](https://github.com/MinishLab/model2vec).
