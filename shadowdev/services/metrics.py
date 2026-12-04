"""The server's metrics: how many runs there are by status, what the kept ones cost and took, what the workers
are doing, and when a run last changed. Monitoring reads them from GET /metrics (Prometheus text format), the
admins on the Metrics tab. Counts only: nothing of what a run was about, and no developer, project or issue."""
import time

from ..models.metrics import Metrics
from ..repositories.command_log import CommandLog
from ..repositories.runs import RunRepository
from .run_queue import RunQueue


def read(runs: RunRepository, queue: RunQueue, commands: CommandLog) -> Metrics:
    """The runs are those still kept (RunRepository.KEPT_RUNS per developer), so they are gauges: the oldest
    finished runs go as new ones come."""
    by_status, last = runs.statistics()
    working, waiting = queue.load()
    return Metrics(by_status, last, working, waiting, time.time(), commands.statistics())


def render(found: Metrics) -> str:
    """`found` as Prometheus reads it."""
    by_status, last, working, waiting = found.by_status, found.last_update, found.working, found.waiting
    lines = []

    def metric(name: str, help_text: str, samples: list[tuple[str, float]]) -> None:
        lines.extend([f"# HELP shadowdev_{name} {help_text}", f"# TYPE shadowdev_{name} gauge"])
        lines.extend(f"shadowdev_{name}{labels} {value:.12g}" for labels, value in samples)

    metric("up", "1 while the server answers.", [("", 1)])
    metric("runs", "Kept runs, by status.", [(f'{{status="{s}"}}', n) for s, (n, _, _) in sorted(by_status.items())])
    metric("runs_working", "Runs a worker is on now.", [("", working)])
    metric("runs_waiting", "Runs queued, or waiting for their turn or a Claude usage limit.", [("", waiting)])
    metric("runs_cost_dollars", "What the kept runs cost, as Claude counts it, by status.",
           [(f'{{status="{s}"}}', cost) for s, (_, cost, _) in sorted(by_status.items())])
    metric("runs_seconds", "How long the kept runs worked, by status.",
           [(f'{{status="{s}"}}', seconds) for s, (_, _, seconds) in sorted(by_status.items())])
    metric("slack_commands", "Kept Slack commands (messages to oneself), by kind and status.",
           [(f'{{kind="{k}",status="{s}"}}', n) for (k, s), n in sorted(found.commands.items())])
    metric("last_run_update_timestamp_seconds", "When a run last changed (0: no runs yet).", [("", last)])
    metric("scrape_timestamp_seconds", "When these metrics were read.", [("", found.read_at)])
    return "\n".join(lines) + "\n"
