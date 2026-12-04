"""The Activity tab: what the developer did (sign-ins, changes to their accounts, settings and projects), searchable."""
import time

from ..models.activity import ACTIVITY_PAGE, PERIODS, TYPES, ActivityPage
from ..models.run import MAX_SEARCH
from .components import esc, options
from .runs import FILTER_ICON, SEARCH_ICON


def activity_panel(activity: ActivityPage) -> str:
    """`activity`: UserRepository.activity. A change the developer did not make shows here."""
    f = activity.filter
    filtered = bool(f.text or f.kind or f.period)
    first = (f.page - 1) * ACTIVITY_PAGE + 1
    found = (f"{first}–{first + len(activity.rows) - 1} of {activity.total} {'entry' if activity.total == 1 else 'entries'}" if activity.total
             else "No entries match" if filtered else "")
    items = "".join(
        f'<li><span>{esc(action)}{f" <span class=muted>{esc(detail)}</span>" if detail else ""}</span>'
        f'<time class="muted" datetime="{time.strftime("%Y-%m-%dT%H:%M", time.localtime(at))}">'
        f'{time.strftime("%d %b %H:%M", time.localtime(at))}</time></li>' for at, action, detail in activity.rows)
    empty = "No entries match this search and these filters." if filtered else "Nothing yet."
    return f"""<section class="card">
  <div class="card-head"><h3>Recent activity</h3>{_pager(activity)}</div>
  <p class="muted">Sign-ins and changes to your accounts, settings and projects. Something here you did not do?
    Remove the tokens you saved, and revoke them where they were made.</p>
  {_filters(activity)}{_chips(activity)}
  {f'<div class="results-bar"><p class="summary muted">{found}</p></div>' if found else ""}
  <ul class="items">{items or f'<li class="muted">{empty}</li>'}</ul>
</section>"""


def _filters(activity: ActivityPage) -> str:
    """The search box and, in a popup, the filters: a plain GET form of the page, sent on Search and Apply."""
    f = activity.filter
    count = sum(1 for v in (f.kind, f.period) if v)
    return f"""<form method="get" action="/" id="activity-filter" class="filters" role="search">
    <input type="hidden" name="tab" value="activity">
    <div class="search-box">{SEARCH_ICON}<input type="search" name="aq" value="{esc(f.text)}" maxlength="{MAX_SEARCH}"
      placeholder="Search what was done" aria-label="Search activity" spellcheck="false" autocomplete="off"></div>
    <details class="filter-menu">
      <summary class="button secondary">{FILTER_ICON}Filters<span class="count"{"" if count else " hidden"}>{count}</span></summary>
      <div class="filter-panel" role="group" aria-label="Filters">
        <label>Type <select name="atype">{options([(k, label) for k, (label, _) in TYPES.items()], f.kind, "Any type")}</select></label>
        <label>When <select name="aperiod">{options([(k, label) for k, (label, _) in PERIODS.items()], f.period, "Any time")}</select></label>
        <div class="panel-actions">
          <a class="button secondary" href="/?{esc(f.query(kind="", period="", page=1))}" data-nav>Clear</a>
          <button>Apply</button>
        </div>
      </div>
    </details>
    <button class="secondary">Search</button>
  </form>"""


def _chips(activity: ActivityPage) -> str:
    """The filters in use, each a link that removes it."""
    f = activity.filter
    used = [(what, value, field) for what, value, field in (
        ("Type", TYPES[f.kind][0] if f.kind else "", "kind"), ("When", PERIODS[f.period][0] if f.period else "", "period"))
        if value]
    return ('<div class="chips">' + "".join(
        f'<a class="chip" href="/?{esc(f.query(**{field: "", "page": 1}))}" data-nav '
        f'aria-label="Remove filter {esc(what)}: {esc(value)}"><span class="muted">{esc(what)}:</span> {esc(value)}'
        '<span class="x" aria-hidden="true">×</span></a>' for what, value, field in used) + "</div>") if used else ""


def _pager(activity: ActivityPage) -> str:
    if activity.pages == 1:
        return ""
    f = activity.filter

    def link(to: int, text: str, rel: str) -> str:
        if not 1 <= to <= activity.pages:
            return f'<span class="button secondary small" aria-disabled="true">{text}</span>'
        return f'<a class="button secondary small" href="/?{esc(f.query(page=to))}" rel="{rel}" data-nav>{text}</a>'
    return (f'<nav class="pager" aria-label="Pages of activity">{link(f.page - 1, "Previous", "prev")}'
            f'<span class="muted">Page {f.page} of {activity.pages}</span>{link(f.page + 1, "Next", "next")}</nav>')
