# Architecture

[README](../README.md) · [Features](../FEATURES.md) · [Install](../INSTALL.md) · [User guide](USER-GUIDE.md) · [Admin](ADMIN.md) · [Safety](SAFETY.md) · [Architecture](ARCHITECTURE.md)

For contributors: where code lives and where a change goes. Rules for editing are in [CLAUDE.md](../CLAUDE.md).

## Layout

```
ShadowDev/
├── shadowdev/
│   ├── __main__.py        python -m shadowdev: the server (--reload: restarted on changes), open, dry-run, backup, rotate-key, import-env
│   ├── reload.py          --reload: the server in a child process, restarted when ShadowDev's files change
│   ├── startup.py         the first start: makes the key (data/secret.key), or imports an older version's .env once
│   ├── config.py          the server's settings as Config, checked (from the Server tab's stored values); where files are
│   ├── app.py             wires repositories and services together
│   ├── dryrun.py          python -m shadowdev dry-run: a made-up issue, no Jira or GitHub (picks the project itself)
│   ├── server.py          HTTP server: dispatches each request to its route; stops gracefully on SIGTERM
│   ├── logfiles.py        data/logs/: a private log file per day, kept 5 days
│   ├── models/            plain dataclasses: User and its accounts and Limits, Subscription and its Settings, Actor, Project/Repo, Issue, Tokens, status rules (release.py), run search (run.py), the Overview (overview.py), the Server tab's settings (server.py)
│   ├── repositories/      SQLite, one class per table group
│   │   ├── database.py    schema, connections, token encryption, key rotation, backups
│   │   ├── server_settings.py  the server's own settings, encrypted
│   │   ├── users.py       people (one is the owner), their Jira/GitHub/Claude/chat accounts (encrypted), activity
│   │   ├── subscriptions.py  how each project runs (users.subscriptions): its accounts and settings
│   │   ├── projects.py    projects: Jira site and keys, repos, workflow, webhook secret
│   │   ├── sessions.py    web sessions and the links that open one (hashed)
│   │   ├── runs.py        run history shown on the page (with each run's log and cost), accepted webhook events
│   │   ├── command_log.py  the Slack commands of each developer and how each ended (Slack commands tab, metrics)
│   │   ├── held.py        PRs, Slack replies and Jira/GitHub comments waiting for their developer's working hours
│   │   ├── reviews.py     PRs in review: the ones ShadowDev opened (and how they ended), and the ones asked for in Slack
│   │   ├── mcp_tokens.py  each developer's MCP token: a SHA-256 hash only, one per developer
│   │   └── baselines.py   baseline test results kept across restarts (automation/verify.Baselines)
│   ├── services/          business logic; raise UserError for problems shown to the developer
│   │   ├── accounts.py    connect/remove issue tracker, code host, AI and chat accounts, pause, delete
│   │   ├── server_settings.py  the Server tab: checks, saves and applies the server's settings while it runs
│   │   ├── people.py      whose ShadowDev this is, for a database that served a team
│   │   ├── account_checks.py  tokens that keep being refused (marked lost, told), GitHub expiry daily, refused runs
│   │   ├── projects.py    add/edit/delete projects, and the accounts each runs with
│   │   ├── runs.py        run issues by hand, stop a run
│   │   ├── run_queue.py   the pool of parallel runs: a Job per issue or group of issues, what ends each one
│   │   ├── fair_queue.py  the waiting line of the runs: developers taking turns, each project's lanes
│   │   ├── overview.py    what the Overview tab shows: runs needing the developer, numbers, PRs, Claude usage, held work
│   │   ├── webhook.py     Jira webhook: signature, replay protection, matching the developer
│   │   ├── poller.py      Poll Jira (Settings): ask Jira for new assignments, each developer at their interval
│   │   ├── releases.py    move complete tickets by the project's status rules, tell the developer in Slack what others miss
│   │   ├── outbox.py      once a developer's working hours begin: open the PRs, post the replies and comments that waited
│   │   ├── reviews.py     at each developer's interval: review comments and CI on its PRs (GitHub), review requests (Slack)
│   │   ├── review_requests.py  what a Slack message asks: who is asked to review which PRs (pure parsing, no I/O)
│   │   ├── code_facts.py  what a repo's files say at a branch, for a Slack answer (read only, secrets never read)
│   │   ├── slack_commands.py  what a developer writes to themselves in Slack: work, moves, reviews and questions, polled
│   │   ├── mcp.py         the MCP token (made, replaced, revoked) and the read-only tools: list_runs, get_run
│   │   ├── mcp_rpc.py     JSON-RPC 2.0 for MCP, by hand: initialize, ping, tools/list, tools/call; argument checks
│   │   └── slack_text.py  a reply as a Slack message: escaped, bullets, bold, issue and PR links (pure, no tokens spent)
│   ├── routes/            HTTP only: parse the request, call a service, respond
│   │   ├── request.py     Request helpers, security headers, the signed-in form guard
│   │   ├── ratelimit.py   requests per client and minute, on the routes open to anyone
│   │   ├── auth.py        /open (the link that signs a browser in), /people, connecting Teams
│   │   ├── settings.py    the developer's page and its account actions
│   │   ├── projects.py    the project editor and each project's settings
│   │   ├── mcp.py         POST /mcp: the read-only MCP server (Bearer token, JSON-RPC)
│   │   └── webhook.py     /webhook, /health
│   ├── views/             HTML: one module per page or tab
│   │   ├── components.py  esc(), page(), and the pieces every page shares
│   │   ├── layout.py      the frame of signed-in pages: the sidebar (sections, who is signed in), page titles
│   │   ├── home.py        the developer's page: its sections as tabs, status, NOTICES
│   │   ├── overview.py    Overview tab: the developer's dashboard (refreshed from GET /overview)
│   │   ├── logs.py        Live logs tab: a terminal of the developer's working runs (static/logs.js, GET /logs/live)
│   │   ├── runs.py        Run issues tab, and Recent runs tab (search, filters, pages)
│   │   ├── projects.py    Projects tab: each project's accounts and automation, webhook help
│   │   ├── server.py      Server tab: the server's own settings
│   │   ├── accounts.py    Accounts tab: Jira, code hosts, Claude, other AIs, Slack, other chats
│   │   ├── settings.py    Settings tab: timing and limits, pause, delete everything
│   │   ├── activity.py    Activity tab: sign-ins and changes to the account, search, filters and pages
│   │   ├── commands.py    Slack commands tab: the developer's messages to themselves and how each ended
│   │   ├── features.py    Features tab: what ShadowDev does (FEATURES.md, alike)
│   │   ├── project_editor.py  add or edit a project (part of Projects, in the same frame)
│   │   ├── auth.py        outside the app: open it from this computer, who are you, connecting Teams
│   │   ├── assets/        logo.jpg (inlined as a data: URI by components.LOGO)
│   │   └── static/        style.css and the scripts (inlined with the page's CSP nonce); app.js moves
│   │                      between the signed-in pages and sends their forms without reloading
│   ├── clients/           atlassian.py (a Jira site and its API token), jira.py, slack.py, rest.py,
│   │                      github.py, gitlab.py, bitbucket.py, bitbucket_dc.py, azure.py, gitea.py (code hosts,
│   │                      answering alike; forges.py picks one by host)
│   │                      oauth.py (Teams' app at Microsoft), repo_issues.py (GitHub, GitLab, Gitea),
│   │                      linear.py, azure_boards.py (issue trackers answering as jira.py; trackers.py picks one by site)
│   │                      mattermost.py, teams.py (chats answering as slack.py; messengers.py picks one)
│   │                      chat.py (Teams, Discord, Google Chat webhooks), ai.py (OpenAI-compatible APIs)
│   │                      refusals.py (tokens a platform keeps refusing are not sent again)
│   │                      desktop.py (notifications on this computer's desktop)
│   └── automation/        working on one issue
│       ├── pipeline.py    analyse → change → test → PR
│       ├── review.py      address review comments and failing CI on its PRs; review a colleague's PR
│       ├── self_review.py a run's change read by a reviewer before it is pushed, across its repos too; fixed or undone
│       ├── prompts.py     what Claude is asked, and checks that its answers are usable
│       ├── guidance.py    the instruction files each repo keeps for AI tools
│       ├── verify.py      sandboxed setup/test commands, JUnit results, base-branch baselines
│       ├── agent.py       headless Claude Code session, as the developer; hands another AI's account to api_agent.py;
│       │                  sends a run's answer schemas as one, so the prompt cache stays valid
│       ├── api_agent.py   the same session with another AI, through its API; its file tools are toolbox.py, run in the sandbox
│       ├── assistant.py   Claude reading a Slack message to themselves: what it asks for, and the answer (text only, no tools)
│       ├── limits.py      the Claude account's usage limits and daily cap: holding runs, waiting for a reset
│       ├── rules.py       release branches, fix versions, urgency by Jira priority
│       ├── gitops.py      git as the developer: list branches, clone, commit, push (each command names its git dir, kept outside the sandbox)
│       ├── workspace.py   a run's folders: clones, their git dirs, scratch; removing them; the self-heal loop
│       ├── sandbox.py     bubblewrap sandbox for setup/test commands
│       ├── cancel.py      stopping a run
│       └── runlog.py      what a run logged and what Claude reported it cost, kept with the run
├── evals/               real Claude runs on made-up work, with tokens and cost (`python -m evals.run`); no test starts them
├── deploy/              the service on each system: service.sh (make service, make docker-service), the systemd unit, the Docker settings (deploy/README.md)
├── tests/
├── Makefile           short names for the commands: `make` lists them
├── Dockerfile             the server in a Linux container, for macOS, Windows and Linux
├── docker-compose.yml     how that container runs: data/ mounted, what the sandbox needs
├── README.md              what ShadowDev is, and where each doc is
├── FEATURES.md            the short version (also the page's Features tab)
├── INSTALL.md             the first run, step by step, on each system
├── docs/                  user guide, admin guide, safety model, architecture (this file)
├── data/                  database and its key, backups, logs and Claude's config (created; never committed)
└── worktrees/             workspaces of running issues, deleted when each run ends
```

