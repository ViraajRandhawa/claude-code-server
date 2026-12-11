# Security

Running agents unattended means running them without permission prompts. Plan for that before you start.

## What an agent can do

Every agent runs `claude --dangerously-skip-permissions`. It can read and write any file your user can, run any
command, and reach the network. A misunderstanding, a bad plan, or text it reads on a web page, in an issue or in a
dependency's README (prompt injection) can lead it to run something you didn't intend. Assume any agent can do
anything your user can.

## Contain it

1. **A dedicated user.** Create one for the agents (`sudo adduser agents`), and install and log in to Claude Code
   as that user. Don't add it to `sudo`, `docker` (docker group membership is root access), `adm`, or `disk`.
   `install.sh` refuses to run as root.
2. **Nothing it doesn't need.** No personal SSH keys, cloud credentials, password manager sessions or browser
   profiles in that user's home. Give each project the narrowest token that works (a fine-grained GitHub token for
   the one repo, not your account's classic token).
3. **A separate machine or VM** if you can: a small cloud VM, a spare mini PC, a Raspberry Pi. Then the worst case is
   reinstalling that machine.
4. **No open ports.** `ccs` listens on nothing. Reach the server through Remote Control, SSH over a VPN, or both.
5. **Backups and git.** Agents should push work to a remote branch often (RULES.md asks them to), so a bad command
   costs minutes, not days.

## Secrets

- `ccs` reads one secret: Claude Code's OAuth token in `~/.claude/.credentials.json`, to check usage. It is sent only
  to `api.anthropic.com`, through curl's standard input so it never appears in `ps` output, and it is never logged.
  `usage_check=off` disables this.
- `ntfy_token` in `ccs.conf` is the only secret you may add. `chmod 600 ~/agent-teams/ccs.conf`.
- `ccs notify` refuses text that looks like a token, a password assignment or an email address.
- Logs (`state/log/ccs.log`), inboxes and checkpoints are plain text in your home folder. Don't send secrets to
  agents in messages; put them in files with tight permissions and tell the agent the path.

## Phone and remote access

- Remote Control goes through your Claude account: anyone logged in to it can type into your agents. Protect the
  account (strong password, two-factor login).
- ntfy topics on the public server are readable by anyone who knows the name. Use a long random topic, keep the
  details out of the push text (the push should say *what* to look at, not contain the data), or run your own ntfy
  server with access control.
- A remote Claude with SSH access has the agents' user's full access. Use a separate SSH key for it, and remove the
  key when you stop using it.

## Usage endpoint

The usage check calls the endpoint Claude Code's `/usage` screen uses, with Claude Code's own token. It is not a
documented public API, and its behaviour may change. Nothing else in Claude Code is modified or bypassed.

## Reporting a problem

Open an issue without exploit details and ask for a private contact, or use GitHub's private vulnerability
reporting on the repository.
