"""Projects on the web page: any developer can add one for a Jira site they can reach; its owner
edits or deletes it; developers with access to its Jira site join it with the Jira, GitHub and
Claude accounts it should run with, and leave it.

Only the owner can edit a project, and only while their GitHub account can push to all its repos:
its setup/test commands run on every member's runs, so changing them needs the same access as
changing the repos' own code."""
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..automation import gitops
from ..clients.atlassian import AtlassianOAuth, JiraAccessLost
from ..clients.forges import forge
from ..clients.github import GitHub
from ..clients.messengers import messenger
from ..clients.refusals import REFUSALS
from ..clients.refusals import key as credential
from ..clients.rest import HTTPError
from ..clients.trackers import jira_client
from ..models import settings as automation
from ..models.chat import kind_of
from ..models.forge import host_of, name_of, parse_repo
from ..models.messenger import MEMBER_RE, SLACK, channel_of
from ..models.project import (
    BUG_TYPES,
    CUSTOM_FIELD_RE,
    FIX_VERSION_PICKS,
    ISSUE_TYPE_RE,
    JIRA_PROJECT_RE,
    PROJECT_NAME_RE,
    REPO_NAME_RE,
    TASK_TYPES,
    Project,
    Repo,
    default_repo_name,
)
from ..models.release import parse_rules
from ..models.settings import Settings
from ..models.tracker import is_jira, key_of
from ..models.user import MODES, Site, Subscription, User
from ..repositories.projects import ProjectRepository, Taken
from ..repositories.subscriptions import SoleMember
from ..repositories.users import UserRepository
from .accounts import form_id
from .errors import UserError
from .run_queue import RunQueue

MAX_REPOS = 10
MAX_KEYS = 20
MAX_COMMAND_CHARS = 4000
MAX_REVIEWERS = 5
MAX_LISTED_STATUSES = 40
MAX_ISSUE_TYPES = 10


@dataclass
class RepoForm:
    github: str = ""  # owner/name, or its URL
    name: str = ""
    description: str = ""
    release_prefix: str = ""
    setup: str = ""
    test: str = ""
    reviewers: str = ""  # Slack member IDs: "U012ABC, U034DEF"


@dataclass
class ProjectForm:
    name: str = ""
    cloud_id: str = ""
    jira_keys: str = ""  # "MAR, MARS"
    github_account_id: str = ""  # the owner's account the repos are checked with
    root_cause_field: str = ""
    start_statuses: str = ""  # "To Do, In Progress"
    review_statuses: str = ""
    slack_channel: str = ""  # channel ID
    chat_webhook: str = ""  # of Teams, Discord or Google Chat; empty: the one it has is kept
    chat_webhook_remove: bool = False
    status_rules: str = ""  # one per line: "Ready for Release -> Done: fix version, parent"; empty: none
    uses_sprints: bool = True
    uses_fix_versions: bool = True
    fix_version_pick: str = "next"
    bug_types: str = ""  # "Bug, Defect"; empty: Bug
    task_types: str = ""  # "Task, Story"; empty: Task, Story, Sub-task
    repos: list[RepoForm] = field(default_factory=list)


# What a project on another tracker gets when its owner gives no statuses: the first of these it has, else its first one. An
# issue that was never moved to a status of its own for review is never taken for one sent back.
STARTED = ("In Progress", "Active", "Doing", "Committed")
IN_REVIEW = ("In Review", "Review", "Resolved", *STARTED)
AZURE_TYPES = ("User Story", "Product Backlog Item", "Issue")  # work item types beside Jira's names


def first_known(known: list[str], wanted: tuple[str, ...]) -> str:
    names = {k.lower(): k for k in known}
    return next((names[w.lower()] for w in wanted if w.lower() in names), known[0] if known else "Open")


def project_keys(text: str, site: Site) -> list[str]:
    """The keys (models/tracker.key_of) of another tracker's projects, typed by name; a name no key can stand for is ""."""
    path = site.url.partition("//")[2].partition("/")[2].lower() + "/"
    return [key_of(n[len(path):] if n.lower().startswith(path) else n) or "" for n in split_list(text)]


