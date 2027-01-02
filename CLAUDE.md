# ShadowDev

An app one person runs on their own computer: it works on the Jira bugs and tasks assigned to them. Claude Code
analyses the issue, changes the project's repos, their tests run in a sandbox, and a PR is opened
with their own GitHub token. They have any number of Jira, code host, AI and chat accounts (e.g. office and personal);
projects are rows in the database, each on one Jira site, and each project's subscription says which accounts it runs with
(projects can share accounts). README.md
links to the docs: FEATURES.md (the short version, also the page's Features tab, `views/features.py`:
keep them alike), docs/USER-GUIDE.md, docs/ADMIN.md, docs/SAFETY.md (the safety model) and
docs/ARCHITECTURE.md (the layers).
INSTALL.md is the first-run guide for each system (Linux directly; Docker on macOS, Windows, Linux):
a change to setup, the Makefile or the Docker files updates it too. This file covers what to
know before editing.

There is no login and no `.env`. `shadowdev open` (the tray, `make open`) makes a one-time link that signs a browser in. The first
start makes the key (`startup.py`, `data/secret.key`), and an older version's `.env` is imported once and left as it is. The
server's own settings are on the Server tab (`models/server.py`), stored encrypted. One `users` row is the **owner**
(`users.owner()`), who the page is for; other rows are only in databases from when this served a team (branch `team-server`), and
`services/people.py` asks what to do with them. "Developer" in code and docs is a `users` row.

## Commands

The Makefile has short names for these (`make` lists them): `make up`/`upd`/`down`, `open`, `dev`, `test`, `lint`,
`check`, `dry`, `backup`, `rotate`, `service`/`docker-service` (start by itself: deploy/service.sh), `desktop` (app menu and tray icon),
`deb` (the desktop package, deploy/deb/build.sh, into `dist/`).

```bash
.venv/bin/python -m unittest            # all tests (~1.5 min); needs git, bwrap, prlimit on PATH
.venv/bin/python -m unittest tests.test_server_runs.RunsWebTest.test_stop_button   # one test
uv run ruff check                       # lint (config in pyproject.toml); `--fix` sorts imports and the like
.venv/bin/python -m shadowdev           # the server (needs bwrap, claude)
.venv/bin/python -m shadowdev open      # its page, signed in
.venv/bin/python -m shadowdev --reload  # the same, restarted whenever shadowdev/ changes (development)
.venv/bin/python -m shadowdev dry-run --summary "..."   # real pipeline, nothing sent to Jira/GitHub
make docker-up / docker-test           # the same server in Docker (macOS, Windows): Dockerfile, docker-compose.yml
make desktop                            # Linux desktop: app menu entry and tray icon (deploy/desktop/shadowdev-tray.py)
```

The tray (`deploy/desktop/shadowdev-tray.py`) runs with the system's `/usr/bin/python3` for its GObject and
libdbusmenu bindings (a StatusNotifierItem over D-Bus), never `.venv`; the server never imports it. It controls the server only through `make upd`/
`make down` or `systemctl`, and learns addresses from `python -m shadowdev addresses` and the page's link from `open --print`. After
changing it, run `make desktop`: it re-installs the entries and icons and restarts a running icon with the new code.

The `.deb` (`make deb`; `.github/workflows/release.yml` attaches it to each release) installs the code in `/usr/lib/shadowdev`
without `pyproject.toml`: that is how `config.places` and the tray tell an installed copy from a checkout. Installed, data/ and
worktrees/ are in `~/.local/share/shadowdev/` (`config.STATE_DIR`), and the old `.env` to import is `config.ENV_FILE`: code uses
those names, never `PROJECT_ROOT / "data"`. The
tray controls the installed server through the user unit `deploy/deb/shadowdev.service`. A new file the server reads at
runtime goes into `build.sh` too.

The Docker image must keep the sandbox working (the compose `security_opt` and `cap_drop` are what
`bwrap` needs, nothing more; deploy/README.md, Docker) and must never contain `.env` or `data/`
(`.dockerignore`). A new tool the server runs goes into the Dockerfile too.

