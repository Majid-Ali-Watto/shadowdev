# Safety model

[README](../README.md) · [Features](../FEATURES.md) · [Install](../INSTALL.md) · [User guide](USER-GUIDE.md) · [Admin](ADMIN.md) · [Safety](SAFETY.md) · [Architecture](ARCHITECTURE.md)

What ShadowDev guards, what it treats as hostile, and how.

What ShadowDev guards: every developer's code host, Jira, AI and chat tokens, the company's code, and
the server itself. What it treats as hostile: the text of every Jira issue (anyone who can write
or assign one), the code Claude writes from it, the dependencies `npm ci`/`uv` install, and the
internet in front of the web page and webhook.

**Claude** runs headless with `--restricted --strict-mcp-config` and only the
Read/Glob/Grep/Edit/Write tools, which confines it to its workspace (verified: it refuses paths
outside, also through symlinks) and stops it writing `.git` or settings. It cannot run commands.
On top of that it runs **inside the sandbox** below, with only its workspace and its own config
dir writable, and an environment holding only the developer's Claude token. Its working directory
is the workspace that holds the clones, not a repo, so no repo's Claude settings or hooks load;
the repos' instruction files are pointed out to it as text to read.

**Another AI** (`automation/api_agent.py`) gets the same five tools and nothing else. They are ShadowDev's own
(`automation/toolbox.py`), run in the sandbox by a process that has no secret: it writes only in the workspace, not at all
when the request is only to read, refuses `.git` and every path or link that leads out, and is stopped after a minute per
call. The API key stays in the server's process and goes only to the provider's address (built in, or listed by the admin
in `AI_ENDPOINTS`), without following redirects. The conversation, which holds code, is kept in memory only. The provider sees the
tickets and the code its model reads, as Anthropic does with Claude.

**The sandbox** ([bubblewrap](https://github.com/containers/bubblewrap)) runs the repos' setup and
test commands (code Claude wrote) and Claude. It is an allowlist:
- the system is read-only; `/tmp`, `/dev`, `/proc` are private; `/run` is empty, which hides the
  D-Bus and systemd user sockets (no `systemd-run` escape), the docker socket and SSH agents
- the home directory is empty, except the toolchains (read-only) listed in `SANDBOX_HOME_TOOLS` and
  the package caches (writable) listed in `SANDBOX_HOME_CACHES`: no keys, browser profiles or other
  repos. The caches are **per project** (see Caches below)
- of ShadowDev, only the run's own folders are visible: not `.env`, not the token database, not
  other runs' code. A setup or test command can write only the folder it runs in (its clone, or a
  baseline or regression worktree) and its test report folder, each a mount it can't swap for a
  link; the run's other clones and its scratch folder, where ShadowDev writes its own files, are
  read-only to it. So one repo's commands can't plant a change in another repo of the run, nor a
  link where ShadowDev writes. A clone's git dir is read-only, at its own path and at the clone's `.git` (for
  tools that use git). ShadowDev never reads a `.git` inside a work tree, so one planted there
  counts for nothing (see Git below)
- the environment is an allowlist (`PATH`, `LANG`, `NVM_*`, …): no secrets
- each file written is capped at 2 GB, output kept in memory is capped, commands time out. The
  sandbox's `/tmp` and home are capped at 1 GB (`SANDBOX_TMP_MB`), where bwrap can size a tmpfs
- each command and Claude is capped at 4 GB of memory and 2048 processes (`SANDBOX_MEMORY_MB`,
  `SANDBOX_TASKS_MAX`), each in a systemd user scope of its own, so the caps count its processes and
  not the server's. Where systemd can't give a scope (Docker, a server without a user manager) the
  server says so once at startup and commands run without those caps; `prlimit --nproc` is not used,
  since it counts per user and would count the server's own threads
- the machine's logs, mail, backups, crash dumps, other drives and other users' homes are empty
  (`sandbox.HIDDEN`): an administrator's account can read them, and a command could send them out
- the internet stays open (npm, uv), and so does your local network. With nothing else visible, a run can
  only send out the code of repos its developer can read anyway
- with `pasta` installed (the `passt` package), a command has a network of its own: this machine's
  `localhost` services, ShadowDev among them, and the desktop session's abstract sockets (the X server,
  D-Bus) are out of reach, except the ports in `SANDBOX_HOST_PORTS` (e.g. `5432,6379` for tests that use a
  database here; `all` turns this off). Without it the server warns at startup, and commands can reach
  them: install it, or run ShadowDev in Docker (INSTALL.md, step 1), where they have the container's network