def split_list(text: str) -> list[str]:
    return list(dict.fromkeys(s.strip() for s in text.replace(";", ",").split(",") if s.strip()))


def statuses(text: str, default: tuple[str, ...], what: str) -> tuple[str, ...]:
    names = split_list(text) or list(default)
    if len(names) > 8 or any(len(n) > 60 for n in names):
        raise UserError(f"{what}: at most 8 Jira status names, separated by commas.")
    return tuple(names)


def issue_types(text: str, default: tuple[str, ...], what: str) -> tuple[str, ...]:
    names = split_list(text) or list(default)
    if len(names) > MAX_ISSUE_TYPES or not all(ISSUE_TYPE_RE.match(n) for n in names):
        raise UserError(f"{what}: at most {MAX_ISSUE_TYPES} Jira issue type names, separated by commas.")
    return tuple(names)


def unknown_statuses(known: list[str], typed: list[tuple[str, tuple[str, ...]]], keys: list[str]) -> list[str]:
    """A line for each field (what, status names) naming the statuses no workflow of the Jira projects
    has, then the ones they do have; none: all are known."""
    lower = {k.lower() for k in known}
    lines = []
    for what, names in typed:
        missing = [n for n in dict.fromkeys(names) if n.lower() not in lower]
        if missing:
            lines.append(f"{what}: {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} not a status of "
                         f"{', '.join(keys)}.")
    if lines:
        lines.append(f"Their statuses: {', '.join(known[:MAX_LISTED_STATUSES]) or 'none'}"
                     + (", …" if len(known) > MAX_LISTED_STATUSES else "") + ".")
    return lines


def member_finder(user: User):
    """For slack_members: who a Mattermost username or a Teams work address is, asked as the developer; None in Slack, whose
    people are given by their IDs."""
    find = getattr(messenger(user.slack), "member", None) if user.slack and user.slack.host != SLACK else None

    def found(name: str) -> str | None:
        try:
            return find(name)
        except HTTPError:
            return None
    return found if find else None


# What Slack IDs and the names of other chats look like: a name goes into an address of the chat's API.
CHAT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}(?:@[A-Za-z0-9.-]{1,190})?")


def slack_members(text: str, what: str, find=None) -> tuple[str, ...]:
    """Slack member IDs as typed or pasted: U012ABC, <@U012ABC>, <@U012ABC|name> or @U012ABC, in any
    case, separated by spaces or commas; or the names `find` knows (member_finder). The error names what is not one."""
    typed = text.replace(",", " ").replace(";", " ").split()
    found = {}
    for m in typed:
        name = m.strip("<@>").split("|")[0]
        if find and not MEMBER_RE.fullmatch(name):  # an ID, in capitals, is one it found before
            found[m] = (find(name) if CHAT_NAME_RE.fullmatch(name) else None) or ""
        else:
            found[m] = name.upper()
    members = tuple(dict.fromkeys(found.values()))
    wrong = [m for m in typed if not MEMBER_RE.fullmatch(found[m])]
    if wrong or len(members) > MAX_REVIEWERS:
        problem = (f"{', '.join(repr(m) for m in wrong[:5])} {'is' if len(wrong) == 1 else 'are'} not a member ID"
                   if wrong else f"{len(members)} people; at most {MAX_REVIEWERS}")
        if find:
            raise UserError(f"{what}: {problem}. Give up to {MAX_REVIEWERS} people of your chat: @username in Mattermost, their work "
                            "address in Teams.")
        raise UserError(f"{what}: {problem}. Give up to {MAX_REVIEWERS} Slack member IDs like U012ABC3DE (in Slack: "
                        "a person's profile → ⋮ → Copy member ID), not names.")
    return members


def run_all(checks: list):
    """Run the checks (functions) at once: each asks GitHub or Jira over the network."""
    if not checks:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(checks))) as pool:
        return list(pool.map(lambda check: check(), checks))


