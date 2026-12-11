# Claude Code Server

Run a team of Claude Code agents on your own server, keep them going through usage limits, network drops and reboots,
and steer the whole team from your phone.

> **Unofficial community project.** Claude Code Server is not made, endorsed or supported by Anthropic. "Claude" and
> "Claude Code" are trademarks of Anthropic, PBC. This project drives the official `claude` command-line tool; you
> need your own Claude subscription or API account, and its terms apply to everything your agents do.

Every agent is an ordinary interactive Claude Code session running in its own tmux (or screen) session. Nothing is
patched or wrapped: `ccs` starts the sessions, keeps a list of them, types messages into them, and runs three small
systemd timers (the *keeper*) that look after them while you are away:

- **Usage limits.** Near the 5-hour or weekly limit, every agent is told to commit its work and pause. When the
  window resets, the paused agents are told to carry on.
- **Errors and stalls.** An agent whose last turn ended on a network or API error gets a nudge to continue. So does
  one that says it is working but has sat idle for 45 minutes.
- **Reboots.** After a reboot every open agent is resumed from its own conversation and told what happened.
- **Waiting without polling.** An agent that waits for CI, a file or a time registers the wait and ends its turn;
  the keeper types the follow-up into it when the condition is met.
- **Phone.** Every agent shows up in the Claude app through Remote Control, and `ccs notify` sends ntfy pushes.

It is a small Python program with no dependencies beyond Python 3.9+, curl, and tmux or screen.

## Contents

