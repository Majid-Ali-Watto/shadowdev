# Running ShadowDev as a service

ShadowDev keeps running by itself on every system, with one command:

| System | Command | What starts it |
|---|---|---|
| Linux, run directly | `make service` | systemd, on boot: [`shadowdev.service`](shadowdev.service) |
| macOS (Docker Desktop) | `make docker-service` | Docker Desktop, opened at login by a launchd agent |
| Windows (Docker Desktop, from WSL2) | `make docker-service` | Docker Desktop, opened at sign-in from the Startup folder |
| Linux with Docker | `make docker-service` | Docker, on boot (`docker.service`) |

[`service.sh`](service.sh) does the work for both commands, and `make service-remove` or
`make docker-service-remove` undoes them. Below, under *Docker*, is what the container settings in
[`docker-compose.yml`](../docker-compose.yml) are for. Installing for the first time: start with
[INSTALL.md](../INSTALL.md).

For development on your own machine you don't need it: `make up` (in the terminal) or `make dev`
(restarted on every change) is enough.

## What it gives you

Started by hand (`make up`, `make upd`), the server stops when you log out or the machine reboots.
Installed as a service, systemd looks after it:

| | |
|---|---|
| Starts on boot | once the network is up |
| Restarts after a crash | 10 seconds later |
| Runs as a dedicated user | `shadowdev`, not you or root (see [docs/ADMIN.md](../docs/ADMIN.md#deployment-checklist)) |
| Stops gracefully | `systemctl stop` sends SIGTERM to the server only: runs in progress get up to 15 minutes to finish, queued runs start again with the server. Whatever is left after 16 minutes is killed |
| Private files | `UMask=0077`: everything it creates is readable only by its user |
| Logs | in the journal (`journalctl -u shadowdev`), and as always in `data/logs/` |

## Before installing

On the server, as the `shadowdev` user, ShadowDev must already start by hand:

1. Follow [INSTALL.md](../INSTALL.md), sections 2 and 2A: the Jira sign-in app created, `.env`
   filled in, `make install`.
2. Install that user's toolchains (the `claude` CLI, node, uv) and check that `make up` starts the
   server and the page opens. Then stop it (Ctrl+C).

## Installing

From the checkout, as a user who can `sudo` (or as root):

```bash
make service
```

It installs `/etc/systemd/system/shadowdev.service` from [`shadowdev.service`](shadowdev.service),
filled in for this checkout:

- `User=`: the owner of the checkout, so check it out as the user ShadowDev runs as
- `WorkingDirectory=` and `ExecStart=`: this checkout and its `.venv`
- `Environment=PATH=`: the folders holding that user's `claude`, `node` and `uv`, found through their
  login shell. A service does not read the shell profile, so a tool missing here makes the server
  refuse to start, naming the tool

It then starts the service and says whether it runs. Check it any time with `systemctl status
shadowdev` and `curl http://127.0.0.1:8080/health` (with your `HOST` and `PORT`). After moving the
checkout or installing a toolchain elsewhere, run `make service` again.

## Behind a reverse proxy

Put HTTPS in front (nginx, Caddy, or a named Cloudflare tunnel) with `PUBLIC_URL` set to its address.
The server limits what it can: each request must arrive within 30 seconds, and the routes anyone can
call are rate limited. It cannot limit request sizes or connections per address, so the proxy must:
the largest body (`client_max_body_size` in nginx; 64 KB covers the forms, 1 MB the webhooks), how long
a client may take to send its headers and body (`client_header_timeout`, `client_body_timeout`), and
the connections per address (`limit_conn`). Recent runs' live updates are a stream of up to 5 minutes,
so the proxy's read timeout must exceed that, and buffering stays off for it. See
[docs/ADMIN.md](../docs/ADMIN.md#starting-and-stopping).

## Day to day

| To | Run |
|---|---|
| See whether it runs | `systemctl status shadowdev` |
| Follow its log | `journalctl -u shadowdev -f` |
| Stop it (runs finish first) | `systemctl stop shadowdev` |
| Stop the runs at once, while it is stopping | `systemctl kill --kill-whom=main shadowdev` (a second SIGTERM to the server) |
| Restart it after an update | `git pull`, `make install`, `systemctl restart shadowdev` |
| Not start it on boot any more | `systemctl disable shadowdev` |
| Remove the service | `make service-remove` |

After changing `shadowdev.service`, run `make service` again.

`make backup` works while the service runs. Schedule it, e.g. a daily cron job of the `shadowdev`
user (`cd /home/shadowdev/ShadowDev && make backup`), and copy the backups off the machine with the
key kept separately (see [docs/ADMIN.md](../docs/ADMIN.md#backups-and-the-key)).

## Don't mix it with `make upd`

Use either the service or `make upd`/`make down` on one machine, not both: they would start two
servers on the same port, and the second refuses to start. `make down` only stops a server started
by `make upd`.

## Desktop (Linux)

On your own Linux machine (GNOME, KDE and others with tray icons; on GNOME the *AppIndicator*
extension, which Ubuntu has on), `make desktop` puts ShadowDev in the app menu and an icon in the
top bar, run by [`desktop/shadowdev-tray.py`](desktop/shadowdev-tray.py):

| | |
|---|---|
| The icon | in colour while the server answers its `/health`, faded while it doesn't; it starts at login |
| Its menu | whether it runs, *Open ShadowDev* (the page at `PUBLIC_URL`), *Start server*, *Stop server* (runs in progress finish first; while stopping, *Stop now* stops them), *Open today's log*, *Hide icon until next login* (the server keeps running) |
| The app menu entry | starts the icon, or opens the page when the icon runs; right-click it for *Open ShadowDev*, *Start server*, *Stop server* |
| Starting and stopping | as `make upd` and `make down`, or with `systemctl` when `make service` installed it (it asks for your password). A server started in a terminal (`make up`, `make dev`) shows as running, and is stopped there |

It runs with the system's Python and its GObject bindings, never ShadowDev's `.venv`, and speaks the
tray protocol (StatusNotifierItem) over D-Bus itself, with `libdbusmenu-glib` for the menu (Ubuntu
has both; when the menu library is missing, `make desktop` installs `gir1.2-dbusmenu-glib-0.4` with
`sudo apt-get`). Clicking the icon opens the page, in its own window when Chrome, Chromium, Edge or
Brave is installed. Opening the page (the icon, *Open ShadowDev*, the app menu entry) starts the
server first when it isn't running, and waits up to a minute for it to answer. It never
reads `.env`: `python -m shadowdev addresses` says where the server answers. After updating ShadowDev, run `make desktop` again: it re-installs the entries and icons and restarts
the icon with the new version. `make desktop-remove`
removes the entries, the icon files and the running icon; the server is left as it is.

**The .deb** (`make deb`, and attached to each GitHub release by `.github/workflows/release.yml`) installs the
same icon and menu entry for every user, without a checkout: the code in `/usr/lib/shadowdev`, the `shadowdev`
command ([`deb/shadowdev`](deb/shadowdev)), and the server as a systemd user service
([`deb/shadowdev.service`](deb/shadowdev.service)) that the icon starts and stops with `systemctl --user`. An
installed copy keeps `.env` in `~/.config/shadowdev/` and `data/` and `worktrees/` in `~/.local/share/shadowdev/`
(`config.places`); the icon's first start runs `shadowdev init`, which writes the `.env` with a new key, and opens
it. [`deb/build.sh`](deb/build.sh) lists what goes where. INSTALL.md, 2E, is the user's side.

## macOS, Windows and Linux with Docker

`make docker-service`, from the ShadowDev folder (on Windows, in the Ubuntu terminal of WSL2), starts
ShadowDev in Docker like `make docker-up` and makes Docker itself start by itself:

- **macOS**: a launchd agent, `~/Library/LaunchAgents/dev.shadowdev.docker.plist`, opens Docker
  Desktop in the background at login.
- **Windows**: `ShadowDev.cmd` in your Startup folder opens Docker Desktop when you sign in.
- **Linux**: `docker.service` is enabled, so Docker starts on boot.

The container's `restart: unless-stopped` does the rest: ShadowDev starts whenever Docker does, and
again after a crash. `make docker-down` stops it until the next `make docker-up`, and
`make docker-service-remove` stops it and removes what `make docker-service` added (on Linux,
`docker.service` stays enabled, since other containers may need it).

Docker Desktop is a desktop app: on macOS and Windows, ShadowDev runs while you are signed in, and
pauses while the computer sleeps. For a team server that is always on, use Linux.

## Docker

[`Dockerfile`](../Dockerfile) and [`docker-compose.yml`](../docker-compose.yml) run ShadowDev in a
Linux container: the way to run it on macOS and Windows, and an alternative to the service on Linux
([INSTALL.md](../INSTALL.md), sections 2B to 2D). `restart: unless-stopped` gives what the service gives: it
starts with Docker and restarts after a crash.

What the container gets, and why:

| Setting | Why |
|---|---|
| A user of its own (`HOST_UID`/`HOST_GID`: yours) | not root; files in the mounted `data/` stay yours. The code in the image is root's, so the server can't change it |
| `.env` mounted read-only as a file | never `env_file`: secrets stay in `Config`, out of the process environment that commands inherit |
| `HOST=0.0.0.0` inside, published on `127.0.0.1:8080` | reachable from this machine only, as without Docker; put a proxy with https in front to share it |
| `seccomp`, `apparmor` and `systempaths` unconfined | what `bwrap` needs to build each run's sandbox inside the container: user namespaces, mounts, and a `/proc` of its own. Docker's default profiles refuse these to everything in a container |
| `cap_drop: ALL`, `no-new-privileges` | in exchange: the container has no Linux capabilities and can't gain any, so code that got out of a run's sandbox is still an unprivileged user in a container |
| `stop_grace_period: 16m`, tini as PID 1 | `docker compose stop` is graceful like `systemctl stop`: runs in progress get up to 15 minutes. A second `docker compose kill -s TERM shadowdev` while it stops stops them at once. tini reaps the processes runs leave behind |
| Volumes for `worktrees/` and `.cache/` | live run workspaces stay off the host's file sharing, which is slow on macOS and Windows. `.cache/` holds each project's package caches (`.cache/shadowdev-sandbox/<project id>/`) |

Projects' setup and test commands run in this container (in the sandbox), so it has what they
usually need: node 22 with npm, and uv for Python. A project that needs more (another node version
through nvm, Java, a browser) gets an image of its own, `FROM shadowdev` with those added, named in
`docker-compose.yml`. Toolchains under the user's home are seen by the sandbox as on a host
(`SANDBOX_HOME_TOOLS`).

Everything the image is built from is pinned: the base images by digest, the `claude` CLI at an
exact version, and the Python packages by `uv.lock`'s hashes. A rebuild never pulls in whatever was
published last. Dependabot (`.github/dependabot.yml`) proposes newer base images and Python packages
a week after their release; a newer `claude` is an edit to the `Dockerfile`. Either way, check it
with `make docker-test`, then `make docker-up`.

Use either Docker or the service on one machine, not both, for the same reason as below.
