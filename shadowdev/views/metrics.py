"""The Metrics tab, for the admins (ShadowDev's ADMIN_EMAILS): the numbers monitoring reads from GET /metrics,
across every developer's kept runs. Counts only, like /metrics."""
import time

from ..models.metrics import Metrics
from .components import esc
from .layout import page_head
from .overview import ago


def _tile(name: str, value: str, detail: str) -> str:
    return f'<div class="tile"><div class="k">{name}</div><div class="v">{value}</div><div class="s">{detail}</div></div>'


def _duration(seconds: float) -> str:
    hours, minutes = divmod(int(seconds) // 60, 60)
    return f"{hours}h {minutes:02d}m"


def metrics_panel(found: Metrics, scraped: bool) -> str:
    """`scraped`: monitoring can read /metrics (METRICS_TOKEN is set)."""
    now = found.read_at or time.time()
    last = ago(found.last_update, now) if found.last_update else "no runs yet"
    tiles = ('<div class="tiles">'
             + _tile("Working now", str(found.working), f"{found.waiting} waiting")
             + _tile("Kept runs", str(found.runs), f"last change {last}")
             + _tile("Cost of kept runs", f"${found.cost:,.2f}", "API price")
             + _tile("Time worked", _duration(found.seconds), "kept runs")
             + "</div>")
    rows = "".join(
        f'<tr><td><span class="badge {esc(status)}">{esc(status)}</span></td><td class="num">{n}</td>'
        f'<td class="num">${cost:,.2f}</td><td class="num">{_duration(seconds)}</td></tr>'
        for status, (n, cost, seconds) in sorted(found.by_status.items()))
    table = (f'<div class="table scroll"><table><thead><tr><th scope="col">Status</th><th scope="col" class="num">Runs</th>'
             f'<th scope="col" class="num">Cost</th><th scope="col" class="num">Time worked</th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div>' if rows else '<p class="muted">No runs are kept yet.</p>')
    commands = "".join(
        f'<tr><td>{esc(kind)}</td><td><span class="badge {esc(status)}">{esc(status)}</span></td><td class="num">{n}</td></tr>'
        for (kind, status), n in sorted(found.commands.items()))
    commands_table = ('<div class="table scroll"><table><thead><tr><th scope="col">Kind</th><th scope="col">Status</th>'
                      f'<th scope="col" class="num">Commands</th></tr></thead><tbody>{commands}</tbody></table></div>' if commands
                      else '<p class="muted">No Slack commands are kept yet.</p>')
    reads = ("Monitoring reads the same numbers from <code>GET /metrics</code>." if scraped
             else "Set <code>METRICS_TOKEN</code> in <code>.env</code> to let monitoring read them from <code>GET /metrics</code>.")
    return (page_head("Metrics", (), "", "Every developer's kept runs together: each one's latest 200 finished runs and all "
                      "active ones. Counts only, no names, projects or issues. " + reads)
            + tiles + '<section class="card" aria-label="Runs by status"><div class="card-head"><h3>Runs by status</h3>'
            '<a class="button secondary small" href="/?tab=metrics">Refresh</a></div>' + table + "</section>"
            + '<section class="card" aria-label="Slack commands"><div class="card-head"><h3>Slack commands</h3></div>'
            + commands_table + "</section>")
