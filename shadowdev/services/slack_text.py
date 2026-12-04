"""A reply to the developer as a Slack message: plain text made readable by code, not by asking Claude for more.
Pure text work: no I/O."""
import re

from ..clients.slack import escape, link, link_issues
from ..models.project import Project

KEY_RE = re.compile(r"(?<![A-Za-z0-9_|/-])[A-Z][A-Z0-9_]+-[0-9]+(?![0-9>])")
PR_RE = re.compile(r"(?<![\w/.|-])([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)#([0-9]{1,9})\b")
PR_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/pull/([0-9]{1,9})\b")


def pretty(text: str, projects: list[Project]) -> str:
    """`text` escaped, so nothing in it can mention or link anyone; list lines as bullets; markdown bold and headings as
    Slack's bold; every issue key of the developer's projects a link to the issue, and every PR (owner/name#12, or its
    URL) of their repos a link to the PR. Only those are linked: a key or PR of anything else stays text."""
    text = escape(text.strip())
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+(.+?)[ \t]*$", r"*\1*", text)
    text = re.sub(r"(?m)^[ \t]*[-*•][ \t]+", "• ", text)
    for key in dict.fromkeys(KEY_RE.findall(text)):
        project = next((p for p in projects if p.handles(key)), None)
        if project:
            text = link_issues(text, project.site_url, [key])
    repos = {r.github.lower(): r.github for p in projects for r in p.repos}

    def pull(match: re.Match) -> str:
        github = repos.get(match.group(1).lower())
        if not github:
            return match.group(0)
        return link(f"https://github.com/{github}/pull/{match.group(2)}", f"{github}#{match.group(2)}")
    return PR_RE.sub(pull, PR_URL_RE.sub(pull, text))