class ProjectService:
    def __init__(self, users: UserRepository, projects: ProjectRepository, oauth: AtlassianOAuth, queue: RunQueue):
        self.users = users
        self.projects = projects
        self.oauth = oauth
        self.queue = queue

    def visible(self, user: User) -> list[Project]:
        """Projects on the Jira sites the developer can reach."""
        return self.projects.on_sites(list(user.sites))

    def visible_project(self, user: User, project_id: str | int) -> Project:
        project = self.projects.get(project_id if isinstance(project_id, int) else form_id(project_id) or 0)
        if not project or project.cloud_id not in user.sites:
            raise UserError("No such project, or it is on a Jira site you can't reach.")
        return project

    def owned_project(self, user: User, project_id: str) -> Project:
        project = self.visible_project(user, project_id)
        if project.owner_id != user.id:
            raise UserError("Only the project's owner can change it.")
        return project

    def _jira_for(self, user: User, cloud_id: str, jira_account_id: int | None = None):
        account = next((a for a in user.jira_accounts if a.can_reach(cloud_id)
                        and (jira_account_id is None or a.id == jira_account_id)), None)
        if not account:
            raise UserError("Choose one of your Jira accounts on the project's Jira site.")
        return account, jira_client(self.oauth, self.users, account.id, cloud_id)

    def save(self, user: User, form: ProjectForm, project_id: str = "") -> int:
        """Create a project (owned by the developer, who joins it), or update one they own.
        Returns its ID."""
        existing = self.owned_project(user, project_id) if project_id else None
        cloud_id = existing.cloud_id if existing else form.cloud_id
        site = user.sites.get(cloud_id)
        if not site:
            raise UserError("Choose one of your Jira sites.")
        name = " ".join(form.name.split())
        if not PROJECT_NAME_RE.match(name):
            raise UserError("Name the project: letters, digits, spaces, - _ and ., up to 60 characters.")
        jira_site = is_jira(cloud_id)
        keys = [k.upper() for k in split_list(form.jira_keys)] if jira_site else project_keys(form.jira_keys, site)
        if not keys or len(keys) > MAX_KEYS or not all(JIRA_PROJECT_RE.match(k) for k in keys):
            if not jira_site:
                raise UserError(f"Give the names of the repos (or teams, or projects) of {site.name} whose issues it handles, like "
                                "market-fe, web: letters, digits, - _ . and spaces.")
            raise UserError("Jira projects: the keys of the Jira projects whose issues it handles, like MAR, MARS.")
        root_cause = form.root_cause_field.strip() or None
        if root_cause and not CUSTOM_FIELD_RE.match(root_cause):
            raise UserError("Root cause field: a Jira custom field ID like customfield_10201, or empty.")
        start = statuses(form.start_statuses, Project.start_statuses, "Start statuses")
        review = statuses(form.review_statuses, Project.review_statuses, "Review statuses")
        try:
            status_rules = parse_rules(form.status_rules)
        except ValueError as e:
            raise UserError(f"Status rules: {e}.") from None
        bug_types = issue_types(form.bug_types, BUG_TYPES, "Bug issue types")
        task_types = issue_types(form.task_types, TASK_TYPES, "Task issue types")
        if {t.lower() for t in bug_types} & {t.lower() for t in task_types}:
            raise UserError("An issue type is either worked on as a bug or as a task, not both.")
        fix_version_pick = form.fix_version_pick or "next"
        if fix_version_pick not in FIX_VERSION_PICKS:
            raise UserError("Choose which fix version bugs get.")
        channel = channel_of(form.slack_channel)
        if form.slack_channel.strip() and not channel:
            raise UserError("Slack channel: the channel's ID like C012ABC3DE (in Slack: the channel's details, at the "
                            "bottom; in Mattermost: View Info), a Teams channel's link, or empty.")
        find = member_finder(user)
        webhook = "".join(form.chat_webhook.split())
        if webhook and not kind_of(webhook):
            raise UserError("Chat webhook: the https address of an incoming webhook of Microsoft Teams (Workflows), Discord or "
                            "Google Chat, or empty.")
        REFUSALS.forgive(credential(webhook))
        if not webhook and existing and not form.chat_webhook_remove:
            webhook = existing.chat_webhook
        github_account = user.github(form_id(form.github_account_id))
        if not github_account:
            raise UserError("Choose your code host account that can push to the repos.")
        rows = [r for r in form.repos if r.github.strip() or r.test.strip()]
        if not rows or len(rows) > MAX_REPOS:
            raise UserError(f"Add the project's repos: 1 to {MAX_REPOS}.")
        repos = []
        for row in rows:
            owner_repo = parse_repo(row.github)
            if not owner_repo:
                raise UserError(f"Repo {row.github.strip()!r}: give the repo as its URL (or owner/name on GitHub), on a code "
                                "host this server knows.")
            if host_of(owner_repo) != github_account.host:
                raise UserError(f"{owner_repo} is on {name_of(host_of(owner_repo))}, and {github_account.label} is a "
                                f"{github_account.where} account. A project's repos are all on one host, that of the "
                                "account they are checked with.")
            repo_name = row.name.strip().lower() or default_repo_name(owner_repo)
            if not REPO_NAME_RE.match(repo_name):
                raise UserError(f"{owner_repo}: folder name {repo_name!r}: lowercase letters, digits, - and _.")
            prefix = row.release_prefix.strip() or "release/"
            if not gitops.valid_branch_name(prefix + "1"):
                raise UserError(f"{owner_repo}: {prefix!r} is not a usable branch prefix.")
            setup, test = row.setup.strip() or None, row.test.strip() or None
            if len(setup or "") > MAX_COMMAND_CHARS or len(test or "") > MAX_COMMAND_CHARS:
                raise UserError(f"{owner_repo}: commands are limited to {MAX_COMMAND_CHARS} characters.")
            repos.append(Repo(repo_name, owner_repo, " ".join(row.description.split()), prefix, setup, test,
                              slack_members(row.reviewers, f"{owner_repo}: reviewers", find)))
        if len({r.name for r in repos}) != len(repos) or len({r.github for r in repos}) != len(repos):
            raise UserError("Each repo, and its folder name, can be in the project only once.")
        for key in keys:
            other = self.projects.for_issue(cloud_id, f"{key}-1")
            if other and (not existing or other.id != existing.id):
                raise UserError(f"Jira project {key} is already handled by the project {other.name} on {site.name}.")

        jira_account, jira = self._jira_for(user, cloud_id)
        github = forge(github_account.host, github_account.token)
        results = run_all([lambda k=k: self._jira_statuses(jira, k, site.name) for k in keys]
                          + [lambda r=r: self._push_problem(github, github_account.login, r.github) for r in repos])
        found, pushes = results[:len(keys)], results[len(keys):]
        problems = [p for p, _ in found if p] + [p for p in pushes if p]
        if not problems and not jira_site:
            known = list(dict.fromkeys(n for _, names in found for n in names))
            start = start if form.start_statuses.strip() else (first_known(known, STARTED),)
            review = review if form.review_statuses.strip() else (first_known(known, IN_REVIEW),)
            task_types = task_types if form.task_types.strip() else (*TASK_TYPES, *AZURE_TYPES)
        if not problems:
            # Status rules are checked only as typed: the defaults matter only to members who switch the moves on.
            rule_statuses = tuple(s for r in status_rules for s in (r.from_status, r.to_status))
            problems = unknown_statuses(list(dict.fromkeys(n for _, names in found for n in names)),
                                        [("Start statuses", start), ("Review statuses", review)]
                                        + ([("Status rules", rule_statuses)] if form.status_rules.strip() else []), keys)
        if problems:
            raise UserError("Not saved:\n" + "\n".join(problems))
        # A repo without a description gets GitHub's, which tells Claude what lives there.
        infos = run_all([lambda r=r: github.repo(r.github) for r in repos if not r.description])
        described = iter(infos)
        repos = [r if r.description else Repo(r.name, r.github, (next(described) or {}).get("description")
                                              or f"The {r.github.rsplit('/', 1)[-1]} repository", r.release_prefix,
                                              r.setup, r.test, r.reviewers) for r in repos]
        if not jira_site:  # fields and sprints of Jira's own
            root_cause, status_rules, form.uses_sprints, form.uses_fix_versions = None, (), False, False
        project = Project(existing.id if existing else 0, name, existing.owner_id if existing else user.id, cloud_id,
                          site.url, frozenset(keys), root_cause, tuple(repos), start, review, channel, status_rules,
                          form.uses_sprints, form.uses_fix_versions, fix_version_pick, bug_types, task_types, webhook)
        try:
            pid = self.projects.save(project)
        except Taken as e:
            raise UserError(f"There is already a project named {name} on {site.name}." if e.what == "name"
                            else "One of these Jira projects is already handled by another project.") from None
        if not existing:
            claude = user.claude_accounts[0].id if len(user.claude_accounts) == 1 else None
            self.users.subscriptions.subscribe(user.id, Subscription(pid, jira_account.id, github_account.id, claude, "bugs", {}))
        self.users.record(user.id, "Edited a project" if existing else "Added a project", name)
        return pid

    @staticmethod
    def _jira_statuses(jira, key: str, site: str) -> tuple[str | None, list[str]]:
        """(problem, the Jira project's status names)."""
        try:
            return None, jira.project_statuses(key)
        except HTTPError:
            return f"Your account cannot see project {key} on {site}.", []

    def project_statuses(self, user: User, project_id: str) -> list[str]:
        """The statuses of a visible project's Jira projects, read with the developer's Jira account in
        it (else any of theirs on its site), suggested in its automation settings."""
        project = self.visible_project(user, project_id)
        sub = user.subscriptions.get(project.id)
        return self.jira_statuses(user, project.cloud_id, ", ".join(sorted(project.jira_projects)),
                                  sub.jira_account_id if sub else None)

    def jira_statuses(self, user: User, cloud_id: str, jira_keys: str, jira_account_id: int | None = None) -> list[str]:
        """The statuses of these Jira projects (as typed, e.g. "MAR, MARS") on the site, suggested by the
        project editor and the automation settings. Best effort: what can't be read is left out."""
        if cloud_id not in user.sites:
            return []
        typed = split_list(jira_keys) if is_jira(cloud_id) else project_keys(jira_keys, user.sites[cloud_id])
        keys = [k for k in (k.upper() for k in typed) if JIRA_PROJECT_RE.match(k)][:MAX_KEYS]
        try:
            jira = self._jira_for(user, cloud_id, jira_account_id)[1]
        except UserError:
            return []

        def names(key: str) -> list[str]:
            try:
                return jira.project_statuses(key)
            except (HTTPError, JiraAccessLost):
                return []
        return sorted({n for found in run_all([lambda k=k: names(k) for k in keys]) for n in found}, key=str.lower)

    @staticmethod
    def _push_problem(github: GitHub, login: str, owner_repo: str) -> str | None:
        return None if github.can_push(owner_repo) else f"{name_of(host_of(owner_repo))} account {login} cannot push to {owner_repo}."

    def delete(self, user: User, project_id: str) -> None:
        project = self.owned_project(user, project_id)
        self.queue.stop_runs(project_ids={project.id})
        self.projects.delete(project.id)
        self.users.record(user.id, "Deleted a project", project.name)

    def webhook_secret(self, user: User, project: Project) -> str | None:
        """Shown to the owner, who sets up the Jira webhook."""
        return self.projects.webhook_secret(project.id) if project.owner_id == user.id and is_jira(project.cloud_id) else None

    def join(self, user: User, project_id: str, jira_account_id: str, github_account_id: str, claude_account_id: str,
             mode: str, base_branches: dict[str, str], settings: dict[str, str] | None = None) -> None:
        """Join, or change how the developer runs in, a project. `base_branches`: repo name ->
        branch they typed; empty means the latest release branch, else the default branch.
        `settings`: the automation switches as sent by the form (see models.settings.from_form);
        None keeps the ones the developer has (or the defaults, when joining)."""
        project = self.visible_project(user, project_id)
        jira_account, jira = self._jira_for(user, project.cloud_id, form_id(jira_account_id))
        github_account = user.github(form_id(github_account_id))
        claude_account = user.claude(form_id(claude_account_id))
        if not github_account or not claude_account:
            raise UserError("Choose the code host and the AI account to work on this project with.")
        if github_account.host != project.host:
            raise UserError(f"The repos of {project.name} are on {name_of(project.host)}: choose an account there.")
        if mode not in MODES:
            raise UserError("Choose what to automate.")
        if settings is None:
            chosen = user.subscriptions[project.id].settings if project.id in user.subscriptions else Settings()
        else:
            try:
                chosen = automation.from_form(settings, tuple(r.name for r in project.repos))
            except ValueError as e:
                raise UserError(f"Not saved: {e}.") from None
        bases = {}
        for repo in project.repos:
            branch = base_branches.get(repo.name, "").strip()
            if branch:
                if not gitops.valid_branch_name(branch):
                    raise UserError(f"{repo.name}: {branch!r} is not a branch name.")
                bases[repo.name] = branch
        github, token = forge(github_account.host, github_account.token), github_account.token
        site = user.sites[project.cloud_id].name

        def branch_problem(repo: Repo) -> str | None:
            branch = bases.get(repo.name)
            if branch and not gitops.remote_branch_exists(repo.github, token, branch):
                return f"{repo.name}: branch {branch!r} does not exist on {repo.github}."
            return None

        def approval_problem() -> str | None:
            """The branches approved without a review are ones that exist: a typo would never match."""
            if not (chosen.approve_from or chosen.approve_into):
                return None
            existing = {b for r in project.repos for b in gitops.remote_branches(r.github, token)}
            missing = automation.missing_branches(chosen, existing)
            return (f"Approve without review: no branch of {', '.join(r.github for r in project.repos)} matches "
                    f"{', '.join(missing)}.") if missing else None

        keys = sorted(project.jira_projects)
        results = run_all([lambda k=k: self._jira_statuses(jira, k, site) for k in keys]
                          + [lambda r=r: self._push_problem(github, github_account.login, r.github) for r in project.repos]
                          + [lambda r=r: branch_problem(r) for r in project.repos] + [approval_problem])
        found, others = results[:len(keys)], results[len(keys):]
        problems = [p for p, _ in found if p] + [p for p in others if p]
        # Start by itself only in these statuses: checked once changed (from the default, or from what was
        # saved), as the default lists statuses many workflows lack, and an issue in a status no workflow
        # has would never start.
        saved = user.subscriptions[project.id].settings if project.id in user.subscriptions else Settings()
        if not problems and chosen.auto_statuses not in (Settings.auto_statuses, saved.auto_statuses):
            problems = unknown_statuses(list(dict.fromkeys(n for _, names in found for n in names)),
                                        [("In one of these statuses", tuple(split_list(chosen.auto_statuses)))], keys)
        if problems:
            raise UserError("Not saved:\n" + "\n".join(problems))
        self.users.subscriptions.subscribe(user.id, Subscription(project.id, jira_account.id, github_account.id,
                                                                 claude_account.id, mode, bases, chosen))
        self.queue.limits_changed()  # its runs at the same time or priority may have changed
        self.users.record(user.id, "Saved the settings of a project", project.name)

    def leave(self, user: User, project_id: str) -> None:
        """Leave a project. Its owner hands it on, in the same step, to its longest-standing other
        member, who is told; an owner with nobody else in it is refused, and deletes it instead: a
        former member must not keep the right to change what the others' runs execute."""
        project = self.visible_project(user, project_id)
        try:
            heir = self.users.subscriptions.leave(user.id, project.id)
        except SoleMember:
            raise UserError(f"You are the only member of {project.name}, so you can't leave it: delete the "
                            "project instead.") from None
        self.queue.stop_runs(user.id, {project.id})
        self.users.record(user.id, "Left a project", project.name)
        if heir:
            self.users.record(heir, "Became the owner of a project", project.name)
