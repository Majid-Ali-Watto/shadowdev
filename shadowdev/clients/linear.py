"""Linear as an issue tracker, through its GraphQL API."""
import re

from ..models.tracker import Query
from .refusals import guarded
from .rest import HTTPError, request_json
from .tracker import BUG_RE, TrackerClient, fields, since

API = "https://api.linear.app/graphql"
FILE_RE = re.compile(r"\[([^\]\n]{1,200})\]\((https://uploads\.linear\.app/[^)\s]+)\)")
DONE = ("completed", "canceled", "duplicate")  # types of its workflow states
ISSUE = ("id identifier title description priorityLabel updatedAt assignee { id displayName } creator { id displayName } "
         "state { name type } labels { nodes { name } }")


class Linear(TrackerClient):
    def _headers(self) -> dict:
        return {"Authorization": self._token}  # a personal API key goes as it is

    def _ask(self, query: str, **variables) -> dict:
        def call() -> dict:
            answer = request_json("POST", API, self._headers(), {"query": query, "variables": variables}, "Linear") or {}
            if answer.get("errors"):
                first = answer["errors"][0]
                code = str((first.get("extensions") or {}).get("code") or "")
                raise HTTPError(f"Linear: {first.get('message')}", 401 if code == "AUTHENTICATION_ERROR" else
                                404 if "not found" in str(first.get("message")).lower() else 400)
            return answer.get("data") or {}
        return guarded(self._credential, "Linear", call)

    def _who(self) -> dict:
        me = self._ask("{ viewer { id name displayName email organization { urlKey } } }")["viewer"]
        return {"id": me["id"], "login": me["displayName"], "name": me["name"], "email": me["email"], "site": me["organization"]["urlKey"]}

    def is_member(self) -> bool:
        return self._me()["site"].lower() == self.site.path.lower()

    def _shape(self, i: dict, comments=(), attachments=()) -> dict:
        who = lambda u: self._account((u or {}).get("id"), (u or {}).get("displayName"))
        labels = [n["name"] for n in (i.get("labels") or {}).get("nodes") or []]
        return fields(i["identifier"], title=i["title"], text=i.get("description"), status=i["state"]["name"],
                      kind="Bug" if any(BUG_RE.search(n) for n in labels) else "Task", done=i["state"]["type"] in DONE,
                      assignee=who(i.get("assignee")), reporter=who(i.get("creator")), updated=i.get("updatedAt"),
                      priority=i.get("priorityLabel") or "", attachments=attachments,
                      comments=[(who(c.get("user")), c.get("body") or "") for c in comments])

    def _issue(self, key: str, more: str = "") -> dict:
        found = self._ask(f"query($id: String!) {{ issue(id: $id) {{ {ISSUE} {more} }} }}", id=key).get("issue")
        if not found or found["identifier"] != key:  # an issue moved to another team answers to its old key too
            raise HTTPError(f"Linear: no issue {key}", 404)
        return found

    def get_issue(self, key: str) -> dict:
        found = self._issue(key, "comments(first: 100) { nodes { body createdAt user { id displayName } } }")
        comments = sorted(found["comments"]["nodes"], key=lambda c: c["createdAt"])
        text = "\n".join([found.get("description") or "", *(c.get("body") or "" for c in comments)])
        return self._shape(found, comments, self._attached([(n, u, self._headers()) for n, u in dict.fromkeys(FILE_RE.findall(text))]))

    def _states(self, project_key: str) -> list[dict]:
        teams = self._ask("query($key: String!) { teams(filter: { key: { eq: $key } }) { nodes { states { nodes "
                          "{ id name position } } } } }", key=project_key)["teams"]["nodes"]
        if not teams:
            raise HTTPError(f"Linear: no team {project_key}", 404)
        return sorted(teams[0]["states"]["nodes"], key=lambda s: s["position"])

    def project_statuses(self, project_key: str) -> list[str]:
        return [s["name"] for s in self._states(project_key)]

    def transitions(self, key: str) -> list[dict]:
        """Any status of the team: Linear has no rules for moving."""
        return [{"id": s["id"], "name": s["name"], "to": {"name": s["name"]}} for s in self._states(key.rpartition("-")[0])]

    def transition(self, key: str, transition_id: str) -> None:
        self._ask("mutation($id: String!, $state: String!) { issueUpdate(id: $id, input: { stateId: $state }) { success } }",
                  id=self._issue(key)["id"], state=transition_id)

    def comment(self, key: str, text: str) -> None:
        self._ask("mutation($id: String!, $body: String!) { commentCreate(input: { issueId: $id, body: $body }) { success } }",
                  id=self._issue(key)["id"], body=self._markdown(text))

    def search(self, query: Query, fields: list[str], limit: int = 200) -> list[dict]:
        wanted: dict = {"team": {"key": {"in": list(query.projects)}}}
        if query.mine:
            wanted |= {"assignee": {"isMe": {"eq": True}}, "state": {"type": {"nin": list(DONE)}}}
        if query.minutes:
            wanted["updatedAt"] = {"gte": since(query.minutes)}
        if query.words:
            wanted["title"] = {"containsIgnoreCase": query.words}
        found = self._ask("query($f: IssueFilter, $n: Int) { issues(filter: $f, first: $n, orderBy: updatedAt) "
                          f"{{ nodes {{ {ISSUE} }} }} }}", f=wanted, n=min(limit, 100))
        return [self._shape(i) for i in found["issues"]["nodes"]]
