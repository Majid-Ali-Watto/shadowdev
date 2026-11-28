# ShadowDev in a Linux container, so it runs the same on Linux, macOS and Windows (Docker Desktop, or
# Docker in WSL2). The sandbox (bwrap) and prlimit are Linux tools: the container brings them along.
# docker-compose.yml runs it with what bwrap needs to create its sandbox; see deploy/README.md, Docker.
#
# Projects' setup and test commands run in this container too (in the sandbox), so it carries the
# toolchains they usually need: node and npm, and uv for Python. A project that needs more (Java, Go,
# a browser for its tests) gets a FROM shadowdev image of its own with those added.

# Base images by tag and digest: a tag can be moved to other content, a digest can't.
FROM node:22.21.1-bookworm-slim@sha256:25b3eb23a00590b7499f2a2ce939322727fcce1b15fdd69754fcd09536a3ae2c AS node

FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

# git, the sandbox, prlimit (util-linux), what tools fetching over https need, and the time zones
# developers' working hours are in (tzdata).
RUN apt-get update \
 && apt-get install -y --no-install-recommends git bubblewrap util-linux ca-certificates curl tini tzdata \
 && rm -rf /var/lib/apt/lists/*

# node and npm (outside $HOME, so the sandbox sees them read-only), the claude CLI at an exact version
# (its install script runs as root: never whatever was published last), and uv.
COPY --from=node /usr/local/bin/node /usr/local/bin/
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && npm install -g --no-fund --no-audit @anthropic-ai/claude-code@2.1.330 \
 && npm cache clean --force
COPY --from=ghcr.io/astral-sh/uv:0.9.5@sha256:f459f6f73a8c4ef5d69f4e6fbbdb8af751d6fa40ec34b39a1ab469acd6e289b7 /uv /uvx /usr/local/bin/

# ShadowDev's one dependency and what it needs, exactly as uv.lock has them, checked against its hashes.
COPY pyproject.toml uv.lock /tmp/lock/
RUN uv export --frozen --no-dev --no-emit-project --project /tmp/lock \
  | pip install --no-cache-dir --no-deps --require-hashes -r /dev/stdin \
 && rm -rf /tmp/lock

# A user of its own, not root. HOST_UID/HOST_GID: the host user's, so files in the mounted data/ stay
# theirs (`make docker-up` passes them). A group with that ID may exist already (macOS's staff, 20).
ARG HOST_UID=1000
ARG HOST_GID=1000
RUN uid=$([ "$HOST_UID" = 0 ] && echo 1000 || echo "$HOST_UID") gid=$([ "$HOST_GID" = 0 ] && echo 1000 || echo "$HOST_GID") \
 && (getent group "$gid" >/dev/null || groupadd --gid "$gid" shadowdev) \
 && useradd --uid "$uid" --gid "$gid" --create-home shadowdev

WORKDIR /app
# The code stays root's: the server can read it, not change it.
COPY . .
# data/ and worktrees/ are mounted over these; a new volume starts with their owner and mode.
RUN install -d -m 700 -o shadowdev data worktrees \
 && install -d -o shadowdev /home/shadowdev/.cache

USER shadowdev
ENV HOST=0.0.0.0 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"
# tini reaps the processes runs leave behind and passes SIGTERM on: runs in progress finish first.
STOPSIGNAL SIGTERM
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "shadowdev"]