Releases are annotated tags `vX.Y.Z` on `main` with a GitHub Release, cut when an update needs attention
(a schema change, changed behaviour). The commit that is tagged sets `version` in
`pyproject.toml` to the same number. The release workflow builds the `.deb` from the tag, which must match that version. Release notes link files at the tag (`blob/vX.Y.Z/...`), not
relatively, and when `database.VERSION` changed they say so: upgrades can't be undone (a backup is made first).

## Code hosts, AI providers, chats

- `github` in names (`Repo.github`, `GitHubAccount`) means the code host. A repo is its **slug** (`models/forge.py`): `owner/name` on
  github.com, with its host in front elsewhere (`gitlab.com/group/app`); a non-GitHub login is stored the same way. Addresses and
  PR links come from `models/forge.py`, never a hard-coded `github.com`. Clients come from `forges.forge(account.host, account.token)` and
  all answer in GitHub's shapes. An account is only used for repos on its own host (`Project.host`; checked in `RunQueue._actor`).
- `jira` in names (`jira_client`, `JiraAccount`, `cloud_id`) means the issue tracker. Another's site (`models/tracker.py`, `TRACKERS`) has a
  cloud ID and account IDs with "/" in them, which Atlassian's never have (`tracker.is_jira`); clients come from `trackers.jira_client`
  and answer in Jira's shapes. An issue's address is `tracker.issue_url`, never `/browse/`; a search is a `tracker.Query`. Sprints,
  fix versions, custom fields, status rules, webhooks and Atlassian's privacy reports are Jira's only. Accounts connect by token
  (Jira: email and API token, `clients/atlassian.py`), sent only to the site's own host.
- `slack` in names (`user.slack`, `slack_channel`) means the chat read and written as the developer: Slack, Mattermost (`CHAT_HOSTS`) or
  Teams (`models/messenger.py`). Clients come from `messengers.messenger(account)` and answer in Slack's shapes; there can be several,
  one per project (`user.slack_in(project_id)`); check
  `account.is_on(channel)` before using a stored channel: it may be another chat's.
- `claude` in names (`ClaudeAccount`, `ClaudeSession`) means the AI. Another provider's account (`provider`, `options`; `models/ai.py`) works
  through `automation/api_agent.py`, its tools through `automation/toolbox.py`: standalone Python run by whatever `python3` the sandbox has,
  so it imports nothing of ShadowDev's. Its token never enters a process's environment. `account.credential` is what refusals know it by.
- Chat webhooks (`models/chat.py`, `clients/chat.py`) only send. The address is a secret: `Webhook` keeps it out of errors. They take Slack's
  markup, escaped like for Slack.
- Addresses are never free in a form of an account: hosts are built in, `*.atlassian.net`, or on the Server tab (`GIT_HOSTS`, `CHAT_HOSTS`,
  `AI_ENDPOINTS`; `app.use_hosts`), so nothing can be aimed at the network by accident.

## Layout and layering

```
routes/ → services/ → repositories/ → SQLite
                    → clients/ (Jira, GitHub, ...)
                    → automation/ (pipeline: git, Claude, sandbox)
models/ (dataclasses) and views/ (HTML) are used across layers.
app.py builds everything (build_app); server.py dispatches to routes.ROUTES[(method, path)].
```