## Layers

Python standard library only (`http.server`, `sqlite3`, `urllib`), plus `cryptography`. Each layer
only calls the ones below it:

```
routes/  ──▶  services/  ──▶  repositories/  ──▶  SQLite (data/shadowdev.db)
   │              │      └──▶  clients/       ──▶  Jira, GitHub
   ▼              └──────────▶  automation/   ──▶  git, Claude Code, the sandbox
views/        (all layers pass models/ around)
```

| Layer | Owns | Does not |
|---|---|---|
| `routes/` | parsing the request, cookies, CSRF/Origin checks, choosing the response | business rules, SQL |
| `services/` | validating against Jira/GitHub/Claude, decisions, the run queue | read forms or HTTP headers |
| `repositories/` | SQL, encryption of tokens | call Jira/GitHub, make decisions |
| `models/` | plain dataclasses | I/O |
| `views/` | HTML, escaping every outside value | lookups |
| `automation/` | working on one issue: clone, Claude, sandboxed tests, PR | know about HTTP |

`app.py` builds everything once (`build_app(cfg)`) and `server.py` hands each request to the
function in `routes.ROUTES` for its method and path.

A request to the developer's page, e.g. `POST /run`:

```
server.Handler → routes.ROUTES[("POST", "/run")]
  → request.form_action: same Origin, live session, CSRF token, loads the User
  → settings.action: calls RunService.request(user, keys, together, project_id)
       → finds each key's project among the developer's → checks in Jira, as the project's Jira
         account, that it is assigned to them → RunQueue.submit → RunRepository.add
  → redirect to /?ok=queued, or on UserError the page again with the message (400)
```