- [60-second demo](#60-second-demo)
- [Requirements](#requirements)
- [Install](#install)
- [Your first team](#your-first-team)
- [Control it from your phone](#control-it-from-your-phone)
- [Let another Claude steer the team](#let-another-claude-steer-the-team)
- [Usage limits: pause and resume](#usage-limits-pause-and-resume)
- [Reboots](#reboots)
- [Security](#security)
- [Uninstall](#uninstall)
- [FAQ](#faq)
- [Troubleshooting](#troubleshooting)
- Docs: [architecture](docs/architecture.md), [configuration](docs/configuration.md),
  [phone control](docs/phone-control.md), [security](docs/security.md), [troubleshooting](docs/troubleshooting.md)

## 60-second demo

```console
$ git clone https://github.com/ViraajRandhawa/claude-code-server.git && cd claude-code-server
$ ./install.sh
$ ccs new lead "Lead" ~/myapp --model opus \
      --brief "You are the lead for myapp. Keep the TODO list in TODO.md moving; start helpers when it helps."
lead: up and working on its first message
$ ccs new fe1 "Frontend One" ~/myapp --model sonnet --brief "Fix the layout bugs in issue #12. Report to lead."
fe1: up and working on its first message
$ ccs ls
KEY        NAME                   STATE     CHECKPOINT CONTEXT  MODEL/EFFORT
lead       Lead                   busy      working        18k  opus/default
fe1        Frontend One           idle      waiting        41k  sonnet/default
$ ccs send fe1 "Also check the mobile breakpoint." --from me
$ ccs log fe1 -n 1
```

Open the Claude app on your phone: both agents are listed under their names, and you can read and type into either.

## Requirements

- Linux with systemd (Debian 12+, Ubuntu 22.04+ and Raspberry Pi OS are tested; any distribution with a systemd user
  session should work). macOS and WSL work for the commands, but the timers need systemd; see the FAQ.
- Python 3.9 or newer, `curl`, and `tmux` (preferred) or `screen`.
- [Claude Code](https://docs.claude.com/en/docs/claude-code) installed and logged in **as the same user** that will
  run the agents. Run `claude` once by hand, log in, and accept the prompts; agents reuse that login.
- Memory: about 300-500 MB per running agent. A 4 GB machine runs 4-6 comfortably.

## Install

Make an ordinary user for the agents (not root, not your admin account; see [Security](#security)), log in as it,
then:

```bash
sudo apt install -y python3 curl tmux git          # Debian / Ubuntu
git clone https://github.com/ViraajRandhawa/claude-code-server.git ~/claude-code-server
cd ~/claude-code-server
./install.sh
ccs verify
```

`install.sh` is safe to run again. It:

1. links `ccs`, `heavy-run` and `heavy-yield` into `~/.local/bin`;
2. creates `~/agent-teams` (`ccs.conf`, `RULES.md`, the sessions list, `teams/`, `state/`) without touching files
   that already exist;
3. links the `ccs` skill into `~/.claude/skills`, so every agent knows the commands;
4. installs and starts the keeper: `ccs-usage.timer` (every 2 min), `ccs-watchdog.timer` (every 3 min) and
   `ccs-boot.service` (at boot);
5. turns on *linger* for your user, so the timers and agents keep running after you log out and start at boot. If it
   can't, it tells you to run `sudo loginctl enable-linger $USER`.

Options: `--no-systemd` (commands only), `--no-skill`, `--uninstall`. To put the home folder elsewhere, set
`CCS_HOME` in your shell profile *and* in the units (`systemctl --user edit ccs-usage.service` etc.), or simply
symlink `~/agent-teams`.

Update later with `git pull && ./install.sh`.

## Your first team

A team is a lead plus helpers. The lead takes your instructions and starts, steers and closes the helpers; the
keeper looks after all of them.

**1. Edit the rules.** `~/agent-teams/RULES.md` is what every agent reads first: who has authority, how to report,
the checkpoint format, what needs a human. The template is a sensible start; adjust it to your work.

**2. Start the lead.**

```bash
ccs new lead "Lead" ~/myapp --model opus --brief-file ~/lead-brief.md
```

`ccs new` creates `teams/Lead/{briefs,checkpoints,inbox}`, saves the brief, writes a checkpoint, adds the agent to
`~/agent-teams/sessions`, waits until the machine has memory and load to spare, starts Claude Code in a tmux
session called `ccs-lead`, accepts the folder-trust prompt, and types the first message (rules, brief, checkpoint).
The key `lead` is special only in that the keeper sends it stall reports and pauses it last (`prio.lead=critical`).

A brief says what to do, where, what "done" means, and who to report to. See
[templates/brief.md](templates/brief.md).

**3. Let the lead start helpers,** or start them yourself:

```bash
ccs new api1 "Api One" ~/myapp --model sonnet --effort medium --brief "..."
```

Pick the smallest model that does the job: helpers on haiku or sonnet for routine work cost much less of your usage
than everything on opus.

**4. Day to day.**

| | |
|---|---|
| `ccs ls` | every agent: running state, checkpoint state, context size, model |
| `ccs log <key>` | its last replies, read from the transcript |
| `ccs peek <key>` | its terminal right now |
| `ccs send <key> "..."` | type a message into it, once its prompt is free |
| `ccs attach <key>` | open its live terminal (`Ctrl-b d` to leave it running) |
| `ccs asks` | every `needs-human:` line: what the agents are waiting on you for |
| `ccs stop <key>` / `ccs reopen <key>` | close it (no restart at boot) / bring it back with its conversation |
| `ccs model <key> haiku` then `ccs restart <key>` | change its model |

Each agent keeps a **checkpoint** (`teams/<Team>/checkpoints/<key>.md`). Line 2 is `state: working`, `paused`,
`waiting` or `done`, and the keeper acts on it: only `working` agents get nudges and stall checks, only `paused` ones
are woken after the usage reset, `done` ones are not restarted after a reboot, and idle `waiting` agents with a large
context get `/compact`ed. `ccs lint` checks every checkpoint has a valid state line.

Messages sent with `ccs send` are also appended to the agent's **inbox** (`teams/<Team>/inbox/<key>.md`), so nothing
is lost when an agent is stopped, busy or compacted. Long messages (over 400 characters) are only stored there; the
agent gets a one-line pointer.

## Control it from your phone

Three ways, from least to most setup. Details: [docs/phone-control.md](docs/phone-control.md).

**Claude app (Remote Control).** Every agent starts with `--remote-control <Name>`, so it appears in the Claude app
on your phone and on claude.ai under its name. Open one to read along or type into it. Usually you only talk to the
lead and let it pass work on.

**Push notifications (ntfy).** Set `ntfy_topic` in `~/agent-teams/ccs.conf` to a long random string and subscribe
to that topic in the [ntfy app](https://ntfy.sh). Agents (and the keeper) push with
`ccs notify done|update|question|urgent "title" "body"`. Non-urgent pushes wait until `quiet_hours` end; text that
looks like a secret or an email address is refused.

**SSH.** Any SSH app (Termius, Blink, JuiceSSH) plus `ccs attach lead`. Behind NAT, use Tailscale or another VPN
rather than opening port 22 to the internet.

## Let another Claude steer the team

You don't have to be the one checking in. A Claude session elsewhere (Claude Duet, a Claude Code session on your
laptop, or a scheduled cloud session) can run the team proactively, as long as it can reach the server:

- **Through the lead.** It messages the lead over Remote Control like you would; the lead uses `ccs` for everything
  else. This needs no shell access to the server.
- **Through `ccs` over SSH.** A remote session with SSH access runs `ssh server ccs ls --json`, `ccs asks`,
  `ccs log <key>` and `ccs send <key> "..." --from duet`. `--json` output is meant for exactly this.
- **Session to session.** Claude clients that can message other sessions on your account see each agent under its
  `--name`.

Give that session a standing order, for example: *"Every hour: run `ccs ls --json` and `ccs asks`. Unblock what you
can by messaging the agent; send me one push for what only I can decide."*

Two files let any session see what the humans decided:

- **`orders.log`.** `ccs order "Ship the beta on Friday" --by me` records an order with an id like `1211-3`. Agents
  check an id exists before acting on an order that overrides their brief (see RULES.md, section 1), so a message
  can't invent authority it doesn't have.
- **Checkpoints and `needs-human:` lines** say what each agent is doing and what it is waiting on.

## Usage limits: pause and resume

Every 2 minutes `ccs-usage.timer` reads your plan's 5-hour and weekly utilization with Claude Code's own login
(`~/.claude/.credentials.json`; the token goes to `api.anthropic.com` only, through curl's stdin, never on a command
line). At `pause_pct` (90% by default) it writes `state/PAUSE` and types a PAUSE message into every working agent:
commit, push, set `state: paused`, stop. After the window resets (plus `resume_grace_s`) it removes PAUSE and tells
the paused agents to continue. A push goes to your phone both times.

Agents pause in tiers: `prio.<key>=bg` at 85%, `normal` at 90%, `critical` (the lead) at 97%, so the lead can still
wrap up after its helpers have stopped. `ccs resume --all` wakes every paused agent early; `ccs status` still shows PAUSE until the window resets.

The usage endpoint is the one Claude Code's `/usage` screen uses. It is not a documented public API and may change;
if it stops working, `ccs status` says so and you can set `usage_check=off` (no automatic pauses, everything else
keeps working). API-key users have no 5-hour window: set `usage_check=off`.

## Reboots

`ccs-boot.service` runs at boot (with linger on, before anyone logs in). It waits for the network, then resumes every
agent in the sessions list that is open and not `done`, one at a time as memory and load allow, each with
`--resume <its session id>`, and types a message telling it the server restarted. `ccs stop` marks an agent closed
so it stays down.

`ccs verify` checks all of this for each agent: keeper armed, timers active, boot unit enabled, linger on, process up
under the right name and session id, transcript saved (needed to resume), checkpoint valid.

## Security

Read [docs/security.md](docs/security.md) before you start. The short version:

- **Agents run with `--dangerously-skip-permissions`.** That is what lets them work unattended, and it means each
  agent can run any command your user can. Treat every agent as having your user's full access.
- **Use a dedicated, unprivileged user.** No sudo, no docker group (docker group = root), no SSH keys or cloud
  credentials it doesn't need. Better still, a VM or a separate machine.
- **Prompt injection is real.** An agent that reads web pages, issues or emails can be talked into running commands.
  Keep secrets out of reach and don't give agents tokens with more scope than the task needs.
- **Don't expose anything.** `ccs` opens no ports. Reach the server over SSH, a VPN, or Remote Control.
- **ntfy topics are public by name.** Use a long random topic, or your own ntfy server with a token.

## Uninstall

```bash
ccs ls                                    # stop what you want stopped: ccs stop <key>
~/claude-code-server/install.sh --uninstall
rm -rf ~/agent-teams                      # only if you also want the agents' briefs, checkpoints and inboxes gone
```

`--uninstall` removes the commands, the systemd units and the skill link. Your Claude Code login and conversation
transcripts (`~/.claude`) are left alone.

## FAQ

**Is this an official Anthropic product?** No. See the note at the top.

**Does it work with an API key instead of a subscription?** Yes; set `usage_check=off`, because the pause logic reads
subscription windows. Keep an eye on spend: a team of agents can use a lot of tokens.

**tmux or screen?** tmux if installed, else screen; force one with `multiplexer=`. Both are tested.

**macOS / WSL / containers?** The commands work anywhere with Python and tmux. The keeper needs a scheduler: on
systemd it is installed for you; elsewhere run `ccs tick usage` every 2 minutes, `ccs tick watchdog` every 3 minutes
and `ccs boot` at startup (cron, launchd). `install.sh --no-systemd` skips the units.

**How many agents can I run?** Memory is the limit (about 300-500 MB each) and so is your usage: every agent spends
from the same plan. `ccs new` won't start one while free memory is under `start_min_mem_mb` or load is high.

**Why does `ccs send` refuse sometimes?** A person has half-typed text in that agent's input box (on the server or in
the app). `ccs` never types over it; it waits up to `--wait` seconds, then gives up and leaves the message in the
inbox.

**What is `heavy-run`?** A lock so agents take turns with builds and other heavy commands:
`heavy-run --prio low -- make test`. Optional, but it stops four agents compiling at once on a small machine.

**Can agents talk to each other?** Yes, `ccs send <key> "..." --from <me>`. The rules ask them to send one message per
finished step and no acknowledgements, because each message costs the receiver a full turn.

**Where is the state?** All in `~/agent-teams` (text files you can read and edit) and Claude Code's own `~/.claude`.
No database, no daemon.

## Troubleshooting

`ccs verify` first: it names the failing piece. Then [docs/troubleshooting.md](docs/troubleshooting.md). The keeper
logs to `~/agent-teams/state/log/ccs.log` and `journalctl --user -u ccs-watchdog -u ccs-usage -u ccs-boot`.

| Symptom | Likely cause |
|---|---|
| Timers stop when you log out, nothing after a reboot | linger off: `sudo loginctl enable-linger $USER` |
| An agent is not resumed after a reboot | no transcript (see troubleshooting), or its line is closed (`#`) or its checkpoint says `done` |
| `ccs send` times out | the agent is busy, or someone has text in its input box; the message is in its inbox |
| `ccs ls` shows `term-only` | the terminal is up but Claude Code isn't at its prompt (trust or login prompt, crash): `ccs peek <key>` |
| `ccs ls` shows `DOWN` | open in the list but not running; the watchdog doesn't restart it, `ccs start <key>` does |
| `usage: unavailable` in `ccs status` | not logged in as this user, or the endpoint changed; `usage_check=off` |

## Contributing

Issues and pull requests are welcome. Run `python3 -m unittest discover -s tests` and `tests/e2e.sh tmux` (no
login needed: it uses a fake `claude`) before opening a PR; CI runs both plus shellcheck and ruff.

## License

[MIT](LICENSE).
