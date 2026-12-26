# ShadowDev at a glance

ShadowDev works on the Jira issues assigned to you, **as you**. It fixes them, tests the change, and
opens the PR, from your own computer. Details: [User guide](docs/USER-GUIDE.md), [Admin](docs/ADMIN.md), [Safety](docs/SAFETY.md). First run: [INSTALL.md](INSTALL.md).

## What it does

```mermaid
flowchart LR
    A[Assigned<br/><small>Jira bug or task</small>] --> B[Analysed<br/><small>root cause or plan on ticket</small>]
    B --> C[Changed<br/><small>code + regression test</small>]
    C --> D[Tested<br/><small>sandbox, vs base branch</small>]
    D -->|new failures| C
    D --> E[PR opened<br/><small>as you · ticket → In Review</small>]
```

- **Bugs.** Root cause on the ticket, a regression test that fails without the fix, the fix version set.
- **Tasks and stories.** An implementation plan on the ticket, then the change.
- **Several repos.** One run changes frontend and backend, with a PR in each; or only the repos you tick.
- **Reviewed first.** Before pushing, a strict reviewer reads the change; what it finds is fixed and tested again.
- **APIs matched.** Across repos, what one calls of another must still match; each PR says which to merge first.
- **Your conventions.** Follows each repo's CLAUDE.md, AGENTS.md, Copilot, Cursor and other AI rules.
- **Sent back.** Comment on a ticket after its PR and it works again, updating the same PR.
- **Retry or resume.** A failed run starts again in one click, or goes on from the analysis it kept.
- **Right model.** Rates each issue: Haiku, Sonnet or your default; a stronger one takes over if needed.

## How work starts

```mermaid
flowchart LR
    W[Jira webhook] --> Q[Queue<br/><small>by project and Jira priority</small>]
    P[Polling<br/><small>every 15 min</small>] --> Q
    R[Run issues now] --> Q
    Q --> X[Run<br/><small>with that project's accounts</small>]
```

- **By itself.** New assignments in chosen statuses and the active sprint start on their own.
- **Run issues now.** Keys or ranges: `MAR-1 to MAR-10 except MAR-3`.
- **Several at once.** In parallel, one after another (with a gap), or together on one branch.
- **Note for Claude.** Where to look, what to leave alone; for all issues or one. Never posted.
- **Priorities.** Runs at the same time and priority per project; urgent Jira issues first.

## When the issue is unclear

```mermaid
flowchart LR
    Q{Open question} -->|code settles it| D[Decides<br/><small>listed as PR assumptions</small>]
    Q -->|behaviour| R[Asks the reporter<br/><small>ticket comment</small>]
    Q -->|costly design| Y[Asks you<br/><small>Slack or email</small>]
    R --> C[Continues]
    Y --> C
    D --> C
```

- **Assumptions.** What it decided itself is listed in the PR for reviewers to check.
- **Ask the reporter.** Missing steps or expected behaviour, on the ticket; resumes on their reply.
- **Ask you.** Public APIs, stored data, two valid designs; *Answer* fills in the next run.

## After the PR

```mermaid
flowchart LR
    RC[Review comments] --> F[Fixed on PR branch<br/><small>tests run again</small>]
    CI[Failing CI] --> F
    MC[Merge conflicts] --> F
    F --> P[Pushed<br/><small>threads answered · reviewers asked again</small>]
```

- **How it publishes.** A PR, a draft PR, or only the branch for you to open.
- **Review requests.** Posted in the project's Slack, Mattermost or Teams channel, tagging each repo's reviewers, or through a Discord or Google Chat webhook.
- **Reminders.** Nobody reviewed it after a few hours? Reviewers are asked again.
- **Reviews for you.** Mention yourself with a PR link in Slack, Mattermost or Teams: it reviews, comments or approves.
- **Slack assistant.** Write to yourself in Slack, `shadowdev work on MAR-10`, `shadowdev move MAR-10 to In Review`, `shadowdev review <PR link>` or any question about your issues, PRs and runs, in your own words: it acts, moves a ticket, searches Jira and GitHub, reads a repo's files at a branch (never secrets), or answers. Each message is answered at once with 🕵️ ShadowDeving... ⚡, and recorded on the Slack commands tab (search, filter by status and type, pages).
- **Approve without review.** Branches you name, like `release/*` into `main`, are approved as you.