A webhook: `routes/webhook.py` checks the body size, `WebhookService.handle` verifies the signature
and timestamp, drops replays, matches the developer, and queues it. A `RunQueue` worker then reads
the project and the developer afresh and calls `automation.pipeline.process_issues` with the
`Actor` of their subscription: the Jira, GitHub and Claude accounts they chose for that project.

## Adding things

- **A page action**: a function in the right `services/` class (raise `UserError` for anything the
  developer should read), then a route in `routes/settings.py` with `action("<notice key>", …)`, a
  message for it, with the tab its form is on, in `views/home.NOTICES`, and the form in that tab's
  `views/<tab>.py`.
- **A new area of the site**: a new `routes/<area>.py` with its own `ROUTES`, merged in
  `routes/__init__.py`. Wrap signed-in POST routes in `form_action`.
- **A column or table**: change `SCHEMA` in `repositories/database.py`, bump `VERSION`, and upgrade
  databases of the previous versions in `database._upgrade_schema` (in one transaction). Encrypt anything secret with `db.encrypt`.
- **A setting of the server**: a line in `models/server.GROUPS` (the Server tab shows it), and a field on `Config`, read in
  `Config.from_settings`.
- **A code host**: a client in `clients/` with `GitHub`'s methods and answers, in `forges.CLIENTS`; its name, repo paths and
  page addresses in `models/forge.py`; who its tokens sign in to git as in `gitops.USERS`.