- **routes/** do HTTP only: read the request, call one service, respond. Signed-in POST routes
  must be wrapped in `request.form_action` (Origin, session, CSRF). Page actions use
  `settings.action(notice_key, fn)`, so a `UserError` re-renders the page with its message.
- **Slack commands** (`services/slack_commands.py`, a developer's messages to themselves, off unless `Limits.slack_commands`):
  only the developer's own messages that start with the trigger count; the issue keys and PR links acted on are read
  from the message by regex, never from Claude (`automation/assistant.py`, text only, no tools); every command is
  acknowledged with the same fixed line, `ACK` ("🕵️ ShadowDeving... ⚡": in their own conversation, the one thing posted that names
  ShadowDev; replies in a thread it answered count without the trigger; what ShadowDev
  posts there is told apart by `ACK`, `OWN_STARTS` (keep in step with `review_pr`'s `say` lines) and the recorded
  answers' timestamps), answered briefly, and recorded in the `CommandLog` (a new kind of
  command is a `kind` there). Claude never acts: it only names an action (work, review, move, ask) and its status or
  search words; ShadowDev validates and does it (a move: assigned to them, a transition Jira lists; a search: words
  reduced to `[\w.-]`, their own projects and repos; code: `services/code_facts.py`, a few files at a ref of their repos
  through GitHub, never `SECRET_FILE_RE` files, secret-looking lines hidden). Replies never name a tool, and go through
  `services/slack_text.pretty` (escape first, then bullets, bold and links, done by code, never by asking Claude for more).
- **services/** hold the rules. They take plain values (never a form or headers) and raise
  `services.errors.UserError` for anything the developer should see. Other exceptions are bugs.
- **repositories/** hold all SQL. One `Database` (connections, schema, versions, Fernet), and
  `UserRepository` (people and their accounts; `users.subscriptions` is a `SubscriptionRepository`, how
  their projects run), `ServerSettingsRepository`, `ProjectRepository`,
  `SessionRepository`, `RunRepository` (runs, webhook events) on top of it. Open a new connection per
  call (`with closing(self.db.connect()) as conn, conn:`); the web threads and run workers share it.
- **models/**: `User` holds its `JiraAccount`s (with `Site`s), `GitHubAccount`s, `ClaudeAccount`s
  and `Subscription`s; `User.actor(project_id)` resolves the `Actor` a run acts as. The pipeline
  only ever sees an `Actor`, never a `User`. `models/release.py` holds a project's `StatusRule`s
  (moving complete tickets, run by `services/releases.py`); `models/run.py` holds `RunFilter` and
  `RunPage` for searching Recent runs.
- **automation/**: `pipeline.py` orders the steps, `prompts.py` is what Claude is asked and checks
  that its answers are usable, `verify.py` runs setup/test commands and compares them with the
  base-branch baseline, `agent.py` runs the `claude` CLI, `limits.py` holds runs the Claude account's usage limits would
  cut off and waits for their reset, `sandbox.py` builds the bwrap command,
  `gitops.py` runs git (every command names its git dir and work tree), `workspace.py` holds a run's
  folders and the self-heal loop that pipeline and review share, `self_review.py` has a session of its own
  review a run's change (and what its repos call of each other) before it is pushed: its fixes go through
  `heal`, and fixes that fail are undone (`gitops.restore`) so the change that passed ships.

- **views/static/**: the signed-in pages work as one app. `app.js` loads links between them and their
  forms with fetch and swaps `<main data-app>`; every other script registers with `ShadowDev.mount(fn)`,
  which runs on each swap, and returns a function that stops its timers, streams and `document`
  listeners. A form that leaves the app (Teams, deleting everything) is marked `data-reload`. Every signed-in
  page includes all of `components.APP_SCRIPTS`. Recent runs hears of changes from `GET /runs/events`
  (server-sent events, `routes/settings.run_events`), and Overview (`views/overview.py`, its data from
  `services/overview.py`) loads `GET /overview` again whenever Recent runs refreshes (`shadowdev:runs`).
  Live logs asks `GET /logs/live` for what the developer's own working runs logged (`RunQueue.live`).
  A form that deletes, stops, or changes something asks first: `components.confirm`; a running run's step comes from `Timings.step`
  through `runlog`, and `models/run.PHASES` maps steps to its progress bar: a new step name needs a phase.

Keep to these boundaries when adding code; docs/ARCHITECTURE.md "Adding things" lists where each kind of change goes.

## Rules

- **No new dependencies** without asking. It is deliberately stdlib-only (`http.server`, `sqlite3`,
  `urllib`) plus `cryptography`. No web framework, no ORM, no requests.
  Ruff is a development-only dependency (`uv sync` installs it); the server never imports it.
- Lint must pass (`uv run ruff check`). Silence a security finding only on its line, with the reason
  (`# noqa: S… (why)`), never for a whole file.
- **Security invariants. Never weaken these:**
  - Jira issue text, comments and attachments, Claude's output, and repo code are hostile. Attachments
    are only written to `_attachments/` in the workspace (allowlisted types, size-limited, safe
    names) for Claude to read, and are fetched without following redirects. Every command that runs repo code
    goes through `verify.run_command` (bwrap sandbox + `prlimit`); Claude runs sandboxed too.
  - CI output (check summaries, job logs) is hostile like issue text: it comes from running the PR's
    code and its dependencies. Job logs are fetched by following GitHub's redirect without the token.
  - A branch is deleted only when its PR was merged and nothing was pushed since (`pipeline.earlier_work`).
  - PR review comments are instructions only from people with access to the repo
    (`review.REVIEWERS`), and only for the PR's own code. A PR is reviewed, and approved, only when
    it is in a repo of the project whose Slack channel asked, and never the developer's own. A PR is
    approved unread only between the branches the developer chose (`Settings.approves_unreviewed`),
    after the same checks as a review.
  - Secrets of the server's settings live only in `Config`, never in `os.environ`, so child processes can't
    inherit them. Child environments are allowlists (`sandbox.env`, `gitops._env`).
  - Git ignores hooks, fsmonitor and global config (`gitops.SAFE`). The GitHub token reaches git
    only through the credential helper's environment, never in a URL, argv or config.
  - Tokens are stored encrypted (`db.encrypt`), and sessions are stored only as hashes. Token fields of
    models are `field(repr=False)`, and log files are private (`logfiles.py`: `700`/`600`). A new
    encrypted column is added to `database.ENCRYPTED`, or `rotate` would leave it under the old key.
  - Copies of the database (`Database.backup`) are deleted by `forget_copies` whenever a
    developer or a Jira account is removed, and when the key is rotated.
  - A run's log, the activity list and the Slack command history (`repositories/command_log.py`: clipped text, the
    latest 100 per developer, shown as escaped text on the Slack commands tab) are shown only on the page.
    The metrics (`/metrics`, the Metrics tab) hold counts of them only. Activity never holds a
    secret or Jira account data; run logs are deleted when one of the developer's Jira accounts goes.
  - Routes anyone can call without signing in are rate limited (each `Route` in `routes.ROUTES` gives its `limit`; `routes.LIMITS` is derived from them).
  - **The MCP server** (`POST /mcp`, `routes/mcp.py`) is read only and per developer: its tools (`services/mcp.py`) read runs through
  the token's developer ID only, never start, change or stop a run, and never return a token, setting, run note or plan, nor Jira
  data. Tokens are stored as hashes, one per developer (`repositories/mcp_tokens.py`).
- Every HTML value goes through `views.components.esc`. Notices are fixed strings looked up by key.
  - Pages run no script but `views/static/*.js` inlined by `components.script` with the CSP nonce: no inline
    handlers (`onclick=`), no other script sources. Images are only `data:` URIs (`components.LOGO`).
  - Webhooks need a valid HMAC signature and a fresh timestamp, and are accepted only once.
  - A run's code is deleted when it ends (`workspace.remove_code`); only a dry run keeps its change.
    A run waiting for a Claude limit to reset has not ended; it waits at most `limits.RESETS_SOON`.
    Its transcript is deleted from every Claude config dir it may have used (`agent.config_dirs`).
  - `workspace.sweep` deletes what cut-off runs left when the server starts, only once the server has its address
    (`server.serve`): a second server started by mistake must not touch the first one's runs.
  - The sandbox hides the machine's logs, other drives and homes (`sandbox.HIDDEN`), and with `pasta` installed gives
    each command its own network (`sandbox.pasta`): this machine's localhost only through `SANDBOX_HOST_PORTS`.
    Start sandboxed commands with `sandbox.Process`: killing pasta alone leaves the command running. VS Code's snap
    terminal can't run the packaged pasta, so its tests skip there: run them with `systemd-run --user --pipe --wait`.
  - No run starts on a Claude account past its daily cap (`limits.SPEND`, kept in `claude_spend` apart from the runs).
  - A run uses another Claude account than its subscription's only with `Settings.switch_claude`
    on (`Actor.spare_claudes`), and only the same developer's.
  - A developer can only act on issues assigned to them (to the Jira account of their
    subscription), re-checked against Jira before running.
  - A project is saved only while its GitHub account can push to all its repos.
  - Setup/test commands must not change what is committed (`verify.check` compares
    `gitops.snapshot` before and after). A command writes only its own clone or worktree and its
    report folder (`sandbox.wrap_command`): never another clone, nor scratch, where ShadowDev writes.
  - A change is never pushed when it edits CI configuration (`verify.CI_CONFIG`: CI runs it with the
    repo's secrets) or what runs by itself on a developer's machine (`verify.AUTO_RUN`), or adds a credential (`verify.CODE_SECRET_RE`): `verify.unshippable`, checked in
    `workspace.heal`, which every flow that pushes goes through.
  - The page answers only on this computer: a session counts only when the request's Host is `localhost` or `127.0.0.1`
    (`Request.on_this_computer`), whatever the public address or a DNS name says. Only `/webhook`, `/mcp`, `/health` and `/metrics`
    answer elsewhere. A link that opens it works once, for 5 minutes, and is stored as a hash; only the command line makes one.
  - `data/secret.key` is `600`, never logged, shown, copied into a backup or into the Docker image.
  - Several people in a database: nothing of anyone's is merged or deleted, and nothing runs (`subscriptions.UNDECIDED`
    counts as paused), before the page's answer (`services/people.py`).
- Every automation is a switch in `models.settings.Settings`, per subscription, checked where it acts
  (pipeline, review, services.reviews, webhook, poller) through `actor.settings`. A new automation
  gets a switch, a line in `views/projects.SWITCHES`, and a test with it off.
- Nothing posted to Jira, GitHub or Slack names ShadowDev, Claude, AI or a tool: it is the developer's
  own, in the first person (prompts end with `VOICE`, `BRIEF` and `COMMENTS`: short answers and short code comments). A run's Jira comments start with one of
  `models/issue.RUN_COMMENT_STARTS` and are recognised by that and their author; a new kind of comment
  gets its start there. `test_nothing_posted_anywhere_names_a_tool` guards this.
- Nothing project-specific in prompts or rules: a project's conventions come from its own files
  (`automation/guidance.py`), its commands, branches and statuses from the project's settings. How
  its Jira works (sprints, fix versions and which, bug and task issue types, root cause field) is
  the project's (`Project`, set in its editor); a switch for one of those is shown and acts
  only where the project has it (`views/projects.applies`). Defaults must fit any team.
- Runs work at any time. Outside the developer's working hours in the project (`Settings.at_work`)
  only what other people see waits: a run's PRs and what follows them (`pipeline.open_prs`, held as a
  `models/publication.Publication`), Slack replies to reviewers (`ask_for_review(later=)`),
  reminders, and comments on Jira tickets and GitHub PRs (`RunQueue` wraps a run's clients in
  `outbox.Holding`; a new comment call goes in `outbox.HELD_CALLS`); a review asked for in Slack is
  posted on GitHub but answers in its thread only with reactions. They wait in `held`
  (`repositories/held.py`) and `services/outbox.py` sends them once the hours begin. Direct messages
  and emails to the developer are never held. A new message that other people see checks the hours too.
- Issue keys become branch and directory names, so validate them with `rules.ISSUE_KEY_RE`.
- A run started by hand changes only the repos its developer chose (`process_issues(only=)`): the
  others are never tested or committed, whatever Claude edits there.
- Schema changes bump `database.VERSION` and upgrade the previous version in `Database.__init__`,
  in one transaction (`database._upgrade_schema`; DDL included: it uses an explicit `BEGIN`).
- Log through `logging.getLogger("shadowdev")`. Every pipeline step is logged with the run's label. What
  is logged on a run's thread is also kept as its log (`automation/runlog.py`), so never log a secret.
- Stopping the server is graceful (`RunQueue.drain`): a new background thread that starts work must
  not leave it half-done when the process exits.

## Tests

- `tests/test_pipeline.py` runs the real pipeline against local bare git repos with Claude, Jira
  and GitHub faked; `test_server_*.py` (on `server_base.py`) drive the real HTTP server; `test_store.py` covers the repositories.
- `tests/helpers.py` builds a config, developers with accounts (`add_developer`), projects
  (`add_project`) and subscriptions (`join`) in a real database.
- Mocks patch names **where they are used**, so moving a function means updating the patch target:
  `services.accounts.{forge, Jira, Slack, messenger, tracker_client, check_token, check_api}`, `services.projects.{forge, jira_client, gitops}`,
  `services.runs.jira_client`, `services.run_queue.{process_issues, jira_client}`,
  `services.account_checks.{forge, messenger}`, `services.poller.jira_client`, `services.releases.{jira_client, messenger}`,
  `automation.pipeline.{ClaudeSession, messenger, send_mail}` (emails from releases too), `automation.review.{ClaudeSession, messenger}`,
  `services.reviews.{forge, messenger, address_review, fix_ci, fix_conflicts, review_pr}`, `services.notifications.messenger`,
  `services.outbox.{forge, jira_client, messenger}`, `services.slack_commands.{messenger, assistant, jira_client, forge}`, `clients.chat.request_json`.
- `verify.BASELINES` caches baseline results across runs, and across restarts in the database once
  `build_app` hands it `repositories/baselines.py` (results only, never output); tests clear it,
  store and all, in `setUp`. Tests that
  record Claude usage clear `limits.USAGE` the same way, and `limits.SPEND.use(None)` after `build_app`.
- Only `server.serve` sets `RunQueue.desktop`, so tests never show a notification on the desktop.
- `clients/refusals.REFUSALS` (tokens a platform keeps refusing, not sent again) is global: `build_app` and
  `server_base.Env` reset it (`AccountGuard.install`); a test that builds neither and counts refusals configures it.
  A new client that sends a developer's token goes through `refusals.guarded`.
- `evals/` measures what tests can't: real Claude runs on made-up issues (`python -m evals.run`), pull requests to review
  (`evals.review`), what comes after a pull request (`evals.followup`: comments, CI, conflicts) and the small model's
  decisions (`evals.small`), with tokens and cost. They use the developer's own
  Claude login and cost usage, so only people start them: before and after a change to a prompt, a schema or a model
  (`--save before.json`, then `--against before.json`; `--repeats 3`, as answers vary). `tests/test_evals.py` checks the cases offline.
- A conversation sends one answer schema from start to end (`ClaudeSession(answers=...)`): Claude Code puts the schema
  before the conversation, so another one makes Claude read all of it again at full price instead of from its cache.
- `total_cost_usd` is the cost of the whole conversation so far; `ClaudeSession._new_cost` takes what one request added.
- `tests/__init__.py` points `tempfile` at one folder that is deleted when the tests end; keep using
  `tempfile.mkdtemp()` in tests, never a fixed path.
- Don't name a module under `shadowdev/` `test*.py`: unittest discovery would import it as a test.
- Run the full suite after any code change. It is fast and covers the security checks. A change only to
  non-code files (Markdown docs, Docker and deploy files, the Makefile: what CI's `paths-ignore` skips) runs
  no tests and no lint. A doc kept in step with code (`views/features.py` for FEATURES.md) is code.
- CI (`.github/workflows/ci.yml`) has git, bwrap and prlimit but no `claude`: a test must not need it
  installed (patch `shadowdev.config.shutil.which` around `config.check_tools`). CI skips pushes that change
  only docs, Docker, deploy files or the Makefile (its `paths-ignore`); a test that starts reading one of
  those takes it off that list.

## Don't touch

- `data/` (and an older version's `.env`) hold real secrets: the token database, its key and Claude's config. Don't
  read, print or commit them. `worktrees/` holds live run workspaces.
- Projects live in the database.
- `../market-place-fe` and `../market-place-services` are the repos ShadowDev works *on*, not part of it.
