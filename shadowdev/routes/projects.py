"""Adding, editing and deleting projects, and joining and leaving them."""
import secrets

from ..models.project import Project
from ..models.release import rules_text
from ..models.tracker import is_jira, name_of
from ..services.errors import UserError
from ..services.projects import ProjectForm, RepoForm
from ..views.overview import needs_count
from ..views.project_editor import project_page
from .request import FormPost, Request, Route, form_action, id_text
from .settings import action

REPO_FIELDS = ("github", "name", "description", "release_prefix", "setup", "test", "reviewers")


def project_values(project: Project) -> dict:
    """What the editor shows for an existing project."""
    keys = project.jira_projects if is_jira(project.cloud_id) else map(name_of, project.jira_projects)
    return {"name": project.name, "jira_keys": ", ".join(sorted(keys)),
            "root_cause_field": project.root_cause_field or "", "start_statuses": ", ".join(project.start_statuses),
            "review_statuses": ", ".join(project.review_statuses), "slack_channel": project.slack_channel or "",
            "status_rules": rules_text(project.status_rules), "jira_options": "1",
            "uses_sprints": "on" if project.uses_sprints else "", "uses_fix_versions": "on" if project.uses_fix_versions else "",
            "fix_version_pick": project.fix_version_pick, "bug_types": ", ".join(project.bug_types),
            "task_types": ", ".join(project.task_types),
            "repos": [{"github": r.github, "name": r.name, "description": r.description,
                       "release_prefix": r.release_prefix, "setup": r.setup or "", "test": r.test or "",
                       "reviewers": ", ".join(r.reviewers)}
                      for r in project.repos]}


def show_editor(req: Request, user, csrf: str, project: Project | None, values: dict, error: str = "",
                status: int = 200) -> None:
    nonce = secrets.token_urlsafe(16)
    service = req.app.project_service
    secret = service.webhook_secret(user, project) if project else None
    statuses = service.jira_statuses(user, project.cloud_id if project else values.get("cloud_id", ""),
                                     values.get("jira_keys", ""))
    needs = needs_count(user, req.app.overview.of(user))
    req.html(project_page(req.app.cfg, user, values, project, secret, csrf, nonce, req.theme(), error, statuses, needs,
                          user.is_admin(req.app.cfg.admin_emails)),
             nonce, status=status)


def editor(req: Request) -> None:
    """GET /project (add) or /project?id=N (edit, for its owner)."""
    session = req.session()
    user = req.app.users.get(session[1]) if session else None
    if not user:
        return req.redirect("/")
    project = None
    if req.arg("id"):
        try:
            project = req.app.project_service.owned_project(user, id_text(req.arg("id")))
        except UserError:
            return req.redirect("/")
    show_editor(req, user, session[2], project, project_values(project) if project else {})


@form_action
def save(req: Request, post: FormPost) -> None:
    # One value per repo row for each field, in page order.
    columns = {f: post.lists.get(f"repo_{f}", []) for f in REPO_FIELDS}
    count = max(len(c) for c in columns.values())
    rows = [{f: columns[f][i] if i < len(columns[f]) else "" for f in REPO_FIELDS} for i in range(count)]
    form = ProjectForm(
        name=post.form.get("name", ""), cloud_id=post.form.get("cloud_id", ""), jira_keys=post.form.get("jira_keys", ""),
        github_account_id=id_text(post.form.get("github_account_id", "")), root_cause_field=post.form.get("root_cause_field", ""),
        start_statuses=post.form.get("start_statuses", ""), review_statuses=post.form.get("review_statuses", ""),
        slack_channel=post.form.get("slack_channel", ""), chat_webhook=post.form.get("chat_webhook", ""),
        chat_webhook_remove=post.form.get("chat_webhook_remove") == "on", status_rules=post.form.get("status_rules", ""),
        uses_sprints=post.form.get("uses_sprints") == "on", uses_fix_versions=post.form.get("uses_fix_versions") == "on",
        fix_version_pick=post.form.get("fix_version_pick", ""), bug_types=post.form.get("bug_types", ""),
        task_types=post.form.get("task_types", ""), repos=[RepoForm(**row) for row in rows])
    project_id = id_text(post.form.get("project_id", ""))
    try:
        req.app.project_service.save(post.user, form, project_id)
    except UserError as e:
        project = None
        if project_id:
            try:
                project = req.app.project_service.owned_project(post.user, project_id)
            except UserError:
                pass
        values = {**post.form, "repos": [r for r in rows if any(r.values())] or [{}]}
        return show_editor(req, post.user, post.csrf, project, values, error=str(e), status=400)
    req.redirect("/?ok=project")


def join(req: Request, post: FormPost) -> None:
    # Base branch fields are named base:<repo>; repo names contain no ":". Automation settings are
    # named set:<setting>, sent with the marker `settings` (an unticked checkbox sends nothing).
    bases = {name.removeprefix("base:"): value for name, value in post.form.items() if name.startswith("base:")}
    settings = ({name.removeprefix("set:"): value for name, value in post.form.items() if name.startswith("set:")}
                if "settings" in post.form else None)
    ids = {name: id_text(post.form.get(name, "")) for name in ("project_id", "jira_account_id", "github_account_id",
                                                                "claude_account_id")}
    req.app.project_service.join(post.user, ids["project_id"], ids["jira_account_id"], ids["github_account_id"],
                                 ids["claude_account_id"], post.form.get("mode", ""), bases, settings)


def statuses(req: Request) -> None:
    """GET /project/statuses?id=N: the Jira statuses of a project the developer can see, one per line,
    suggested in its automation settings."""
    session = req.session(renew=False)
    user = req.app.users.get(session[1]) if session else None
    try:
        names = req.app.project_service.project_statuses(user, id_text(req.arg("id"))) if user else None
    except UserError:
        names = None
    if names is None:
        return req.json(404, "not found")  # also a project on a site the developer can't reach
    req.text("\n".join(names))


TEST_MESSAGE_LIMIT = 6  # per client and minute: each sends a message out (the page allows three of each per project)

ROUTES = {
    ("GET", "/project"): Route(editor),
    ("GET", "/project/statuses"): Route(statuses),
    ("POST", "/project/save"): Route(save),
    ("POST", "/project/delete"): Route(action("project-deleted", lambda req, p: req.app.project_service.delete(
        p.user, id_text(p.form.get("project_id", ""))))),
    ("POST", "/project/join"): Route(action("joined", join)),
    ("POST", "/project/release"): Route(action("released", lambda req, p: req.app.releases.check_now(
        p.user, id_text(p.form.get("project_id", ""))))),
    ("POST", "/project/test-message"): Route(action("test-sent", lambda req, p: req.app.notification_tests.send(
        p.user, id_text(p.form.get("project_id", "")), p.form.get("way", ""))), limit=TEST_MESSAGE_LIMIT),
    ("POST", "/project/leave"): Route(action("left", lambda req, p: req.app.project_service.leave(
        p.user, id_text(p.form.get("project_id", ""))))),
}
