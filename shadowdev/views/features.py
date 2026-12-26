"""The Features tab: what ShadowDev does, at a glance. Fixed text, nothing from outside.
FEATURES.md says the same for the repo; keep the two alike."""


def _flow(label: str, steps: list[tuple[str, str]]) -> str:
    """A left-to-right diagram of steps (top to bottom on a narrow screen). A step's title may hold
    several choices separated by " / ", drawn stacked: any one of them leads on."""
    def step(title: str, detail: str) -> str:
        choices = title.split(" / ")
        head = (f'<b>{title}</b>' if len(choices) == 1
                else '<span class="flow-or">' + "".join(f"<b>{c}</b>" for c in choices) + "</span>")
        return f"<li>{head}<span>{detail}</span></li>"
    return f'<ol class="flow" aria-label="{label}">{"".join(step(t, d) for t, d in steps)}</ol>'


WIDE = 120  # a use case with more text than this takes a whole row


def _bullets(items: list[tuple[str, str]]) -> str:
    return '<ul class="features">' + "".join(
        f'<li{" class=wide" if len(d) > WIDE else ""}><b>{t}</b><span>{d}</span></li>' for t, d in items) + "</ul>"


def _id(title: str) -> str:
    return "f-" + "".join(c if c.isalnum() else "-" for c in title.lower()).strip("-")


