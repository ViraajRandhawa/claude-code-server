---
name: ccs
description: Run, message and look after a team of Claude Code agents on this server with the `ccs` command (Claude Code Server) - start a new agent, send it a message, see what it is doing, wait for CI or a file without polling, stop and reopen agents, and handle the usage-limit PAUSE. Use whenever you are asked to start, add, check on, message, close or reopen an agent or helper, whenever you need to wait for something that takes minutes, and whenever a message starting with [ccs] arrives.
---

# ccs: working in a team of Claude Code agents

Every agent is an interactive Claude Code session in its own tmux (or screen) session. `ccs` registers them in
`$CCS_HOME/sessions` (default `~/agent-teams`), and its keeper timers pause them near the usage limit, wake them after
the reset, nudge them after network or API errors, and restart them after a reboot. Rules for everyone:
`$CCS_HOME/RULES.md`. Your own key is in your first message; your checkpoint is
`$CCS_HOME/teams/<Team>/checkpoints/<key>.md`.

## Look (cheap first)
```
ccs ls                 # every agent: running state, checkpoint state, context size, model
ccs log <key> -n 3     # its last replies, read from the transcript (cheap)
ccs cp <key>           # its checkpoint
ccs peek <key>         # its terminal right now (use when log is not enough)
ccs asks               # every needs-human: line
```

## Talk
```
ccs send <key> "text" --from <your key>     # waits for its prompt, then types it in; kept in its inbox
ccs send <key> - --from <your key> < file   # long text: only a pointer to its inbox is typed
```
One message per finished step, with everything in it. Never acknowledgements: each message costs the receiver a full
turn. `ccs send` refuses while a human has half-typed text in that agent's box; that is on purpose, try later.

## Start a helper
```
ccs new <key> "<Name>" <cwd> --model sonnet --effort medium \
    --brief "What to do, where the files are, when it is done, who to report to (ccs send <you> ...)."
```
Key: lowercase, short (`fe1`, `docs`). Team = first word of the Name unless `--team`. Pick the smallest model that
does the job. Start one agent at a time; `ccs new` waits for free memory and load by itself. Afterwards check it
really started: `ccs log <key> -n 1`.

## Wait without polling
Never sleep-loop or check every few minutes. Register the wait and end your turn:
```
ccs wait <your key> --for gh-run:123456 --then "CI finished: read the result and continue with step 4"
```
Conditions: `file:/abs/path`, `unit-inactive:name.service`, `gh-run:ID[@owner/repo]`, `pr-checks:N[@owner/repo]`,
`log:/abs/path~REGEX`, `at:HH:MM`. `--max 2h` gives up after that long (you are told). `ccs waits` lists them.

## Stop, reopen
```
ccs stop <key>         # types /exit; refused while its checkpoint says working (--force overrides)
ccs reopen <key>       # resumes the same conversation
ccs model <key> haiku  # next start uses it; ccs restart <key> to apply now
```

## Messages from the keeper ([ccs] ...)
- `[ccs] PAUSE`: finish the current command, commit and push work in progress, set your checkpoint to
  `state: paused` with the exact next step, end your turn. Start nothing until the message that clears PAUSE.
- `PAUSE is cleared`: set `state: working` and carry on from your checkpoint.
- `The server restarted` / `context was compacted`: re-read your checkpoint and the newest entries of your inbox
  (`$CCS_HOME/teams/<Team>/inbox/<key>.md`), then continue.
- A nudge after an error: retry the last step.

## Checkpoint
Line 2 is always `state: working|paused|waiting|done`. Set `waiting` the moment a step is done (waiting agents are
not nudged and get compacted when idle), `done` when finished for good (not restarted after a reboot). Anything only
a human can do: a line `needs-human: (MM-DD) what, and where`.

## Phone
`ccs notify update|done|question|urgent "title" "body"` sends a push (ntfy) if one is configured. Never put secrets
or personal details in it.
