# Admin guide

[README](../README.md) · [Features](../FEATURES.md) · [Install](../INSTALL.md) · [User guide](USER-GUIDE.md) · [Admin](ADMIN.md) · [Safety](SAFETY.md) · [Architecture](ARCHITECTURE.md)

Looking after ShadowDev on your computer. The first run, step by step, is [INSTALL.md](../INSTALL.md).

## Requirements

- **Linux** directly: Python 3.11+, git, [bubblewrap](https://github.com/containers/bubblewrap)
  (`bwrap`), `pasta` (passt; optional: keeps runs off this machine's `localhost`), `prlimit` (util-linux), the [Claude Code](https://claude.com/claude-code) CLI (only accounts of another AI work without it), and
  [uv](https://docs.astral.sh/uv/) to install ShadowDev's one dependency, `cryptography`
- **macOS, Windows, or Linux** in Docker: Docker Desktop (on Windows with WSL2), or Docker Engine
  with its compose plugin. The image brings all of the above, with node, npm and uv for the
  projects' commands ([Dockerfile](../Dockerfile), [deploy/README.md](../deploy/README.md), *Docker*)
- No clones and no GitHub access of its own: every clone, push and PR uses your token
- What the repos' setup and test commands need, e.g. Node with npm, or `uv`

## Setup

[INSTALL.md](../INSTALL.md) is the first-run guide, for each system. `make` lists every command; each is a short name
for the command shown.

**Opening the page.** It has no password. `make open` (the desktop icon, or `make docker-open`) makes a link that works once,
for a few minutes, and signs the browser in; only someone who can run commands as you can make one. The page answers only on
`localhost`, never on the public address below.

### Jira webhooks

ShadowDev asks Jira for new assignments every 15 minutes (*Poll Jira* in Settings). A webhook starts runs the moment an issue is
assigned, but Jira must reach your computer: put a tunnel with https in front (e.g. a named Cloudflare tunnel to
`http://127.0.0.1:8080`) and save its address as **Public address** on the Server tab. Then, per project, in its Jira site:
**Settings → System → WebHooks → Create a WebHook**, with the values on the project's card:

- URL: `https://<your-address>/webhook?project=<id>`
- Secret: the project's webhook secret
- Events: Issue **created** and Issue **updated**. Updated covers an issue that gets assigned later.
- JQL (optional, reduces noise): `project in (MAR) AND issuetype in (Bug, Task, Story, Sub-task)`, with
  the project's own issue types

A per-project secret means a site's admin can only send events for that site's projects. The
shared `https://<your-address>/webhook`, signed with the Server tab's *Secret of the shared webhook*, also works (one webhook
per site for all its projects; the site is read from the event).

## Try it without Jira: dry run

Runs the real pipeline on the real repos for a made-up issue: clones of your base branches,
Claude with your token, the sandboxed setup and tests, and the self-heal loop. Jira writes are
printed instead of made, and nothing is committed, pushed or opened. You need a project and
your GitHub and Claude accounts on the web page. It runs with the project's accounts.

```bash
python3 -m shadowdev dry-run --summary "Invoice total ignores the discount" \
    --description "Steps: add a 10% discount... Expected: ... Actual: ..."
```

- `--note "Only the API"` adds a developer's note for Claude, as on the page
- `--type Task` (or `Story`) tries the task flow; the default is `Bug`
- `--description-file bug.txt` reads a longer description from a file
- `--project` chooses the project (by name) when there are several

In Docker, run it in the container: `docker compose exec shadowdev python -m shadowdev dry-run --summary "..."`.

The change stays in `worktrees/<project id>-<KEY>-0/<repo>` (e.g. `worktrees/1-MAR-0/fe`) for you to inspect;
the command lists the changed files. The next dry run replaces it.

## Projects

You add and edit projects on the web page (see the [User guide](USER-GUIDE.md)); nothing to restart. A
Jira project key belongs to one project per Jira site.

## The Server tab

Everything the server itself needs, each field optional. It is saved in the database, encrypted, and used from the next run or
request; the port and the address it listens on, from the next start. A saved secret is never shown again.

| Setting | For |
|---|---|
| Code hosts | your own GitLab, Gitea or Forgejo, Bitbucket Data Center or GitHub Enterprise Server: `gitlab.acme.com=gitlab,git.acme.com=gitea,bb.acme.com=bitbucket-dc,github.acme.com=github`, over https with a certificate this computer trusts |
| Mattermost servers | `chat.acme.com` |
| AI models of your own | OpenAI-compatible APIs, `ollama=http://localhost:11434/v1`. Only these addresses and the built-in providers are ever sent a key or code |
| Email | the SMTP account emails to you are sent from: port 587 with STARTTLS, 465 with TLS from the start; a relay on `localhost` may be unencrypted |
| Sandbox | the memory, processes and `/tmp` of each command, the ports of this computer it may reach, the toolchains and caches it has |
| Public address, secret of the shared webhook | *Jira webhooks*, above |
| Metrics token | turns on `/metrics` for monitoring, at least 32 characters |
| Port, Listens on | 8080 and `127.0.0.1` |
| App for Microsoft Teams | below |

`HOST` and `PORT` in the environment win over the saved ones: Docker's image sets `HOST`, and a port that is taken can be
changed once with `PORT=8081 make up`.

### An app for Teams

Teams takes no personal token, so it needs an app registration of your own in Microsoft Entra, with Graph's delegated `User.Read`,
`User.ReadBasic.All`, `ChannelMessage.Send`, `ChannelMessage.Read.All`, `Chat.ReadWrite` and `offline_access`
(`ChannelMessage.Read.All` needs an admin's consent) and the redirect address `http://localhost:8080/oauth/callback`. Save it as
`client ID:secret:tenant`; the tenant is your organization's own ID or domain, never Microsoft's shared ones (`common`).

Timing and limits are on the **Settings** tab. Times are in minutes, with
decimals for less (0.5 is 30 seconds): Poll Jira and its interval (on, 15), how often GitHub
(its PRs) and Slack (review requests) are each read (1 each, at least 0.25), how long review comments
wait for more (2), and the Claude and setup/test command timeouts (30 each). Counts: runs at the same
time (5; mind the machine: parallel runs mean parallel `npm ci` and test suites) and fix attempts (3).

## Starting and stopping

`make up` runs the server in the terminal, `make upd` in the background (`make logs` follows it);
in Docker, `make docker-up` and `make docker-down` (INSTALL.md, *Everyday commands*).
Stopping it (Ctrl+C, `make down`, `make docker-down`, or `systemctl stop` with the unit below) is graceful: it takes no
new requests or runs, the runs in progress get up to 15 minutes to finish, and runs still queued
start again with the server. Stopping it a second time (Ctrl+C again, `make down` again) stops the
runs in progress at once, as their Stop button does. A Jira webhook sent while the server is down
is delivered again by Jira.

`GET /health` answers `{"status": "ok"}` while the server runs and can read its database, for a
reverse proxy or a monitor. The routes anyone can call without signing in are limited per client
address and minute: `/` 120, `/health` 60, the link that opens the page and Teams' answer
30 each, and `/webhook` 600; more are answered `429` with `Retry-After`. The test messages of a
project are limited to 6 a minute. Behind a reverse proxy or tunnel on the same machine, the client
is the address the proxy puts last in `X-Forwarded-For`.

`GET /metrics` exists only with a metrics token saved on the Server tab (without it the page is not found), and answers
Prometheus's text format to `Authorization: Bearer <the token>`, at most 30 times a minute per client address:
`shadowdev_runs`, `_runs_cost_dollars` and `_runs_seconds` by status (the runs still kept: the latest
200 finished ones and all active ones, so they are gauges), `shadowdev_runs_working` (a worker is on them) and
`_runs_waiting` (queued, waiting for their turn or a Claude usage limit), `shadowdev_slack_commands` (the kept
Slack commands by kind and status) and when a run last changed. Counts
only: no person, project, issue or message. A stalled queue shows as `shadowdev_runs_waiting > 0` with
`shadowdev_runs_working == 0` for longer than a Claude limit's wait.

The same numbers are on the **Metrics** tab of the page. It reads them when the page loads; *Refresh* reads them again.

`python -m shadowdev audit [--since YYYY-MM-DD] [--format csv|json]` (also while
the server runs; in Docker, inside the container) writes the kept runs, oldest first, to standard output: run,
when it last changed, whose it is, project, issues, status, message, model, the GitHub and Claude accounts it worked
with, seconds, cost and Claude turns. A run's log and note are not in it, and CSV cells that a spreadsheet would
read as a formula start with `'`. Only the runs still kept (the latest 200 finished ones) are in it, so write it to a file on a schedule (`umask 077; python -m shadowdev audit --since
2026-01-01 > audit.csv`) if you need the history. It holds personal data (names, accounts): keep it as private as
a backup.

The server holds at most 64 connections at once. It gives a request 30 seconds to arrive in full
(its request line, headers and body) and waits at most 20 seconds between two sends from a client,
so a client that trickles its request in is cut off. It does not limit the size of what a client
sends beyond the routes' own limits (1 MB for a webhook, 64 KB for a form), and it cannot limit how
many connections one address opens. **The reverse proxy in front must do that**: a limit on request
size and on the time a client may take to send its headers and body, and a limit on connections per
address. With nginx, `client_max_body_size`, `client_header_timeout` and `client_body_timeout` (and
`limit_conn` for connections per address). Recent runs' live updates are a stream that lasts up to
5 minutes, so the proxy's read timeout must be longer than that, and buffering must stay off for it
(ShadowDev sends `X-Accel-Buffering: no`, which nginx obeys).

## The MCP server (read only)

`POST /mcp` (`http://localhost:8080/mcp`) answers your AI clients (USER-GUIDE, *Your AI client*). Your token is kept only as a SHA-256 hash in the `mcp_tokens` table: a backup holds
the hash. Every request needs the token (`Authorization: Bearer`); a wrong, revoked, replaced or
expired one gets 401. A new token lasts 30, 90 (default) or 365 days (`mcp_tokens.expires`); tokens made before that
column (schema 28) have no expiry and keep working until replaced or revoked. The endpoint is JSON-RPC 2.0 over plain HTTP answers (no event stream, `GET /mcp` is 405), refuses
a body over 64 KB, checks Origin as the web page does, and answers at most 300 requests a minute per client address
(`routes/mcp.py`).

## Backups and the key

Each schema change upgrades the database in place on the first start of the new version, and an
upgrade can't be undone: a copy is made in `data/backups/` first, by itself.

`make backup` copies the database to `data/backups/`, safe while the server runs. A backup is
readable only by you, its tokens stay encrypted, and
ShadowDev deletes it after 7 days, and at once when an account is removed, so nothing removed lives
on in a copy. To keep backups longer, copy them elsewhere, and the key apart from them.

**The key** is `data/secret.key` (the .deb's: `~/.local/share/shadowdev/data/secret.key`), made by the first start and readable
only by you. Without it the stored tokens can't be read, so keep a copy in your password manager. It protects copies of the
database, not the computer: whoever can read your files can read both.

To change the key (say, it leaked), without connecting your accounts again: stop the server, and `make rotate`. Everything stored
is encrypted again with a new key, and the backups (encrypted with the old one) are deleted.

## Test gate: no new failures

A repo's `test` command must write JUnit XML into `$SHADOWDEV_REPORT_DIR` (pytest
`--junitxml`, vitest `--reporter=junit`). Before the first check, ShadowDev runs the same command
on the untouched base branch, in a separate worktree. A change passes when:

- the command exits 0, or
- every report from the baseline is present again, and no test fails that passed on the base branch.

The setup and test commands must leave the code as they found it: if they change a file a commit
would take (a `--fix`, a snapshot update, or a hostile dependency), the run stops and nothing is
pushed, because the PR is opened in the developer's name.

Tests that already fail on the base branch are therefore not held against the change, but they
don't verify it either. A suite that writes no report on the base branch is not checked at
all. For example, on this machine the documents and notifications services can't load without
the system `unixodbc` package. If the base branch fails without writing any report, the run
stops with an error asking you to fix the test command.

## Keeping it safe

ShadowDev holds the tokens of your accounts, so the account and computer it runs on are part of its security:

- [ ] Run it as your normal user, never root; `data/` and `worktrees/` are created `700`
- [ ] Install `passt`, or run it in Docker, so tests can't reach the services on your `localhost`
- [ ] Keep a copy of `data/secret.key` in your password manager, and `make backup` on a schedule, copied off the machine
- [ ] Leave **Listens on** at `127.0.0.1`; a tunnel for Jira's webhooks is the only way in it needs
- [ ] Disk encryption, a locked screen, and OS updates (bubblewrap, git, the kernel)
- [ ] On GitHub: branch protection on `release/*` requiring an approving review
- [ ] Use fine-grained GitHub tokens limited to the project repos, and Jira tokens with an expiry