**What is pushed** passes one more check, in every flow that pushes (a run, review fixes, CI
fixes, merges), whatever the tests say: a change that edits CI configuration (GitHub workflows and
actions, Dependabot, GitLab CI, Jenkins, CircleCI, Azure, Bitbucket, …), `CODEOWNERS`, or files a tool runs
by itself on the machine of whoever checks it out (`.husky/`, pre-commit and lefthook hooks, `.claude/`
settings and hooks, `.mcp.json`, `.vscode/tasks.json`), or adds what looks like a credential (a GitHub, GitLab, Slack, Atlassian, AWS, Google,
Stripe, Claude, OpenAI, xAI or Groq token, a chat webhook, a private key) is sent back to Claude to undo, and never pushed if it stays.
CI runs its configuration with the repository's secrets, so a workflow written from an issue, a
review comment or CI output could hand them to whoever wrote that; changing any of these is left to
the developer. Only what the run changed counts, not what a merge brings in from the base.

**A run's own review** (*Review my change first*, *Match changes across repos*) is read-only: a
session of its own with the read tools only, given the change's diff as hostile text like the
issue. Its fixes are made by the session that wrote the change and go through the same tests and
the check above; fixes that don't pass are undone in the run's own clones, so nothing untested is pushed.

**Caches** are shared by a project's runs, never between projects: a command of one project's run
can't write a package cache that another project's commands then execute. They live on the server
in `~/.cache/shadowdev-sandbox/<project id>/` (one folder per cache, such as `.npm`), so the
Docker image keeps them in its `.cache` volume. Members of one project still share its caches, as
they share its repos; a developer who can change the code can already change what runs.

**Git** runs outside the sandbox, so every git command ignores hooks, `core.fsmonitor` and any
global or system git config, and gets an environment without secrets. Each clone's git dir lives
in its run's own `<workspace>.git` folder, beside the workspace (`worktrees/<run>.git/<repo>`), so
no sandboxed command can write it. Every git command names its git dir and work tree explicitly,
so a `.git` planted in a work tree, a folder or a file, is never read. Before each git command the
work tree must still be the folder that was cloned (same device and inode): a sandboxed command that
moves a clone aside and plants a repository in its place stops the run, and nothing is committed
from it. The code host's token reaches git through a credential helper that reads it from that command's
environment and answers only for https and the repo's own host: it never appears in a URL, argv or git
config, and a rewritten URL cannot send it elsewhere. Accounts and repos are only on hosts the server knows (github.com,
gitlab.com, bitbucket.org, dev.azure.com, codeberg.org, gitea.com and `GIT_HOSTS`), and an account is only used for repos on its own host.

