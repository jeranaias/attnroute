# The context router and its plugins

Optional. The router looks at each prompt, works out which files it is about, and puts the most
relevant ones into the context. We don't have evidence that it lowers a bill, so `attnroute init`
leaves it out. To add it, or take it out again:

```bash
attnroute init --router
attnroute init --no-router
```

If an earlier version installed it for you, upgrading keeps it.

## Search

It works with no extra packages. These make it better at finding files:

| Install | Adds |
|---|---|
| `pip install "attnroute[search]"` | BM25 and semantic search |
| `pip install "attnroute[graph]"` | Dependency graph (tree-sitter part needs Python 3.12 or older) |
| `pip install "attnroute[compression]"` | Memory compression. This one calls the Claude API when you use it |

`attnroute status` shows which of them are active. `attnroute benchmark` measures the speed and
size of the router's output on your own repository.

Router size figures, such as an outline being about 90% smaller than its file, compare against
content nobody would have sent. They are not savings.

## Plugins in Action

attnroute ships with **4 behavioral plugins** that run with the router. Each one addresses a real Claude Code pain point reported by the community.

### VerifyFirst — Read before you write
> Tracks every file Claude reads. Flags violations when Claude edits a file it never read. Freshness labels degrade over time (fresh → aging → STALE).

<img src="demo_verifyfirst.gif" alt="VerifyFirst — freshness tracking and violation detection" width="100%">

### LoopBreaker — Stop repeating yourself
> Detects when Claude is stuck making the same failing edit. After 5 attempts, injects a "stop and reconsider" intervention with concrete alternative strategies.

<img src="demo_loopbreaker.gif" alt="LoopBreaker — loop detection and intervention" width="100%">

### BurnRate — Know your token budget
> Monitors real-time token usage, calculates burn rate, predicts when you'll hit rate limits. Optional daily/weekly budget alerts.

<img src="demo_burnrate.gif" alt="BurnRate — rate limit tracking and budget alerts" width="100%">

### ContextGuard — Survive compaction
> Predicts when context compaction is coming, then recovers your working file set after it happens. Cross-plugin flag marks all VerifyFirst reads as stale.

<img src="demo_contextguard.gif" alt="ContextGuard — compaction prediction and recovery" width="100%">

Turn one off with `attnroute plugins disable burnrate`, and back on with `enable`.
