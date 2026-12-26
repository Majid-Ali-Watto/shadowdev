<p align="center"><img src="shadowdev/views/assets/logo.jpg" alt="ShadowDev" width="200"></p>

# ShadowDev

An app for your own computer that works on the Jira bugs and tasks assigned to you, **as you**: Claude Code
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
| see how it works, as flow diagrams | [docs/FLOW.md](docs/FLOW.md) |
| run it for the first time (Linux, macOS, Windows) | [INSTALL.md](INSTALL.md) |
| use it: accounts, projects, runs, switches, Slack reviews | [docs/USER-GUIDE.md](docs/USER-GUIDE.md) |
| look after it: the Server tab, webhooks, backups, the key | [docs/ADMIN.md](docs/ADMIN.md) |
| know what it guards and how | [docs/SAFETY.md](docs/SAFETY.md) |
| change its code: layout, layers, tests | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [CLAUDE.md](CLAUDE.md) |
| have it start by itself | [deploy/README.md](deploy/README.md) |
| know what personal data it stores | [PRIVACY.md](PRIVACY.md) |

## In short

- For one person, on their own computer: no sign-up, no server to share, no settings file. Connect as many accounts as you
  use (office and personal) of each kind: issue trackers (Jira, or GitHub, GitLab, Gitea, Linear, Azure Boards), code hosts
  (GitHub, GitLab, Bitbucket, Azure DevOps, Gitea, Forgejo), AI (Claude, or OpenAI, Gemini, Grok, DeepSeek, Mistral, Groq,
  OpenRouter, a local model) and chats (Slack, Mattermost, Teams, Discord, Google Chat, email).
- Projects live on the web page: paste the repo URLs and Jira keys, pick the accounts it runs with (projects can share
  them), and choose what to automate.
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
- **Every run uses your own tokens.** A run can only reach repos you can already read, and its clones are deleted when it ends.
- **No password, no settings file.** The page opens with a link that works once, made by a command only you can run, and
  answers only on this computer. Settings and tokens are kept in its database, encrypted.

The details and known limits are in [docs/SAFETY.md](docs/SAFETY.md).

## Ask your AI client (MCP)

Claude Code or another MCP client can read your runs: `claude mcp add --transport http shadowdev <url>/mcp --header
"Authorization: Bearer <token>"`, with the token from your Accounts tab. It is read only (recent runs, one run's status,
stage and PR links) and sees only your own runs. See [the user guide](docs/USER-GUIDE.md#your-ai-client-mcp-optional).

## Commands

`make` lists them all.

```bash
make up        # the server in the terminal (make upd: in the background; make down: stop)
make open      # its page, signed in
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
