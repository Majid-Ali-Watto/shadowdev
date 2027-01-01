# Installing ShadowDev

A step-by-step guide to running ShadowDev on your own computer, on Linux, macOS or Windows. It is an app for one
person: there is no account to make, no sign-in and no settings file. You start it, open it, and connect your accounts
on its page.

## 1. Choose how to run it

The safety of every run rests on a Linux sandbox (`bwrap`) and `prlimit`, which exist only on Linux.
On macOS and Windows, ShadowDev runs in a Linux container that brings them along.

| Your computer | How | Guide |
|---|---|---|
| **Linux** | directly, or in Docker | [2A](#2a-linux-directly) or [2D](#2d-linux-with-docker) |
| **Ubuntu or Debian desktop**, as an app | the `.deb` package, directly | [2E](#2e-linux-desktop-the-deb-package) |
| **macOS** (Apple silicon or Intel) | in Docker | [2B](#2b-macos-docker-desktop) |
| **Windows 10/11** | in Docker, from WSL2 | [2C](#2c-windows-docker-desktop-and-wsl2) |

Running directly and running in Docker use the same `data/` folder, so you can switch later without losing anything
(but never run both on one checkout at the same time).

Running directly needs the `passt` package (2A). A setup or test command is code shaped by whoever writes the
issues, and by the packages it installs. With `passt` it can't reach the services on your machine's `localhost` (a dev
database, a local admin page), your Docker containers nor your desktop session's sockets, while npm, uv and the internet
still work. Without it ShadowDev doesn't start; nor does it from the terminal of an editor installed as a snap (VS Code),
where `passt` can't run. Tests that need a database on your machine: allow its port on the **Server** tab. With
Docker, services you start listening on every address (`0.0.0.0`) can still be reached through Docker's network, so bind
them to `127.0.0.1`.

## 2. Get the code (every system but 2E)

```bash
git clone <this repository's URL> ShadowDev
cd ShadowDev
```

On Windows, do this inside WSL2 (section 2C), not in PowerShell. There is nothing to configure before the first start: it
makes its own encryption key, and everything else is on its page. Coming from a version with a `.env` file? See
[Updating from a version with `.env`](#updating-from-a-version-with-env).

## 2A. Linux, directly

For Debian, Ubuntu, Fedora, Arch and the like. Run it as a normal user, never as root.

1. **Install what it runs with.**

   ```bash
   sudo apt install git make bubblewrap passt iproute2 util-linux python3  # Debian, Ubuntu
   sudo dnf install git make bubblewrap passt iproute util-linux python3  # Fedora
   sudo pacman -S git make bubblewrap passt iproute2 util-linux python     # Arch
   curl -LsSf https://astral.sh/uv/install.sh | sh                # uv (installs Python packages)
   curl -fsSL https://claude.ai/install.sh | bash                 # the claude CLI
   ```

   Python must be 3.11 or newer (`python3 --version`). Open a new terminal afterwards, so `uv` and
   `claude` are on `PATH`. Also install what your projects' setup and test commands need, e.g.
   Node through [nvm](https://github.com/nvm-sh/nvm) for a JavaScript project.
2. **Install ShadowDev** into `.venv`: `make install`.
3. **Start it**: `make up`. It checks that git, `claude`, `bwrap` and `prlimit` are there and names
   any that is missing. It is running when it prints `listening on http://127.0.0.1:8080`. Ctrl+C
   stops it.
4. **Open it**, in another terminal: `make open`. Your browser opens the page, signed in. Continue with [step 3](#3-check-the-install).

`make upd` runs it in the background instead (`make logs` follows it, `make down` stops it), and
`make service` makes it a systemd service that starts on boot
([deploy/README.md](deploy/README.md)). On a Linux desktop, `make desktop` adds ShadowDev to the app
menu and an icon to the top bar that starts and stops it and opens its page
([deploy/README.md, Desktop](deploy/README.md#desktop-linux)).

## 2B. macOS (Docker Desktop)

1. **Install Docker Desktop** from [docker.com](https://www.docker.com/products/docker-desktop/),
   choosing **Apple silicon** or **Intel** (Apple menu → About This Mac says which). Open it once
   and wait until it says it is running. In **Settings → Resources**, give it at least 4 GB of memory
   (runs install packages and run test suites in parallel).
2. **Install git and make**, if `git --version` doesn't answer already: `xcode-select --install`.
3. **Start it**, from the ShadowDev folder in Terminal:

   ```bash
   make docker-up
   ```

   The first time, building the image takes a few minutes. Then `make docker-logs` should show
   `listening on http://0.0.0.0:8080` (Ctrl+C leaves the log; the server keeps running).
4. **Open it**: `make docker-open` prints a link; open it in your browser. Continue with [step 3](#3-check-the-install).

To keep it running, starting whenever you log in: `make docker-service` ([deploy/README.md](deploy/README.md)).

## 2C. Windows (Docker Desktop and WSL2)

Everything is typed in the Ubuntu terminal of WSL2, a Linux that runs inside Windows.

1. **Install WSL2 with Ubuntu.** Open PowerShell as administrator and run `wsl --install`, then
   restart Windows. Open **Ubuntu** from the Start menu and choose a user name and password.
2. **Install Docker Desktop** from [docker.com](https://www.docker.com/products/docker-desktop/).
   In its **Settings**: **General** → *Use the WSL 2 based engine* on; **Resources → WSL
   integration** → turn on **Ubuntu**; **Resources** → at least 4 GB of memory.
3. **In the Ubuntu terminal**, install git and make, and check that Docker answers:

   ```bash
   sudo apt update && sudo apt install -y git make
   docker version
   ```

4. **Get the code into your Linux home** (`cd ~` first, then step 2). Not under `/mnt/c/`: the database and
   the run workspaces are much slower and less reliable on the Windows drive.
5. **Start it**: `make docker-up`. Then `make docker-logs` should show `listening on
   http://0.0.0.0:8080`.
6. **Open it**: `make docker-open` prints a link; open it in your Windows browser (WSL2 forwards it). Continue with
   [step 3](#3-check-the-install).

To keep it running, starting whenever you sign in to Windows: `make docker-service`, in the Ubuntu
terminal ([deploy/README.md](deploy/README.md)).

WSL2 is also a Linux, so section 2A works there too, without Docker. Docker is the tested way.

## 2D. Linux with Docker

Nothing to install but Docker: no Python, `bwrap` or `claude` on the machine itself.

1. **Install Docker Engine and its compose plugin**: your distribution's packages (`docker.io` and
   `docker-compose-v2` on Ubuntu), or [Docker's own](https://docs.docker.com/engine/install/). Check
   with `docker compose version`. To run `docker` without `sudo`, add yourself to the `docker` group
   (`sudo usermod -aG docker $USER`, then log in again). That group is as powerful as root;
   the container itself runs as an unprivileged user.
2. **Start it**: `make docker-up`. `make docker-logs` should show `listening on http://0.0.0.0:8080`.
3. **Open it**: `make docker-open` prints a link; open it in your browser. Continue with [step 3](#3-check-the-install).

To keep it running, starting on boot: `make docker-service` ([deploy/README.md](deploy/README.md)).

## 2E. Linux desktop: the .deb package

ShadowDev as a desktop app, without a checkout, `make` or `uv`: an app menu entry and a top-bar icon
that start and stop it and open its page. It runs directly, so read the note on `passt` in
[step 1](#1-choose-how-to-run-it) first. It needs Ubuntu 24.04, Debian 12 or newer (Python 3.11 or later).

1. **Download** `shadowdev_<version>_all.deb` from the
   [latest release](https://github.com/Majid-Ali-Watto/shadowdev/releases/latest) (or build it from a
   checkout: `make deb`, into `dist/`).
2. **Install it**: `sudo apt install ./shadowdev_<version>_all.deb`. apt brings git, bubblewrap,
   prlimit, Python's `cryptography` and the tray's libraries along. Install the `claude` CLI yourself
   (`curl -fsSL https://claude.ai/install.sh | bash`), and what your projects' commands need.
3. **Open ShadowDev** from the app menu. It starts the server and opens the page in its own window, signed in.

The database, its key, logs and run workspaces are in
`~/.local/share/shadowdev/`. The server is the systemd user service `shadowdev`, which the icon starts
and stops (`systemctl --user status shadowdev`, `journalctl --user -u shadowdev -f`); to start it at login
without the icon: `systemctl --user enable shadowdev`. The other commands are `shadowdev <command>`
(`shadowdev backup`, `shadowdev dry-run --summary "..."`, `shadowdev --help`). Updating: install the new
`.deb` the same way, then *Stop server* and open ShadowDev again (on a schema change, `shadowdev backup`
first). `sudo apt remove shadowdev` removes the app and leaves your data.

## 3. Check the install

Optional, but it proves the sandbox works on this machine (about 2 minutes):

| Running | Command |
|---|---|
| directly (2A) | `make check` (lint and tests) |
| in Docker (2B, 2C, 2D) | `make docker-test` |

The end of the output says `OK`. `curl http://localhost:8080/health` answers `{"status": "ok"}`
while the server runs.

## 4. Connect your accounts

On the ShadowDev page (as many of each as you use, e.g. office and personal):

1. **Accounts → Issue trackers**: for Jira, your site (`https://acme.atlassian.net`), the email of your Atlassian account and
   an API token, made at [id.atlassian.com → Security → API tokens](https://id.atlassian.com/manage-profile/security/api-tokens).
   GitHub, GitLab, Gitea, Linear and Azure Boards issues work with an access token of theirs.
2. **Accounts → GitHub**: paste a personal access token, with a label such as *office*. A
   fine-grained token for the projects' repositories with **Contents** and **Pull requests** set to
   read and write (add **Checks**, **Commit statuses** and **Actions** read, so failing CI gets
   fixed), or a classic token with the `repo` scope. With organization SSO, authorize it for the
   organization. For GitLab, Bitbucket, Azure DevOps, Gitea or GitHub Enterprise choose the code host there ([User guide](docs/USER-GUIDE.md) says which
   token); your company's own GitLab, Gitea, Bitbucket Data Center or GitHub Enterprise is added on the **Server** tab first.
3. **Accounts → Claude**: install Claude Code, if you haven't yet, and run `claude setup-token`:

   ```bash
   curl -fsSL https://claude.ai/install.sh | bash      # macOS, Linux, WSL
   irm https://claude.ai/install.ps1 | iex             # Windows PowerShell
   claude setup-token
   ```

   Your browser opens: sign in to the Claude account to use and press **Authorize**, then paste
   the `sk-ant-oat…` token it prints into the page. An Anthropic Console API key works too.
   No Claude? **Accounts → Another AI** takes an API key of OpenAI, Gemini, Grok, DeepSeek, Mistral, Groq or OpenRouter, or a
   model of your own (added on the **Server** tab).
4. **Projects → Add a project**, with its Jira project keys and repos (paste `owner/name` or the repo's URL), and choose the
   accounts it runs with. Projects can share accounts.
5. **Try it without touching Jira or GitHub** (a dry run: the real pipeline on a made-up issue,
   nothing posted or pushed):

   | Running | Command |
   |---|---|
   | directly | `make dry S="Login button does nothing"` |
   | in Docker | `docker compose exec shadowdev python -m shadowdev dry-run --summary "Login button does nothing"` |

6. **Run a real issue**: on the **Run issues** tab, **Run issues now** with an issue assigned to you. Its
   row on the **Recent runs** tab shows its progress, and its PR link when it is done.

From then on, issues assigned to you in your projects are worked on as they come in. The
[User guide](docs/USER-GUIDE.md) explains the rest: notes for Claude, automation switches, Slack reviews.

## 5. Optional

- **Start by itself**: `make desktop` (Linux desktop icon), `make service` or `make docker-service`
  ([deploy/README.md](deploy/README.md)).
- **The Server tab** has the rest: your own code hosts, Mattermost servers and AI models, email, and what the sandbox may use.
- **Jira webhooks.** ShadowDev asks Jira for new assignments every 15 minutes (*Settings*). To start the moment an issue is
  assigned, Jira must reach your computer: a tunnel, such as a named
  [Cloudflare tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/), pointing at
  `http://127.0.0.1:8080`, with its https address as **Public address** on the Server tab
  ([Admin](docs/ADMIN.md#jira-webhooks)). The page itself never opens through it.

## Updating from a version with `.env`

Earlier versions served a team and kept their settings in `.env`. The first start of this one (or `make docker-up`) reads that
file once: its encryption key and the settings still used move into `data/`, and the file is left as it is, no longer read. The
database is copied to `data/backups/` before it is upgraded; the upgrade can't be undone otherwise. Then:

1. Open the page (`make open`). If the database holds several people, it asks which one you are and what to do with the
   others' accounts. Nothing of theirs is deleted unless you say so.
2. **Connect Jira again**, with an API token: the old sign-in is gone. Projects, other accounts and run history are kept.

A `.env` elsewhere: `python -m shadowdev import-env FILE`, before the first start. The version for teams is on the branch
[`team-server`](https://github.com/Majid-Ali-Watto/shadowdev/tree/team-server).

## Everyday commands

| To | Directly | In Docker |
|---|---|---|
| Start | `make up` (or `make upd`, background) | `make docker-up` |
| Open its page | `make open` | `make docker-open` |
| Keep it running (starts by itself) | `make service` | `make docker-service` |
| App menu and top-bar icon (Linux desktop) | `make desktop` (`make desktop-remove` undoes it), or the `.deb` (2E) | |
| Stop (runs in progress finish first) | Ctrl+C, or `make down` | `make docker-down` |
| Follow the log | `make logs` | `make docker-logs` |
| Back up the database | `make backup` | `docker compose exec shadowdev python -m shadowdev backup` |
| Update to a new version | `git pull`, `make install`, start again | `git pull`, `make docker-up` |
| Run the tests | `make check` | `make docker-test` |
| A shell where ShadowDev runs | your terminal | `make docker-shell` |

`make` alone lists every command. Without make (PowerShell outside WSL2), the Docker commands are
`docker compose up -d --build`, `docker compose stop` and `docker compose logs -f`; create the
`data` folder first, or Docker creates it owned by root.

## When something goes wrong

| What you see | What to do |
|---|---|
| The page says to open it from this computer | this browser isn't signed in yet: `make open` (or the icon) opens it signed in |
| `secret.key is missing` | put `data/secret.key` back from your backup: the stored tokens can't be read without it |
| `bwrap is not installed or not on PATH` (or git, prlimit; `claude` is only a warning) | install it (2A, step 1), or use Docker |
| `bwrap: No permissions to create new namespace` | directly: on Debian, `sudo sysctl kernel.unprivileged_userns_clone=1`; on Ubuntu 24.04 and later, keep the `apparmor` profiles package that allows bwrap. In Docker: start it with `make docker-up` or `docker compose`, which give bwrap what it needs; a plain `docker run` doesn't |
| Jira did not accept this token | the email must be the token's Atlassian account's, and the token not expired (a year at most) |
| *Address already in use* | something else uses port 8080: stop it, or set another once: `PORT=8081 make up`, then **Port** on the Server tab (directly) or the port in `docker-compose.yml` (Docker) |
| `Permission denied` on `data/` | it belongs to another user (e.g. root, from an earlier `sudo`): `sudo chown -R $USER data` |
| The page doesn't open | `make logs` or `make docker-logs` says why; check `curl http://localhost:8080/health` |
| A run fails on its setup or test command | its **Log** (under Recent runs) shows the output. In Docker, a project that needs more than node, npm and uv needs its own image (deploy/README.md, *Docker*) |