# (title, a diagram or "", the use cases): one card each, in this order.
SECTIONS = [
    ("What ShadowDev does", _flow("A run, step by step", [
        ("Assigned", "a Jira bug or task, to you"),
        ("Analysed", "root cause or plan, on the ticket"),
        ("Changed", "code, plus a test proving the fix"),
        ("Tested", "in a sandbox, against the base branch"),
        ("PR opened", "as you, ticket to In Review"),
    ]), [
        ("Bugs.", "Root cause on the ticket, a regression test that fails without the fix, the fix version set."),
        ("Tasks and stories.", "An implementation plan on the ticket, then the change."),
        ("Several repos.", "One run changes frontend and backend, with a PR in each; or only the repos you tick."),
        ("Reviewed first.", "Before pushing, a strict reviewer reads the change; what it finds is fixed and tested again."),
        ("APIs matched.", "Across repos, what one calls of another must still match; each PR says which to merge first."),
        ("Your conventions.", "Follows each repo's CLAUDE.md, AGENTS.md, Copilot, Cursor and other AI rules."),
        ("Sent back.", "Comment on a ticket after its PR and it works again, updating the same PR."),
        ("Retry or resume.", "A failed run starts again in one click, or goes on from the analysis it kept."),
        ("Right model.", "Rates each issue: Haiku, Sonnet or your default; a stronger one takes over if needed."),
    ]),
    ("How work starts", _flow("How runs start", [
        ("Webhook / Polling / Run now", "instant, every 15 min, or by hand"),
        ("Queue", "by project and Jira priority"),
        ("Run", "with that project's accounts"),
    ]), [
        ("By itself.", "New assignments in chosen statuses and the active sprint start on their own."),
        ("Run issues now.", "Keys or ranges: MAR-1 to MAR-10 except MAR-3."),
        ("Several at once.", "In parallel, one after another (with a gap), or together on one branch."),
        ("Note for Claude.", "Where to look, what to leave alone; for all issues or one. Never posted."),
        ("Priorities.", "Runs at the same time and priority per project; urgent Jira issues first."),
    ]),
    ("When the issue is unclear", _flow("What happens to an open question", [
        ("Code settles it / Behaviour / Costly design", "what kind of question it is"),
        ("Decides / Asks reporter / Asks you", "PR assumptions, ticket comment, Slack or email"),
        ("Continues", "after the answer, or with what it has"),
    ]), [
        ("Assumptions.", "What it decided itself is listed in the PR for reviewers to check."),
        ("Ask the reporter.", "Missing steps or expected behaviour, on the ticket; resumes on their reply."),
        ("Ask you.", "Public APIs, stored data, two valid designs; Answer fills in the next run."),
    ]),
    ("After the PR", _flow("After the PR is open", [
        ("Review comments / Failing CI / Conflicts", "on a PR it opened"),
        ("Fixed", "on the PR's branch, tests run again"),
        ("Pushed", "threads answered, reviewers asked again"),
    ]), [
        ("How it publishes.", "A PR, a draft PR, or only the branch for you to open."),
        ("Review requests.", "Posted in the project's Slack, Mattermost or Teams channel, tagging each repo's reviewers, or through a Discord or Google Chat webhook."),
        ("Reminders.", "Nobody reviewed it after a few hours? Reviewers are asked again."),
        ("Reviews for you.", "Mention yourself with a PR link in Slack, Mattermost or Teams: it reviews, comments or approves."),
        ("Slack assistant.", "Write to yourself in Slack, shadowdev work on MAR-10, shadowdev move MAR-10 to In Review, shadowdev review <PR link> or any question about your issues, PRs and runs, in your own words: it acts, moves a ticket, searches Jira and GitHub, reads a repo's files at a branch (never secrets), or answers. Each message is answered at once with 🕵️ ShadowDeving... ⚡, and recorded on the Slack commands tab (search, filter by status and type, pages)."),
        ("Approve without review.", "Branches you name, like release/* into main, are approved as you."),
    ]),
    ("Jira kept tidy", "", [
        ("Status moves.", "To In Progress, then In Review; back where it was if the run fails."),
        ("Status rules.", "Moves finished tickets on once they have root cause, fix version, time logged."),
        ("Told what's missing.", "Tickets a rule can't move yet are sent to you, with what each lacks."),
    ]),
    ("You stay in control", "", [
        ("It is you.", "Commits, PRs, comments and Slack messages use your accounts, in the first person."),
        ("Your switches.", "Every automation is on or off per project, under Projects → Automation."),
        ("Working hours.", "Work runs any time; PRs and comments others see wait for your hours."),
        ("Stop and pause.", "Stop any run, or pause everything; settings are kept."),
        ("Overview.", "A dashboard: what needs you, what runs, PRs in review, AI usage, held work."),
        ("How PRs did.", "Merged, merged as opened, and the fixes they took; by project and by model."),
        ("Recent runs.", "Live progress, logs, time and cost; search, filter, delete."),
        ("Live logs.", "Your runs' log lines as they happen, like a terminal."),
        ("Asks first.", "Deleting, stopping and saving changes are confirmed in a dialog."),
        ("Tell me.", "Decisions, missing ticket fields and failed runs by Slack, Mattermost, Teams, Discord, Google Chat, email, or only on this page."),
        ("On your desktop.", "A notification when a run is done, failed or asks you (Linux)."),
        ("Activity.", "Every change to your accounts and projects, searchable, with filters by type and time, a page at a time."),
    ]),
    ("Accounts and limits", "", [
        ("Many accounts.", "Office and personal Jira, code hosts, AI and chats; each project picks its own, and projects can share them."),
        ("Your code host.", "GitHub, GitLab, Bitbucket, Azure DevOps, Gitea and Forgejo, on the internet or your company's own."),
        ("Your issue tracker.", "Jira, or the issues of GitHub, GitLab, Gitea, Linear or Azure Boards: connected with a token."),
        ("Your AI.", "Claude, or OpenAI, Gemini, Grok, DeepSeek, Mistral, Groq, OpenRouter or a model on your own server."),
        ("Usage limits.", "Holds runs before a Claude limit cuts them off and resumes after the reset."),
        ("Switch Claude.", "Or carries on with your other Claude account, conversation included."),
        ("Daily cap.", "What each AI account may spend a day before new runs wait until midnight."),
        ("Refused tokens.", "A token a platform keeps refusing is set aside and you are told; "
                            "GitHub expiry is warned a week ahead."),
        ("Many projects.", "Add one by pasting repo URLs and Jira keys, and choose the accounts it runs with."),
        ("Your AI client.", "Ask Claude Code or another MCP client what ShadowDev is doing on an issue: status, stage, PR links, "
         "the last log lines. Read only, with a token of your own that you can replace or revoke."),
    ]),
    ("Running it", "", [
        ("Yours alone.", "Runs on Linux directly, or in Docker on macOS, Windows and Linux; no account, no password, no settings file."),
        ("The Server tab.", "Your own code hosts, AI models, email and the sandbox's limits, on the page, stored encrypted."),
        ("Dry run.", "The real pipeline on a made-up issue; nothing sent to Jira or GitHub."),
        ("Backups and keys.", "make backup, and a new encryption key without connecting accounts again."),
        ("Monitoring.", "A Metrics tab, and /metrics for run counts, cost and queue; audit writes what ran, as CSV or JSON."),
        ("Graceful restarts.", "Runs in progress finish; queued ones start again."),
    ]),
    ("Safe by design", "", [
        ("Sandboxed.", "Claude and the tests run in bubblewrap: no secrets, other runs, logs or home folder, nor, with passt, your machine's services."),
        ("No code kept.", "A run's clones and Claude's transcript are deleted when it ends."),
        ("Your issues only.", "Only issues assigned to you, checked against Jira before each run."),
        ("Encrypted tokens.", "Stored encrypted; never shown back, never in a URL or log."),
        ("This computer only.", "The page opens with a link that works once, and never through a public address."),
        ("Tests can't cheat.", "Setup and test commands may not change committed code; no new failures allowed."),
        ("Nothing risky pushed.", "A change never edits CI configuration, CODEOWNERS or git hooks, or carries a token or private key."),
        ("Humans approve.", "PRs still need your team's review; CI stays the judge of tests."),
    ]),
]


def features_panel() -> str:
    jump = "".join(f'<a href="#{_id(title)}">{title}</a>' for title, _, _ in SECTIONS)
    return f'<nav class="jump" aria-label="Sections">{jump}</nav>' + "".join(
        f'<section class="card" id="{_id(title)}"><div class="card-head"><h3>{title}</h3></div>'
        f'{diagram}{_bullets(items)}</section>' for title, diagram, items in SECTIONS)
