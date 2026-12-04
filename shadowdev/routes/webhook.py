"""What other machines call: the Jira webhook (/webhook?project=<id> per project, or the shared
/webhook), /health for a reverse proxy or monitor, and /metrics for monitoring (with METRICS_TOKEN)."""
import hmac

from ..services import metrics as run_metrics
from .request import Request, Route, parse_id

MAX_BODY_BYTES = 1_000_000
WEBHOOK_LIMIT = 600  # per client and minute: a Jira site sends every issue event of its projects
HEALTH_LIMIT = 60  # per client and minute: a monitor asks every few seconds at most
METRICS_LIMIT = 30  # per client and minute: a scrape every 15 seconds is 4; also what bounds guesses at the token


def receive(req: Request) -> None:
    length = req.content_length()
    if not 0 < length <= MAX_BODY_BYTES:
        return req.json(413 if length else 400, "bad body size")
    project = req.arg("project")
    project_id = parse_id(project) if project else None
    if project and project_id is None:
        return req.json(401, "bad signature")  # as for an unknown project: IDs can't be probed
    status, message = req.app.webhooks.handle(req.read_body(length), req.headers.get("X-Hub-Signature"), project_id)
    req.json(status, message)


def health(req: Request) -> None:
    """200 while the server answers and its database can be read. Says nothing else."""
    req.app.runs.ping()
    req.json(200, "ok")


def metrics(req: Request) -> None:
    """Run counts and queue state for monitoring, to whoever sends METRICS_TOKEN as a bearer token. Without that
    setting there is no such page; a wrong token is refused the same way whoever asks."""
    token = req.app.cfg.metrics_token
    if not token:
        return req.json(404, "not found")
    scheme, _, given = (req.headers.get("Authorization") or "").partition(" ")
    if scheme != "Bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
        return req.json(401, "unauthorized", [("WWW-Authenticate", "Bearer")])
    req.text(run_metrics.render(run_metrics.read(req.app.runs, req.app.queue, req.app.command_log)))


ROUTES = {
    ("POST", "/webhook"): Route(receive, anonymous=True, limit=WEBHOOK_LIMIT),
    ("GET", "/health"): Route(health, anonymous=True, limit=HEALTH_LIMIT),
    ("GET", "/metrics"): Route(metrics, anonymous=True, limit=METRICS_LIMIT),
}
