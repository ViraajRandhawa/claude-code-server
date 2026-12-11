# Architecture

Claude Code Server has no daemon and no database. It is one command, `ccs`, a folder of text files, and three
systemd user units that call `ccs` on a timer.

```
 you / your phone / another Claude
        │  Remote Control (Claude app)        ssh + ccs        ntfy pushes ◄──────────┐
        ▼                                                                              │
 ┌───────────── server, one unprivileged user ─────────────────────────────────────┐  │
 │  tmux -L ccs                                                                     │  │
 │   ├─ ccs-lead   claude --resume <sid> --name Lead --remote-control Lead          │  │
 │   ├─ ccs-fe1    claude --resume <sid> --name "Frontend One" ...                  │  │
 │   └─ ...                                                                         │  │
 │                                                                                  │  │
 │  ~/agent-teams (CCS_HOME)            ~/.claude (Claude Code's own)               │  │
 │   ccs.conf  RULES.md  orders.log      sessions/<pid>.json   live sessions        │  │
 │   sessions  (the agent list)          projects/<cwd>/<sid>.jsonl  transcripts    │  │
 │   teams/<Team>/briefs|checkpoints|inbox                                          │  │
 │   state/  ARMED PAUSE RESUME waits/ log/ccs.log                                  │  │
 │                                                                                  │  │
 │  systemd --user                                                                  │  │
 │   ccs-usage.timer    2 min  → ccs tick usage     PAUSE / wake ───────────────────┼──┘
 │   ccs-watchdog.timer 3 min  → ccs tick watchdog  errors, waits, stalls, compaction│
 │   ccs-boot.service   boot   → ccs boot           resume every open agent          │
 └──────────────────────────────────────────────────────────────────────────────────┘
```

## The pieces

**The sessions list** (`CCS_HOME/sessions`) is the source of truth for which agents exist. One line per agent:

```
key|Name|cwd|session id|terminal|checkpoint|claude args
```

A `#` in front means closed: kept for `ccs reopen`, skipped by the keeper. `#` followed by a space is a comment.
Edit it by hand if you like; `ccs lint` checks the checkpoints it points to.

**An agent** is `claude` running in a tmux session named `ccs-<key>`, on a private tmux socket (`tmux -L ccs`) so
it never mixes with your own tmux sessions. It is started with:

```
claude --dangerously-skip-permissions --session-id <new uuid>      (first start)
       --resume <session id>                                       (every later start)
       <claude_args> <per-agent args, e.g. --model sonnet --effort medium>
       --name <Name> --remote-control <Name>
```

The session id is chosen by `ccs` up front, so the transcript path is known before the agent says a word and the
same conversation is resumed after every restart. Environment variables that Claude Code sets for its own child
processes (`CLAUDECODE`, `CLAUDE_CODE_CHILD_SESSION`, ...) are removed first: an agent started from inside another
Claude session would otherwise not save its transcript and could not be resumed.

**Reading an agent.** `ccs` reads three things, cheapest first:

1. Claude Code's live-session registry, `~/.claude/sessions/<pid>.json` (pid, session id, name, busy or idle);
2. the transcript, `~/.claude/projects/<cwd>/<sid>.jsonl` (last replies, API errors, context size, compactions);
3. the terminal itself (`tmux capture-pane`), only to see whether the input box is empty and the prompt is ready.

**Typing into an agent.** `ccs send` and the keeper type with tmux's paste buffer, then press Enter, and confirm the
turn started. They never type while:

- the agent is busy (unless `--queue`);
- the input box has text in it that `ccs` didn't put there: a person on the server or in the Claude app is typing;
- the terminal shows something other than the normal prompt (a menu, a trust prompt, a login screen).

The prompt is recognised by Claude Code's status line (`bypass permissions on`), the busy state by
`esc to interrupt`. Both strings are configurable (`ready_marker`, `busy_marker`) in case a Claude Code update
changes them.

**The checkpoint** (`teams/<Team>/checkpoints/<key>.md`) is written by the agent itself. Line 2,
`state: working|paused|waiting|done`, is the one thing the keeper reads from it.

**The inbox** (`teams/<Team>/inbox/<key>.md`) gets every message `ccs send` delivers, with a timestamp and sender,
so a message to a stopped or compacted agent isn't lost.

## The keeper

Each tick is a short-lived process; all state is in files, so a crash or reboot loses nothing. Every action is
logged to `state/log/ccs.log`. `ccs disarm` (removes `state/ARMED`) turns all of it off at once.

**`ccs tick usage`** (every 2 min) reads 5-hour and weekly utilization from the endpoint Claude Code's `/usage`
screen uses. When the lowest pause threshold of any working agent is crossed, it writes `state/PAUSE` and types the
PAUSE message into every working agent whose own threshold is crossed. When the window has reset and
`resume_grace_s` has passed, it deletes PAUSE and types the resume message into every paused agent (and every working
agent whose last turn ended on an error). An agent that can't take the message right now is retried by the watchdog.

**`ccs tick watchdog`** (every 3 min):

1. network check; after an outage, every working agent gets a nudge;
2. picks up new session ids (after a `/clear`, Claude Code starts a new transcript);
3. accepts folder-trust prompts;
4. retries resume messages that couldn't be typed;
5. an agent whose last turn ended on an API or network error gets one nudge (rate limits are left to the usage tick;
   an expired login sends an urgent push instead, because typing won't fix it);
6. registered **waits**: checks each condition, types the `--then` text when it is met or `--max` runs out;
7. **stalls**: a working agent idle for `stall_min` minutes with no open wait gets one nudge, and the lead gets a
   one-line report;
8. **compaction**: an idle waiting or done agent above `compact_threshold` tokens gets `/compact`, then a message to
   re-read its checkpoint.

Nudges to one agent are at least `nudge_gap_s` apart.

**`ccs boot`** waits for the network (up to 20 minutes), then starts every open agent whose checkpoint isn't `done`,
one at a time, each after the start gate (free memory ≥ `start_min_mem_mb`, load below `start_max_load`,
`start_gap_s` since the previous start), and types the restart message. Agents that fail to come back are named in an
urgent push.

## Why screen-scraping at all?

Claude Code's interactive UI is what Remote Control attaches to, and it is what keeps the conversation resumable
with every tool and skill. The `-p` (print) mode would be easier to drive but gives up both. So `ccs` keeps agents
interactive and reads as little of the screen as it can; everything else comes from Claude Code's own files.

## heavy-run

`heavy-run [--prio high|normal|low] -- cmd` runs `cmd` under a shared `flock`, waiting while load is above
`--max-load` (default 2 × CPUs). Waiting jobs go in priority order, then arrival order; `heavy-run status` shows
the holder and the queue. Agents use it for builds and test runs so a small server isn't crushed by four compilers
at once. A long low-priority batch can call `heavy-yield` between items: exit code 75 means a higher-priority job is
waiting, so finish the current item and let it in. The lock is `$HEAVY_LOCK` (default
`$XDG_RUNTIME_DIR/heavy.lock`).
