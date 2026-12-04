"""The Slack commands tab: the messages the developer wrote to themselves in Slack for ShadowDev, and what became of each."""
import time

from .components import esc
from .layout import page_head


def commands_panel(rows: list[dict]) -> str:
    """`rows`: CommandLog.recent, the developer's own. What they wrote and what was answered is shown as text."""
    items = "".join(
        f'<li class="command"><div class="command-head"><span class="badge {esc(r["status"])}">{esc(r["status"])}</span> '
        f'<strong>{esc(r["kind"])}</strong>'
        f'<time class="muted" datetime="{time.strftime("%Y-%m-%dT%H:%M", time.localtime(r["at"]))}">'
        f'{time.strftime("%d %b %H:%M", time.localtime(r["at"]))}</time></div>'
        f'<div class="command-text">{esc(r["text"]) or "<span class=muted>(nothing after the name)</span>"}</div>'
        + (f'<div class="muted">{esc(r["reply"])}</div>' if r["reply"] else "") + "</li>" for r in rows)
    empty = ('<li class="muted">Nothing yet. Turn on Slack commands under Settings, then write '
             '<code>shadowdev work on MAR-10</code> to yourself in Slack.</li>')
    return (page_head("Slack commands", (), "", "What you asked ShadowDev in your own Slack conversation, and how each "
                      "ended. Work and review requests also show under Recent runs once they start. The latest "
                      "ones are kept.")
            + '<section class="card" aria-label="Slack commands"><div class="card-head"><h3>Your messages</h3>'
            '<a class="button secondary small" href="/?tab=commands">Refresh</a></div>'
            f'<ul class="items">{items or empty}</ul></section>')
