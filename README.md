<p align="center"><img src="shadowdev/views/assets/logo.jpg" alt="ShadowDev" width="200"></p>

# ShadowDev

A team server that works on the Jira bugs and tasks assigned to you, **as you**: Claude Code
analyses the issue, changes the project's repos, their tests run in a sandbox, and a PR is opened
with your own GitHub token.

```mermaid
flowchart LR
    J[Jira issue<br/>assigned to you] --> A[Analyse] --> C[Change + test<br/><small>sandboxed</small>] --> P[PR as you] --> R[Review fixes,<br/>CI, conflicts]
```

## Start here

| You want to | Read |
|---|---|
| know what it does, in two minutes | [FEATURES.md](FEATURES.md) |
| run it for the first time (Linux, macOS, Windows) | [INSTALL.md](INSTALL.md) |
| use it: accounts, projects, runs, switches, Slack reviews | [docs/USER-GUIDE.md](docs/USER-GUIDE.md) |
| run the server: `.env`, webhooks, backups, the key, deployment checklist | [docs/ADMIN.md](docs/ADMIN.md) |
| know what it guards and how | [docs/SAFETY.md](docs/SAFETY.md) |
| change its code: layout, layers, tests | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [CLAUDE.md](CLAUDE.md) |
| run it as a service | [deploy/README.md](deploy/README.md) |
| know what personal data it stores | [PRIVACY.md](PRIVACY.md) |

## In short

- One server for the whole team. Each developer signs in with Jira (or GitHub, GitLab, Gitea, Linear or Azure Boards) and
  connects their code host (GitHub, GitLab, Bitbucket, Azure DevOps, Gitea, Forgejo) and AI accounts (Claude, or OpenAI, Gemini, Grok, DeepSeek, Mistral, Groq, OpenRouter, a local
  model), as many of each as they use (office and personal). Slack, Mattermost, Teams, Discord, Google Chat and email tell them and their team.
- Projects live on the web page: paste the repo URLs and Jira keys. Each developer joins with the
  accounts it should run with, and chooses what to automate.
- Python standard library plus `cryptography`. Claude and the tests run in a
  [bubblewrap](https://github.com/containers/bubblewrap) sandbox, and no code is kept after a run.

## Design decisions

- **Ticket text is treated as hostile.** Anyone who can write a Jira issue can write to the prompt, so Claude gets
  only read, search and edit tools and cannot run commands.
- **Tests run in an allowlist sandbox.** They execute code Claude wrote, so they see a read-only system, an almost
  empty home and no secrets. The internet stays open, because `npm` and `uv` need it.
- **Git runs outside the sandbox.** Sandboxed commands can't write a clone's git data, and hooks are ignored, so
  generated code can't change how it is committed or pushed.
- **CI configuration is never pushed.** CI runs with the repository's secrets, so a workflow written from a ticket
  could leak them. Those edits are left to the developer.
- **Every run uses its developer's own tokens.** A run can only reach repos that developer can already read, and its
  clones are deleted when it ends.

The details and known limits are in [docs/SAFETY.md](docs/SAFETY.md).

## Ask your AI client (MCP)

Claude Code or another MCP client can read your runs: `claude mcp add --transport http shadowdev <url>/mcp --header
"Authorization: Bearer <token>"`, with the token from your Accounts tab. It is read only (recent runs, one run's status,
stage and PR links) and sees only your own runs. See [the user guide](docs/USER-GUIDE.md#your-ai-client-mcp-optional).

## Commands

`make` lists them all.

```bash
make up        # the server in the terminal (make upd: in the background; make down: stop)
make test      # all tests
make lint      # ruff
make dry S="Login button does nothing"   # the real pipeline on a made-up issue; nothing sent
make backup    # copy the database to data/backups/
```

## Author and contact

**Majid Ali**, Full Stack Web Developer (Islamabad, Pakistan).

- Email: [majidaliqau@gmail.com](mailto:majidaliqau@gmail.com)
- Portfolio: [majidev.netlify.app](https://majidev.netlify.app)
- LinkedIn: [majid-ali-074b97245](https://www.linkedin.com/in/majid-ali-074b97245/)
- GitHub: [@Majid-Ali-Watto](https://github.com/Majid-Ali-Watto)

Bug reports and ideas: [open an issue](https://github.com/Majid-Ali-Watto/shadowdev/issues).
