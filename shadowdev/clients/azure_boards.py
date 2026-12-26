"""Azure Boards as an issue tracker. A work item's key is its project's and its number: SHOP-123."""
import html
import re
from urllib.parse import quote, urlencode

from ..models.tracker import Query, name_of
from .azure import AZURE, Azure
from .rest import HTTPError
from .tracker import LINK_RE, MENTION_RE, TrackerClient, fields, plain, since, split

COMMENTS = "7.1-preview.4"  # the comments' API is still a preview
DONE = ("Completed", "Removed")  # categories of its states
DONE_NAMES = "'Closed', 'Done', 'Completed', 'Removed', 'Resolved'"  # a search knows states only by name
FIELDS = ("System.Title", "System.State", "System.WorkItemType", "System.AssignedTo", "System.CreatedBy", "System.ChangedDate",
          "System.TeamProject", "Microsoft.VSTS.Common.Priority")
PRIORITIES = {1: "Highest", 2: "High", 3: "Medium", 4: "Low"}


def as_html(text: str, mention) -> str:
    """Jira's markup, as far as a run writes it, as HTML."""
    rows = []
    for line in text.split("\n"):
        safe = LINK_RE.sub(r'<a href="\2">\1</a>', html.escape(line, quote=False).replace('"', "&quot;"))
        safe = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<b>\1</b>", safe)
        if line.startswith("||"):
            rows.append("<b>" + " · ".join(safe.strip("|").split("||")) + "</b>")
        else:
            rows.append(" · ".join(safe.strip("|").split("|")) if line.startswith("|") else re.sub(r"^# ", "- ", safe))
    return MENTION_RE.sub(lambda m: mention(m[1]), "<br>".join(rows))


