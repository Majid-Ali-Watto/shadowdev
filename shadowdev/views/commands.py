"""The Slack commands tab: the messages the developer wrote to themselves in Slack for ShadowDev, and what became of each."""
import time

from ..models.command import KINDS, STATUSES, CommandPage
from ..models.run import MAX_SEARCH, PAGE_SIZE
from .components import esc, options, plural
from .layout import page_head
from .runs import FILTER_ICON, SEARCH_ICON


def commands_panel(commands: CommandPage) -> str:
    """`commands`: CommandLog.search, the developer's own. What they wrote and what was answered is shown as text."""
    return (page_head("Slack commands", (), "", "What you asked ShadowDev in your own Slack conversation, and how each "
                      "ended. Work and review requests also show under Recent runs once they start. The latest "
                      "ones are kept.")
            + '<section class="card" aria-label="Slack commands"><div class="card-head"><h3>Your messages</h3>'
            f'<a class="button secondary small" href="/?{esc(commands.filter.query())}" data-nav>Refresh</a></div>'
            f'{_filters(commands)}{_chips(commands)}{_results(commands)}</section>')


def _filters(commands: CommandPage) -> str:
    """The search box and, in a popup, the filters: a plain GET form of the page, sent on Search and Apply."""
    f = commands.filter
    count = sum(1 for v in (f.status, f.kind) if v)
    return f"""<form method="get" action="/" id="command-filter" class="filters" role="search">
    <input type="hidden" name="tab" value="commands">
    <div class="search-box">{SEARCH_ICON}<input type="search" name="cq" value="{esc(f.text)}" maxlength="{MAX_SEARCH}"
      placeholder="Search what you wrote and the answers" aria-label="Search Slack commands" spellcheck="false" autocomplete="off"></div>
    <details class="filter-menu">
      <summary class="button secondary">{FILTER_ICON}Filters<span class="count"{"" if count else " hidden"}>{count}</span></summary>
      <div class="filter-panel" role="group" aria-label="Filters">
        <label>Status <select name="cstatus">{options(list(STATUSES.items()), f.status, "Any status")}</select></label>
        <label>Type <select name="ckind">{options(list(KINDS.items()), f.kind, "Any type")}</select></label>
        <div class="panel-actions">
          <a class="button secondary" href="/?{esc(f.query(status="", kind="", page=1))}" data-nav>Clear</a>
          <button>Apply</button>
        </div>
      </div>
    </details>
    <button class="secondary">Search</button>
  </form>"""


def _chips(commands: CommandPage) -> str:
    """The filters in use, each a link that removes it."""
    f = commands.filter
    used = [(what, value, field) for what, value, field in (
        ("Status", STATUSES.get(f.status, ""), "status"), ("Type", KINDS.get(f.kind, ""), "kind")) if value]
    return ('<div class="chips">' + "".join(
        f'<a class="chip" href="/?{esc(f.query(**{field: "", "page": 1}))}" data-nav '
        f'aria-label="Remove filter {esc(what)}: {esc(value)}"><span class="muted">{esc(what)}:</span> {esc(value)}'
        '<span class="x" aria-hidden="true">×</span></a>' for what, value, field in used) + "</div>") if used else ""


def _results(commands: CommandPage) -> str:
    f = commands.filter
    filtered = bool(f.text or f.status or f.kind)
    first = (f.page - 1) * PAGE_SIZE + 1
    found = (f"{first}–{first + len(commands.rows) - 1} of {plural(commands.total, 'command')}" if commands.total
             else "No commands match" if filtered else "No commands")
    items = "".join(
        f'<li class="command"><div class="command-head"><span class="badge {esc(r["status"])}">{esc(r["status"])}</span> '
        f'<strong>{esc(r["kind"])}</strong>'
        f'<time class="muted" datetime="{time.strftime("%Y-%m-%dT%H:%M", time.localtime(r["at"]))}">'
        f'{time.strftime("%d %b %H:%M", time.localtime(r["at"]))}</time></div>'
        f'<div class="command-text">{esc(r["text"]) or "<span class=muted>(nothing after the name)</span>"}</div>'
        + (f'<div class="muted">{esc(r["reply"])}</div>' if r["reply"] else "") + "</li>" for r in commands.rows)
    empty = ('<li class="muted">No commands match this search and these filters.</li>' if filtered else
             '<li class="muted">Nothing yet. Turn on Slack commands under Settings, then write '
             '<code>shadowdev work on MAR-10</code> to yourself in Slack.</li>')
    return (f'<div class="results-bar"><p class="summary muted">{found}</p>{_pager(commands)}</div>'
            f'<ul class="items">{items or empty}</ul>')


def _pager(commands: CommandPage) -> str:
    if commands.pages == 1:
        return ""
    f = commands.filter

    def link(to: int, text: str, rel: str) -> str:
        if not 1 <= to <= commands.pages:
            return f'<span class="button secondary small" aria-disabled="true">{text}</span>'
        return f'<a class="button secondary small" href="/?{esc(f.query(page=to))}" rel="{rel}" data-nav>{text}</a>'
    return (f'<nav class="pager" aria-label="Pages of commands">{link(f.page - 1, "Previous", "prev")}'
            f'<span class="muted">Page {f.page} of {commands.pages}</span>{link(f.page + 1, "Next", "next")}</nav>')