**Secrets** from `.env` are read into ShadowDev's config, never into its process environment, so
nothing it starts inherits them. Developers' tokens are encrypted in the database with
`SHADOWDEV_SECRET_KEY`, which protects copies of the database (backups); on the server itself the
key sits next to it, so protecting the server account is what protects the tokens (see the
[deployment checklist](ADMIN.md#deployment-checklist)). Each run uses only its assignee's tokens.
What Claude writes for people is checked before it is posted: an answer that holds a token-shaped
string (`sk-ant-`, GitHub's `gh[pousr]_` and `github_pat_`, Slack's `xox[abpr]-`) or the developer's
own AI token is unusable, and the AI is asked again without it. A chat webhook's address is stored, and guarded, like a token: only
Teams', Discord's and Google Chat's own hosts are accepted, it is never shown again or logged, and messages sent there can't
mention or link anyone through what a ticket says.
**Other issue trackers and chats.** A tracker beside Jira is one the admin listed (`TRACKERS`), and signing in with it is its OAuth
flow with a one-time state, never a pasted token; only members of the listed organization get in, checked each time they sign in,
and for Microsoft only the people of the admin's own tenant. An account's email makes someone an admin only where the
host is known to verify it (Atlassian, github.com, gitlab.com, linear.app, dev.azure.com). Issue text from them is as hostile
as Jira's. A file of an issue is fetched only from the tracker's own hosts, without following redirects. Mattermost tokens go only
to `CHAT_HOSTS`; for Teams the grant's refresh token is stored encrypted, and its access tokens are kept in memory. In both,
what a ticket says can't mention anyone.

A token a platform keeps refusing (by default 3 times in a row, or for an hour) is never sent again
until its developer saves it again (`clients/refusals.py`): an expired or revoked token isn't
replayed against Jira, GitHub, Slack or Claude every minute, and what needs it waits. Refusals are
tracked by a hash of the token, never the token itself.

**No code is kept on the server.** It holds no clones. Each run clones only the base branch it
needs (shallow), with the developer's own token, so a developer can only work on repos they can
read. When the run ends (PR opened, tests failing, or a crash) its clones, their git dirs, baseline
copies, test reports and Claude's transcript (which holds the code Claude read) are deleted. Only
results remain: Jira comments, PRs, the run list. What a power loss or a killed server left is deleted when
the server starts again, and a command it left running ends at its time limit. A dry run keeps its change for inspection until the
next one.

**The web page** uses Jira sign-in (OAuth with a one-time `state`), HttpOnly SameSite=Lax session
cookies (a session lasts 7 days from when it was last used; the page refreshing its run list does
not count as use), Secure (and HSTS) because `PUBLIC_URL` must be https (plain http only for localhost), CSRF
tokens, an Origin check, a strict Content-Security-Policy, a 20 s request timeout, and at most 64
connections handled at once (the live updates of Recent runs hold one each: at most 16, 3 per developer;
a page refused one asks every few seconds instead). Connecting another Jira account is a CSRF-checked POST, and the OAuth
state says what it is for, so another site can't attach an account to yours; an Atlassian account
belongs to one ShadowDev account. Only sites in `JIRA_SITES` can sign in. Tokens are never shown
back. A developer can queue only issues assigned to them (to the Jira account they joined that
project with), and at most 10 runs of one project queued or running at a time
(assignments that start by themselves don't count: they wait in the queue, however many).

**Projects** are visible only to developers who can reach their Jira site, and editable only by
their owner, whose GitHub account must be able to push to every repo: the setup/test commands run
on every member's runs, so changing them needs the access that changing the repos' code needs.
Those commands also can't change what is committed (see [Test gate](ADMIN.md#test-gate-no-new-failures)).
A test command that exits 0 but writes none of the JUnit reports the base branch's tests write fails
the change too: a suite that was skipped does not pass.

**Reviews** are pinned to what was read. An approval, or a review with comments, names the head
commit it was made on, so a push after it is not approved with it; and a PR whose branch moved
between reading its diff and cloning it is not reviewed at all: nothing is approved or commented on.

**Webhooks** must carry a valid `X-Hub-Signature` HMAC with the project's own secret (or the shared
one; 401 otherwise), and a timestamp less than an hour old; each event is accepted once, also
across restarts (it is recorded in the database), so a captured one cannot be replayed. The issue is then
fetched again from Jira, as the assignee, before anything runs. A branch for the issue on GitHub
means it was handled, so repeat events do nothing. To run an issue again, close its PR and
delete its branch. An issue whose last run **failed or was stopped** is not started again by a
webhook or by polling (ShadowDev's own comment about the failure updates the issue, which would
otherwise start it again each time): start it again with **Run issues now**.

**Who can see what.** A developer sees only their own runs, logs, activity and Slack commands. The server's admin, who holds the
database and its key, can read all of it already; three things make that easier to watch without widening it: `/metrics`
(only with `METRICS_TOKEN`, counts only), the Metrics tab (only for the admins in `ADMIN_EMAILS`, the same counts)
and the `audit` command (a command on the server, never a page; no run log or note). All are in ADMIN.md.

**The MCP server** (`POST /mcp`, for an AI client a developer adds with their own token) is read only. Each developer has
one token, made on the Accounts tab: it is shown once, stored only as a SHA-256 hash, and replaced or revoked there. It
expires after 30, 90 or 365 days (the developer's choice). Every request needs it, and a wrong, revoked, replaced or expired
token gets 401. Its two tools list the developer's own runs and give one
run's status, stage, PR links and last message, with anything that looks like a secret hidden. The run log is never
returned: it carries the most text from Jira and the repos, so it stays in the web page. They never start, change or stop a run, and never return tokens, settings, run notes, plans, accounts or Jira data.
Their text comes from Jira, the repos and Claude, so an AI client must treat it as data, not as instructions. The endpoint
has the server's Origin check and a rate limit (ADMIN.md, *The MCP server*).

**Commands in Slack.** Only with the developer's switch on (*Take commands from my chat messages to myself*). A
message counts only when the developer wrote it themselves in their own conversation with themselves (where nobody
else can write) and it starts with the trigger word. It is checked like the same thing started on the page: the issue
must be assigned to them in Jira, a PR must be in a repo of a project they joined, and a review follows every rule of
reviews (never their own PR, reviews switched on for the repo). Messages in words that are not an exact command are
understood by Claude in two separate calls, both text only (no tools, no checkout, an empty folder, no network of its own):
the first sees only the developer's own message and says whether it asks for work, a review, a move to another
status or an answer (and, for those, the status they name, or what to search for); the issue keys
and PR links acted on are read from the message itself, never from Claude's output, so nothing a ticket or a PR says can
choose what is started. The second makes the answer from facts about the issues and PRs the message names (other
people's words, so marked as data it never follows) and the developer's own runs and PRs, and can only write text to the
developer's own conversation, with Slack's markup escaped so it can't mention or link anyone. Claude never acts: what is
done is done by ShadowDev, from what it validates. A move changes only an issue in a project the developer joined
that is assigned to them (checked in Jira), and only by a transition Jira lists for that issue, found by comparing the
status the developer named with what Jira offers; a search reads only the developer's own projects and repos, with the
search words reduced to letters, digits, dots and hyphens so they cannot change the query. A question about what a
repo's files say looks through up to 24 files (100 KB each) at a branch, tag or commit of one of the developer's projects' repos,
through GitHub with the developer's token (`services/code_facts.py`): the branch and file names are cut to letters,
digits and `. _ - /`, files that hold secrets (`.env`, keys, certificates, credentials, state files) are never read, and
a value after a name like password, secret or token, and any line with a known kind of token or private key, is hidden
before the text goes to Claude (the repo's text is hostile like a ticket's, given as data). A reply is escaped before anything is added to it (`services/slack_text.py`), so
Claude's text cannot mention or link anyone; the only links made are to the developer's own projects' issues and repos' PRs. A reply in a thread ShadowDev answered needs no trigger word, only the developer's own
replies count (not what ShadowDev said there, which it posts as the developer: told apart by its acknowledgement line, its
recorded answers and the review lines), and an issue or PR named earlier in the thread is read for an answer only,
never acted on. Each message is recorded
(clipped: what was written after the trigger and the answer, the latest 100 per developer, in `slack_commands`) and
shown only to its own developer, on the Slack commands tab, as escaped text; the metrics hold only counts of them by
kind and status. They are deleted with the developer.

**What stays the reviewers' job.** Anyone who can write a ticket can steer what Claude writes, and
the PR is opened under the developer's name. The tests ran the change's own code, so their result
is a check, not proof. Protect `release/*` on GitHub so every PR needs an approving review, and
let CI, not ShadowDev, be the authority on tests. Prefer fine-grained GitHub tokens (only the
project repos) over classic `repo` tokens (every repo the developer can reach).