- **An AI provider** with an OpenAI-compatible API: its name and address in `models/ai.py`.
- **An issue tracker**: a client with `Jira`'s methods and answers (`clients/tracker.py` has what they share), in
  `trackers.CLIENTS`; its name, site and issue addresses in `models/tracker.py`. A search
  is a `tracker.Query`: its JQL, and the same in parts.
- **A chat that is read**: a client with `Slack`'s methods and answers, in `clients/messengers.py`; its channels' and members' IDs
  in `models/messenger.py`, told apart from every other chat's.
- **A chat webhook**: its hosts in `models/chat.py`, its message format in `clients/chat.py`.
- **A pipeline step**: `automation/pipeline.py` for the order of steps, `prompts.py` for what Claude
  is asked, `verify.py` for anything that runs commands, `workspace.py` for a run's folders and the
  self-heal loop (shared with reviews), `gitops.py` for git, `sandbox.py` for what runs in the sandbox.

## Tests

```bash
make test                # .venv/bin/python -m unittest
make test T=tests.test_server_runs.RunsWebTest.test_stop_button   # one test
```

- `tests/test_pipeline.py` runs the whole pipeline against real local git repos, with the commands
  really running in the sandbox, and Jira, GitHub and Claude faked. It covers bugs and tasks, the
  developer's base branch and identity, the base-branch baseline, the self-heal retry, the give-up
  path, push permissions, repeat webhooks, untested repos, the default-branch fallback, and that
  commands can't see ShadowDev's secrets or change the code that is committed.
- `tests/test_server_*.py` (auth, pages, projects, runs, settings, webhook; shared setup in
  `tests/server_base.py`) drive the real HTTP server: opening the page with a link, connecting
  personal and office accounts, adding and editing projects, the Server tab, and cover
  CSRF and Origin checks, webhook routing to projects, sites and developers, per-project webhook
  secrets, the run queue (parallel runs, turns, restarts, stopping, pausing, limits, graceful
  shutdown), run logs and costs, rate limits, /health, token warnings, recent activity, and config.
- `tests/test_atlassian.py` covers Jira's addresses and tokens, with and without scopes. `tests/test_places.py` covers the
  first start, importing a `.env` and replacing the key.
- `tests/test_store.py` covers the repositories: token encryption, several accounts per developer,
  projects per site, sessions, account deletion, the schema upgrades, key
  rotation, backups, and erasing run logs with a Jira account.
- `tests/test_rules.py` covers release branches, fix versions, urgency and issue types.
- `tests/test_releases.py` covers the status rules: their checks (root cause on bugs only), moving
  complete tickets, the Slack message for incomplete ones, the schedule, and **Check now**.
- `tests/test_rest.py` serves local HTTP: a redirect is never followed (so the token stays with its host), and a
  body over the cap is refused. `tests/test_people.py` covers a team's database that becomes one person's. `tests/test_run_queue.py` covers what ends a run's job and a job that never started.
  `tests/test_review_requests.py` covers the Slack asks, and that a long message is matched in bounded time.
- `tests/test_forges.py` covers repo addresses and the other code hosts' clients, `tests/test_trackers.py` the issue trackers beside
  Jira, `tests/test_messengers.py` Mattermost and Teams, `tests/test_chat.py` the chat webhooks, and
  `tests/test_api_agent.py` another AI's session, against a provider faked on a local server and the real sandbox.
- `tests/test_evals.py` checks the cases of `evals/` without Claude.
- `tests/test_server_mcp.py` covers the MCP server over HTTP: the token (shown once, kept as a hash, replaced, revoked, expiring, a legacy token without expiry),
  the Bearer check, the Origin check and the body cap, the JSON-RPC protocol (negotiation, notifications, errors), the
  tools' schemas and output, their caps and secret hiding, and that one developer's token sees only their own runs.