## Jira kept tidy

- **Status moves.** To In Progress, then In Review; back where it was if the run fails.
- **Status rules.** Moves finished tickets on once they have root cause, fix version, time logged.
- **Told what's missing.** Tickets a rule can't move yet are sent to you, with what each lacks.

## You stay in control

- **It is you.** Commits, PRs, comments and Slack messages use your accounts, in the first person.
- **Your switches.** Every automation is on or off per project, under Projects → Automation.
- **Working hours.** Work runs any time; PRs and comments others see wait for your hours.
- **Stop and pause.** Stop any run, or pause everything; settings are kept.
- **Overview.** A dashboard: what needs you, what runs, PRs in review, AI usage, held work.
- **How PRs did.** Merged, merged as opened, and the fixes they took; by project and by model.
- **Recent runs.** Live progress, logs, time and cost; search, filter, delete.
- **Live logs.** Your runs' log lines as they happen, like a terminal.
- **Asks first.** Deleting, stopping and saving changes are confirmed in a dialog.
- **Tell me.** Decisions, missing ticket fields and failed runs by Slack, Mattermost, Teams, Discord, Google Chat, email, or only on the page.
- **On your desktop.** A notification when a run is done, failed or asks you (Linux).
- **Activity.** Every change to your accounts and projects, searchable, with filters by type and time, a page at a time.

## Accounts and limits

- **Many accounts.** Office and personal Jira, code hosts, AI and chats; each project picks its own, and projects can share them.
- **Your code host.** GitHub, GitLab, Bitbucket, Azure DevOps, Gitea and Forgejo, on the internet or your company's own.
- **Your issue tracker.** Jira, or the issues of GitHub, GitLab, Gitea, Linear or Azure Boards: connected with a token.
- **Your AI.** Claude, or OpenAI, Gemini, Grok, DeepSeek, Mistral, Groq, OpenRouter or a model on your own server.
- **Usage limits.** Holds runs before a Claude limit cuts them off and resumes after the reset.
- **Switch Claude.** Or carries on with your other Claude account, conversation included.
- **Daily cap.** What each AI account may spend a day before new runs wait until midnight.
- **Refused tokens.** A token a platform keeps refusing is set aside and you are told; GitHub expiry is warned a week ahead.
- **Many projects.** Add one by pasting repo URLs and Jira keys, and choose the accounts it runs with.
- **Your AI client.** Ask Claude Code or another MCP client what ShadowDev is doing on an issue: status, stage, PR links, the last message. The run log stays in the web page. Read only, with a token of your own that you can replace or revoke.

## Running it

- **Yours alone.** Runs on Linux directly, or in Docker on macOS, Windows and Linux; no account, no password, no settings file.
- **The Server tab.** Your own code hosts, AI models, email and the sandbox's limits, on the page, stored encrypted.
- **Dry run.** The real pipeline on a made-up issue; nothing sent to Jira or GitHub.
- **Backups and keys.** `make backup`, and a new encryption key without connecting accounts again.
- **Monitoring.** A Metrics tab, and `/metrics` for run counts, cost and queue; `audit` writes what ran, as CSV or JSON.
- **Graceful restarts.** Runs in progress finish; queued ones start again.

## Safe by design

```mermaid
flowchart LR
    subgraph Server
      S[(Encrypted tokens)]
      subgraph Sandbox [bubblewrap sandbox]
        C[Claude] --- T[Tests]
        WS[Run workspace<br/><small>deleted at run end</small>]
      end
    end
    Sandbox -. no access .-> S
```

- **Sandboxed.** Claude and the tests can't see secrets, other runs, your logs or your home folder, nor, with `passt`, reach your machine's services.
- **No code kept.** Clones and Claude's transcript are deleted when a run ends.
- **Your issues only.** Assigned to you, checked against Jira before each run.
- **Encrypted tokens.** Never shown back, never in a URL or log.
- **This computer only.** The page opens with a link that works once, and never through a public address.
- **Tests can't cheat.** Setup and test commands may not change committed code; no new failures allowed.
- **Nothing risky pushed.** A change never edits CI configuration, `CODEOWNERS` or git hooks, or carries a token or private key.
- **Humans approve.** PRs still need your team's review; CI stays the judge of tests.
