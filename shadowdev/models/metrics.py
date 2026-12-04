"""What the server's metrics hold, read by GET /metrics (monitoring) and by the Metrics tab (the admins). Built by
services/metrics.py. Counts only: nothing of what a run was about, and no developer, project or issue."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Metrics:
    by_status: dict[str, tuple[int, float, float]]  # kept runs: status -> (how many, their cost, their seconds)
    last_update: float  # when a run last changed; 0 without runs
    working: int  # runs a worker is on now
    waiting: int  # queued, or waiting for their turn or a Claude usage limit
    read_at: float  # when these were read
    commands: dict[tuple[str, str], int] = field(default_factory=dict)  # kept Slack commands: (kind, status) -> how many

    @property
    def runs(self) -> int:
        return sum(n for n, _, _ in self.by_status.values())

    @property
    def cost(self) -> float:
        return sum(c for _, c, _ in self.by_status.values())

    @property
    def seconds(self) -> float:
        return sum(s for _, _, s in self.by_status.values())
