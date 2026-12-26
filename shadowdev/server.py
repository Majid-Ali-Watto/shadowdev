"""HTTP server: dispatches each request to its route (see routes/), and starts the run queue."""
import io
import json
import logging
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .app import App, build_app
from .automation import workspace
from .clients import desktop
from .config import Config
from .routes import LIMITS, ROUTES
from .routes.ratelimit import RateLimiter
from .routes.request import Request, RequestCut

log = logging.getLogger("shadowdev")

REQUEST_TIMEOUT_SECONDS = 20  # the most a client may pause between two sends, and the most a response's send may take
REQUEST_DEADLINE_SECONDS = 30  # the most the request may take to arrive: its line, headers and body together (slowloris)
MAX_CONNECTIONS = 64  # handled at once; more wait in the listen backlog instead of each getting a thread
DRAIN_SECONDS = 15 * 60  # what the runs in progress get to finish when the server is stopped


class Server(ThreadingHTTPServer):
    """A thread per connection, but at most MAX_CONNECTIONS at once, so a flood of connections
    can't exhaust the server's threads and memory."""
    daemon_threads = True

    def __init__(self, address, handler, max_connections: int = MAX_CONNECTIONS):
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(max_connections)

    def process_request(self, request, client_address):
        self._slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class DeadlineReader(socket.SocketIO):
    """The reads of a request from its connection. All of them end by one deadline, so a client that
    trickles its request in (a byte every few seconds) can't hold a connection for long: the stdlib
    would allow each read REQUEST_TIMEOUT_SECONDS, however many. A read that ends early (the deadline,
    a timeout, a client that went away) raises RequestCut. Sends keep REQUEST_TIMEOUT_SECONDS."""

    def __init__(self, sock: socket.socket, deadline: float):
        super().__init__(sock, "rb")
        self.deadline = deadline

    def readinto(self, buffer) -> int:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise RequestCut("the request did not arrive in time")
        self._sock.settimeout(min(left, REQUEST_TIMEOUT_SECONDS))
        try:
            return super().readinto(buffer)
        except OSError as e:
            raise RequestCut(f"the request was cut short: {e}") from e
        finally:
            self._sock.settimeout(REQUEST_TIMEOUT_SECONDS)


def make_handler(app: App, limiter: RateLimiter | None = None) -> type[BaseHTTPRequestHandler]:
    limiter = limiter or RateLimiter(LIMITS)

    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_TIMEOUT_SECONDS
        server_version, sys_version = "ShadowDev", ""  # not which Python answers

        def send_error(self, code, message=None, explain=None):
            """The stdlib's own answers (a malformed request, a method no route has): JSON like the app's,
            with only the status's standard phrase, never an echo of the request."""
            body = json.dumps({"status": self.responses.get(code, ("error",))[0].lower()}).encode()
            self.close_connection = True
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD" and code >= 200 and code not in (204, 304):
                self.wfile.write(body)

        def setup(self) -> None:
            super().setup()
            self.rfile.close()  # replaced: the request is read under its deadline
            self.rfile = io.BufferedReader(DeadlineReader(self.connection, time.monotonic() + REQUEST_DEADLINE_SECONDS),
                                           io.DEFAULT_BUFFER_SIZE)

        def handle(self) -> None:
            try:
                super().handle()
            except OSError:  # a client that went away while its request was read or answered: nothing to send to it
                log.debug("%s: connection ended early", self.address_string(), exc_info=True)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def _dispatch(self, method: str) -> None:
            req = Request(self, app)
            route = ROUTES.get((method, req.path))
            if not route:
                return req.json(404, "not found")
            wait = limiter.retry_after(req.client(), req.path)
            if wait:
                return req.json(429, "too many requests", [("Retry-After", str(wait))])
            try:
                route.handler(req)
            except (RequestCut, BrokenPipeError, ConnectionResetError):
                # The client stopped or went away: there is nobody to answer, so no response is tried.
                log.debug("%s %s: the client went away", method, req.path, exc_info=True)
            except Exception:
                log.exception("%s %s failed", method, req.path)
                if not req.sent:
                    try:
                        req.json(500, "internal error")
                    except OSError:
                        log.debug("%s %s: the 500 could not be sent", method, req.path, exc_info=True)

        def log_message(self, fmt, *args):  # route access logs through logging
            log.debug("%s - " + fmt, self.address_string(), *args)

    return Handler


def serve(cfg: Config) -> None:
    app = build_app(cfg)
    # First its address: a second server started by mistake stops here, before it touches the first one's runs.
    server = Server((cfg.host, cfg.port), make_handler(app))
    workspace.sweep(cfg)
    if desktop.available():
        app.queue.desktop = desktop.notify
    app.queue.start()  # resumes the runs that were queued when the server stopped
    app.privacy.start()  # Atlassian's personal data reporting
    app.account_checks.start()  # GitHub tokens refused or about to expire, told to their developers
    app.watcher.start()  # review comments on its PRs, and review requests in Slack
    app.poller.start()  # Jira, for the developers who turned polling on in Settings
    app.commands.start()  # Slack messages to themselves, for the developers who turned commands on in Settings
    app.releases.start()  # finished tickets moved by their projects' status rules, for those who switched it on
    app.outbox.start()  # PRs and Slack replies that waited for their developers' working hours
    log.info("Issue trackers: %s", ", ".join([*cfg.jira_sites, *(t.url for t in cfg.trackers)]))
    log.info("listening on http://%s:%d; developers open %s (Jira webhook at /webhook)", cfg.host, cfg.port, cfg.public_url)
    # Stopped by SIGTERM (systemd, `make down`) or Ctrl+C: nothing new is taken, the runs in progress
    # finish, and what is queued starts again with the server. A second signal stops those runs now.
    stop, hurry = threading.Event(), threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: (hurry if stop.is_set() else stop).set())
    threading.Thread(target=server.serve_forever, daemon=True, name="http").start()
    stop.wait()
    app.stopping.set()  # the pages' live updates end; their browsers find the server gone and stop asking
    server.shutdown()  # Jira sends again the events it could not deliver
    server.server_close()
    stopped = app.queue.drain(DRAIN_SECONDS, hurry)
    app.outbox.drain(DRAIN_SECONDS)  # what was waiting and is being sent is finished; the rest waits in the database
    log.info("stopped%s", f"; {stopped} run(s) in progress were stopped" if stopped else "")
