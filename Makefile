# ShadowDev's commands. `make` or `make help` lists them.
PY := .venv/bin/python
# The process ID of the server started by `make upd`.
PID := data/shadowdev.pid

.DEFAULT_GOAL := help
.PHONY: help install up start upd down stop dev test lint fix check dry open rotate backup logs service service-remove desktop desktop-remove deb \
	docker-up docker-open docker-down docker-logs docker-test docker-shell docker-service docker-service-remove

help:  ## list these commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  make %-12s %s\n", $$1, $$2}'

install:  ## create .venv with the dependencies (and ruff)
	uv sync --locked

up:  ## start the server (needs bwrap, claude); then make open
	$(PY) -m shadowdev

start: up  ## the same as up

upd:  ## start the server detached (in the background); make logs follows it, make down stops it
	@mkdir -p -m 700 data
	@if [ -f $(PID) ] && kill -0 "$$(cat $(PID))" 2>/dev/null; then echo "already running (pid $$(cat $(PID)))"; exit 1; fi
	@setsid nohup $(PY) -m shadowdev >/dev/null 2>&1 & echo $$! > $(PID)
	@sleep 2; if kill -0 "$$(cat $(PID))" 2>/dev/null; then echo "started (pid $$(cat $(PID)))"; \
	else rm -f $(PID); echo "the server did not start; run 'make up' to see why"; exit 1; fi

down:  ## stop the detached server: runs in progress finish first (up to 15 min); run it again to stop them now
	@if [ ! -f $(PID) ] || ! kill -0 "$$(cat $(PID))" 2>/dev/null; then echo "no detached server is running"; rm -f $(PID); exit 0; fi; \
	pid=$$(cat $(PID)); kill -TERM "$$pid"; echo "stopping (pid $$pid): runs in progress finish first; Ctrl+C here and 'make down' again stops them now"; \
	while kill -0 "$$pid" 2>/dev/null; do sleep 1; done; rm -f $(PID); echo "stopped"

stop: down  ## the same as down

dev:  ## start the server, restarted whenever shadowdev/ changes
	$(PY) -m shadowdev --reload

test:  ## run the tests; one of them: make test T=tests.test_server_runs.RunsWebTest.test_stop_button
	$(PY) -m unittest $(T)

lint:  ## check the code with ruff
	uv run ruff check

fix:  ## let ruff fix what it can (import order and the like)
	uv run ruff check --fix

check: lint test  ## lint, then the tests

dry:  ## run the pipeline on a made-up issue, nothing sent: make dry S="Login button does nothing"
	@test -n "$(S)" || { echo 'usage: make dry S="the issue title"'; exit 2; }
	$(PY) -m shadowdev dry-run --summary "$(S)"

open:  ## open the page in the browser, signed in (the server must be running)
	@$(PY) -m shadowdev open

rotate:  ## re-encrypt stored tokens with a new key; stop the server first
	$(PY) -m shadowdev rotate-key

backup:  ## copy the database to data/backups/ (kept 7 days), safe while the server runs
	$(PY) -m shadowdev backup

logs:  ## follow today's server log
	tail -f data/logs/shadowdev.log

service:  ## Linux: install the systemd service (starts on boot, restarts after a crash); asks for sudo
	@bash deploy/service.sh install native

service-remove:  ## stop and remove the systemd service (runs in progress finish first)
	@bash deploy/service.sh remove native

TRAY := deploy/desktop/shadowdev-tray.py
TRAY_LIB := gir1.2-dbusmenu-glib-0.4

desktop:  ## Linux desktop: ShadowDev in the app menu and an icon in the top bar (start, stop, open); again after updating it
	@/usr/bin/python3 -c "import gi; gi.require_version('Dbusmenu', '0.4')" 2>/dev/null || \
		{ echo "installing $(TRAY_LIB), the tray menu's library (asks for sudo)"; sudo apt-get install -y $(TRAY_LIB) python3-gi; }
	@/usr/bin/python3 $(TRAY) install
	@pkill -f "$(TRAY)$$" 2>/dev/null && sleep 1 || true
	@# Started by the user's systemd, the icon gets the desktop session's environment, not this shell's
	@# (a terminal inside a snap, such as VS Code's, would pass the snap's on to the browser it opens).
	@systemd-run --user --collect --quiet --unit=shadowdev-tray "$(CURDIR)/$(TRAY)" 2>/dev/null || \
		setsid /usr/bin/python3 $(TRAY) >/dev/null 2>&1 < /dev/null &
	@echo "the icon is in the top bar (restarted with this version)"

desktop-remove:  ## remove ShadowDev from the app menu and the top bar (the server is left as it is)
	@pkill -f "$(TRAY)$$" 2>/dev/null || true
	@/usr/bin/python3 $(TRAY) remove

deb:  ## build the .deb (dist/shadowdev_<version>_all.deb): ShadowDev on a Linux desktop without a checkout
	@bash deploy/deb/build.sh

# Docker: the same server on Linux, macOS and Windows (deploy/README.md, Docker). The commands above
# that use $(PY) run inside it as: docker compose exec shadowdev python -m shadowdev <command>.
COMPOSE := HOST_UID=$$(id -u) HOST_GID=$$(id -g) docker compose
# What bwrap needs inside a container, as docker-compose.yml gives it, for docker-test.
SANDBOX_OPTS := --cap-drop ALL --security-opt no-new-privileges --security-opt seccomp=unconfined \
	--security-opt apparmor=unconfined --security-opt systempaths=unconfined

docker-up:  ## build and start ShadowDev in Docker, detached; then make docker-open
	@mkdir -p -m 700 data
	$(COMPOSE) build
	@# Once: the key and settings of an older ShadowDev's .env. The file itself is never in the container.
	@if [ -f .env ] && [ ! -f data/secret.key ]; then \
		$(COMPOSE) run --rm -v "$(CURDIR)/.env:/tmp/old.env:ro" shadowdev python -m shadowdev import-env /tmp/old.env; fi
	$(COMPOSE) up -d
	@echo "started: make docker-open gives the link that opens it; make docker-logs follows the log"

docker-open:  ## a link that opens the page signed in, once (ctrl+click it)
	@$(COMPOSE) exec -T shadowdev python -m shadowdev open --print

docker-down:  ## stop it in Docker: runs in progress finish first (up to 15 min)
	$(COMPOSE) stop
	$(COMPOSE) down

docker-logs:  ## follow its log in Docker
	$(COMPOSE) logs -f

docker-test:  ## run the tests in the Docker image, with the sandbox as it runs there
	$(COMPOSE) build
	docker run --rm $(SANDBOX_OPTS) shadowdev python -m unittest $(T)

docker-service:  ## macOS, Windows (WSL2), Linux: start it in Docker, and again whenever Docker starts (at login or boot)
	@bash deploy/service.sh install docker

docker-service-remove:  ## undo docker-service, and stop it (runs in progress finish first)
	@bash deploy/service.sh remove docker

docker-shell:  ## a shell in the running container (dry runs, backup: python -m shadowdev ...)
	$(COMPOSE) exec shadowdev bash