class AzureBoards(TrackerClient):
    def _call(self, method: str, path: str, body=None, version: str = "7.1", headers: dict | None = None):
        client = Azure(self._access_token(), AZURE, bearer=True, credential=self._credential)
        return client._request(method, f"/{quote(self.site.path)}{path}", body, version, headers) or {}

    def _who(self) -> dict:
        me = Azure(self._access_token(), AZURE, bearer=True, credential=self._credential).identity(quote(self.site.path))
        return {"id": me["id"], "login": me["uniqueName"], "name": me["displayName"], "email": me["uniqueName"]}

    def is_member(self) -> bool:
        """Whether the organization takes the account. Who can have one is up to the app's own tenant (clients/oauth.py)."""
        try:
            return bool(self._me()) and "value" in self._call("GET", "/_apis/projects?$top=1&stateFilter=wellFormed")
        except HTTPError as e:
            if e.status in (401, 403, 404):
                return False
            raise

    def _mentioned(self, account: str) -> str:
        own = self.site.account_id("")
        user_id = account.removeprefix(own)
        return f'<a href="#" data-vss-mention="version:2.0,{html.escape(user_id)}">@you</a>' if account.startswith(own) else ""

    def _item(self, key: str) -> dict:
        project, number = split(key)
        found = self._call("GET", f"/_apis/wit/workitems/{number}?$expand=all")
        if str((found.get("fields") or {}).get("System.TeamProject")).lower() != project:
            raise HTTPError(f"Azure Boards: no work item {number} in {project}", 404)
        return found

    def _states(self, project: str, kind: str) -> list[dict]:
        return self._call("GET", f"/{quote(project)}/_apis/wit/workitemtypes/{quote(kind)}/states").get("value") or []

    def _shape(self, key: str, item: dict, done: bool = False, comments=(), attachments=()) -> dict:
        f = item["fields"]
        who = lambda name: self._account((f.get(name) or {}).get("id"), (f.get(name) or {}).get("displayName"))
        text = plain("\n".join(filter(None, (f.get("System.Description"), f.get("Microsoft.VSTS.TCM.ReproSteps"),
                                             f.get("Microsoft.VSTS.Common.AcceptanceCriteria")))))
        return fields(key, title=f.get("System.Title") or "", text=text, kind=f["System.WorkItemType"], status=f["System.State"], done=done,
                      assignee=who("System.AssignedTo"), reporter=who("System.CreatedBy"), updated=f.get("System.ChangedDate"),
                      priority=PRIORITIES.get(f.get("Microsoft.VSTS.Common.Priority"), ""), comments=comments, attachments=attachments)

    def get_issue(self, key: str) -> dict:
        project, number = split(key)
        item = self._item(key)
        f = item["fields"]
        done = any(s["name"] == f["System.State"] and s.get("category") in DONE for s in self._states(project, f["System.WorkItemType"]))
        said = self._call("GET", f"/{quote(project)}/_apis/wit/workItems/{number}/comments?$top=100&order=desc", version=COMMENTS)
        comments = [(self._account((c.get("createdBy") or {}).get("id"), (c.get("createdBy") or {}).get("displayName")),
                     plain(c.get("text") or "")) for c in reversed(said.get("comments") or [])]
        files = [((r.get("attributes") or {}).get("name") or "", r["url"], self._headers()) for r in item.get("relations") or []
                 if r.get("rel") == "AttachedFile" and str(r.get("url")).startswith(f"https://{AZURE}/")]
        return self._shape(key, item, done, comments, self._attached(files))

    def project_statuses(self, project_key: str) -> list[str]:
        types = self._call("GET", f"/{quote(name_of(project_key))}/_apis/wit/workitemtypes").get("value") or []
        return list(dict.fromkeys(s["name"] for t in types if not t.get("isDisabled") for s in t.get("states") or []))

    def transitions(self, key: str) -> list[dict]:
        """Every state of its type: a rule of the process may still refuse one."""
        states = self._states(split(key)[0], self._item(key)["fields"]["System.WorkItemType"])
        return [{"id": s["name"], "name": s["name"], "to": {"name": s["name"]}} for s in states]

    def transition(self, key: str, transition_id: str) -> None:
        self._call("PATCH", f"/_apis/wit/workitems/{self._item(key)['id']}",
                   [{"op": "add", "path": "/fields/System.State", "value": transition_id}],
                   headers={"Content-Type": "application/json-patch+json"})

    def comment(self, key: str, text: str) -> None:
        project, number = split(key)
        self._call("POST", f"/{quote(project)}/_apis/wit/workItems/{number}/comments", {"text": as_html(text, self._mentioned)}, COMMENTS)

    def search(self, query: Query, fields: list[str], limit: int = 200) -> list[dict]:
        """Project names and words hold no quote (models/tracker.name_of, services/slack_commands.py)."""
        keys = {name_of(p): p for p in query.projects}
        where = [f"[System.TeamProject] IN ({', '.join(repr(n) for n in keys)})"]
        if query.mine:
            where += ["[System.AssignedTo] = @Me", f"[System.State] NOT IN ({DONE_NAMES})"]
        if query.minutes:
            where.append(f"[System.ChangedDate] >= '{since(query.minutes)}'")
        where += [f"[System.Title] CONTAINS '{word}'" for word in re.findall(r"[\w.-]+", query.words)]
        wiql = f"SELECT [System.Id] FROM WorkItems WHERE {' AND '.join(where)} ORDER BY [System.ChangedDate] DESC"  # noqa: S608 (see above)
        found = self._call("POST", "/_apis/wit/wiql?" + urlencode({"$top": min(limit, 200), "timePrecision": "true"}), {"query": wiql})
        ids = [w["id"] for w in found.get("workItems") or []]
        items = self._call("POST", "/_apis/wit/workitemsbatch", {"ids": ids, "fields": FIELDS}).get("value") if ids else []
        return [self._shape(f"{keys[str(i['fields']['System.TeamProject']).lower()]}-{i['id']}", i) for i in items or []]
