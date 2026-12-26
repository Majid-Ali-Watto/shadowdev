"""A developer running issues by hand, and stopping their runs."""

import secrets

from ..automation import rules
from ..automation.pipeline import MAX_GROUP
from ..clients.atlassian import AtlassianOAuth
from ..clients.rest import HTTPError
from ..clients.trackers import jira_client
from ..models.run import RETRYABLE
from ..models.user import User
from ..repositories.projects import ProjectRepository
from ..repositories.runs import KEPT_RUNS, RunRepository
from ..repositories.users import UserRepository
from .accounts import ID_RE, form_id
from .errors import UserError
from .projects import run_all
from .run_queue import RunQueue

MAX_DELAY_MINUTES = 240  # between issues run one after another


class RunService:
    def __init__(self, users: UserRepository, projects: ProjectRepository, oauth: AtlassianOAuth, queue: RunQueue,
                 runs: RunRepository):
        self.runs = runs
        self.users = users
        self.projects = projects
        self.oauth = oauth
        self.queue = queue

    def live(self, user_id: int, seen: dict[int, int]) -> list[dict]:
        """What the developer's working runs logged since the Live logs page last asked (RunQueue.live),
        each run with its issue key (or PR) and project."""
        found = []
        for run_id, total, lines in self.queue.live(user_id, seen):
            run = self.runs.get(user_id, run_id)
            if run:
                found.append({"id": run_id, "label": run["issue_key"], "project": run["project"], "total": total,
                              "lines": lines})
        return found

    def request(self, user: User, issue_keys: str, together: bool, project_id: str = "", note: str = "",
                repos: list[str] = (), one_message: bool = False, sequence: bool = False, delay_minutes: str = "",
                resume_from: int | None = None) -> None:
        """Queue one or more issues (`issue_keys`: separated by spaces, commas or semicolons, and
        ranges like MAR-1 to MAR-10): each on its own branch and PR (run in parallel), or all
        together on one branch with one PR per repo. Of a range, the issues that aren't the
        developer's to run (not assigned to them, not found, or of a type they don't automate) are
        skipped, and listed as one skipped run; a key typed by itself must be theirs. Each key's
        project is found among the developer's; `project_id` picks one when the same Jira key is in
        several of them (e.g. MAR at work and at home). `note`: the developer's own instructions,
        given to Claude with the issues. For issues run separately, lines starting "MAR-12:" go only
        to that issue's run; the lines before them go to every run. `repos`: the repos the runs
        may change, as "<project id>:<repo name>" (when the fix needs more, the developer is asked);
        all of a project's, or its only one, let Claude decide. `one_message`: issues run
        separately get one review request in Slack for all their PRs, per project, once the last
        has ended; else each run asks for its own. `sequence`: issues run separately run one after
        another, in the order given, each `delay_minutes` after the one before has ended; else in
        parallel. `resume_from`: the failed run whose saved analysis a single run (or the one group) starts from."""
        try:
            keys, ranged = rules.parse_keys(issue_keys)
        except ValueError as e:
            raise UserError(f"{e}.") from None
        if not keys:
            raise UserError("Enter one or more issue keys, like MAR-123, MAR-124, or a range, like MAR-1 to MAR-10.")
        note = "\n".join(note.split("\r\n")).strip()
        if len(note) > rules.MAX_NOTE_CHARS:
            raise UserError(f"The note is {len(note)} characters; keep it under {rules.MAX_NOTE_CHARS}.")
        general, parts = rules.split_note(note)
        unknown = [k for k in parts if k not in keys]
        if unknown:
            raise UserError(f"The note has a part for {', '.join(unknown)}, which is not among the issue keys.")
        try:
            delay = float(delay_minutes or 0) * 60
        except ValueError:
            delay = -1
        if not 0 <= delay <= MAX_DELAY_MINUTES * 60:
            raise UserError(f"The minutes between issues must be a number from 0 to {MAX_DELAY_MINUTES}.")
        if user.paused:
            raise UserError("Your automation is paused. Resume it to run issues.")
        mine = [p for p in self.projects.on_sites(list(user.sites)) if p.id in user.subscriptions]
        if project_id:
            mine = [p for p in mine if p.id == form_id(project_id)]
        if not mine:
            raise UserError("Join a project first.")
        projects = {}
        for key in keys:
            matches = [p for p in mine if p.handles(key)]
            if not matches:
                raise UserError(f"{key} is not in one of your projects.")
            if len(matches) > 1:
                raise UserError(f"{key} is in several of your projects ({', '.join(p.name for p in matches)}): "
                                "choose the project.")
            project = matches[0]
            if not user.actor(project.id):
                raise UserError(f"{project.name}: choose the code host and the AI account to run it with first.")
            projects[key] = project
        chosen = {}
        for project in {p.id: p for p in projects.values()}.values():
            names = [r.partition(":")[2] for r in repos if r.partition(":")[0] == str(project.id)]
            chosen[project.id] = rules.chosen_repos(project.repos, names)

        urgencies: dict[str, int] = {}  # by Jira priority, filled as each issue is checked

        def assigned_problem(key: str) -> str | None:
            project, sub = projects[key], user.subscriptions[projects[key].id]
            actor = user.actor(project.id)
            jira = jira_client(self.oauth, self.users, sub.jira_account_id, project.cloud_id)
            try:
                fields = jira.get_issue(key)["fields"]
            except HTTPError:
                return f"{key} was not found in Jira, or you cannot see it."
            if rules.assignee(fields) != actor.jira_account_id:
                return f"{key} is not assigned to you."
            urgencies[key] = rules.urgency(fields)
            if key in ranged and not rules.wanted(project.issue_kind(fields), actor.mode):
                return f"{key} is a {(fields.get('issuetype') or {}).get('name') or 'type'} you don't automate in {project.name}."
            return None

        found = dict(zip(keys, run_all([lambda k=k: assigned_problem(k) for k in keys]), strict=True))
        problems = [p for k, p in found.items() if p and k not in ranged]
        if problems:
            raise UserError(" ".join(problems))
        skipped = {k: p for k, p in found.items() if p}
        keys = [k for k in keys if k not in skipped]
        if not keys:
            raise UserError("None of those issues is yours to run: " + " ".join(skipped.values()))
        if together and len(keys) > MAX_GROUP:
            raise UserError(f"At most {MAX_GROUP} issues on one branch; {len(keys)} are yours in those. "
                            "Run them separately, or in smaller ranges.")
        if skipped:  # shown under Recent runs, so the developer sees which of the range were left out
            first = projects[next(iter(skipped))]
            run_id = self.runs.add(", ".join(skipped), user.id, first.id, first.name)
            self.runs.update(run_id, "skipped", "Not run, from the range: " + " ".join(skipped.values()))
        if together and len(keys) > 1:
            if len({p.id for p in projects.values()}) > 1:
                raise UserError("Issues fixed on one branch must all be in the same project.")
            refusal = self.queue.submit(projects[keys[0]], keys, user.id, note=note, repos=chosen[projects[keys[0]].id],
                                        urgency=max(urgencies.get(k, 2) for k in keys), resume_from=resume_from)
            if refusal:
                raise UserError(f"Not queued: {refusal}.")
            return
        # One review request per project, for the projects with several of these issues.
        several = {pid for pid in chosen if sum(1 for k in keys if projects[k].id == pid) > 1} if one_message else set()
        batches = {pid: secrets.randbits(53) for pid in several}
        notes = {k: "\n".join(filter(None, [general, parts.get(k)])) for k in keys}
        if sequence and len(keys) > 1:
            refusals = self.queue.submit_sequence(
                [(projects[k], [k], notes[k], chosen[projects[k].id], batches.get(projects[k].id), urgencies.get(k, 2))
                 for k in keys], user.id, delay)
        else:
            refusals = [self.queue.submit(projects[k], [k], user.id, note=notes[k], repos=chosen[projects[k].id],
                                          urgency=urgencies.get(k, 2), batch=batches.get(projects[k].id),
                                          resume_from=resume_from) for k in keys]
        refused = [f"{k}: {r}" for k, r in zip(keys, refusals, strict=True) if r]
        if refused:
            queued = len(keys) - len(refused)
            raise UserError(("Queued the others. " if queued else "") + "Not queued: " + "; ".join(refused) + ".")

    def retry(self, user: User, run_id: str, resume: bool = False) -> None:
        """Queue a failed or stopped run of the developer's again, as they ran it: the same issues, project,
        note and repos, checked again like any run (the issues must still be theirs). `resume`: starting from
        the analysis the run kept, when it kept one that still fits, so Claude does not analyse again."""
        run = self.runs.get(user.id, int(run_id)) if ID_RE.fullmatch(run_id) else None
        if not run or run["status"] not in RETRYABLE or "#" in run["issue_key"] or not run["project_id"]:
            raise UserError("Only a failed or stopped run of Jira issues can be retried, and only your own.")
        project_id = run["project_id"]
        project = self.projects.get(project_id)
        if not project:
            raise UserError("Its project was deleted.")
        # No repos kept: Claude decided, which is every repo of the project ticked (rules.chosen_repos).
        names = [name for name in run["repos"].split(",") if name] or [r.name for r in project.repos]
        repos = [f"{project_id}:{name}" for name in names]
        self.request(user, run["issue_key"], together=", " in run["issue_key"], project_id=str(project_id),
                     note=run["note"], repos=repos, resume_from=run["id"] if resume and run["plan"] else None)

    def delete(self, user: User, run_ids: list[str]) -> None:
        """Remove finished runs from the developer's Recent runs. Queued and running ones are not
        removed (stop them first); the tickets and PRs they made are not touched."""
        ids = list(dict.fromkeys(int(i) for i in run_ids if ID_RE.fullmatch(i)))[:KEPT_RUNS]
        if not ids:
            raise UserError("Select the runs to delete.")
        if not self.runs.delete_finished(user.id, ids):
            raise UserError("Those runs are still queued or running (stop them first), or are already gone.")

    def stop(self, user: User, run_id: str) -> None:
        """Stop one of the developer's queued or running runs. Its ticket is left as it was."""
        if not ID_RE.fullmatch(run_id) or not self.queue.stop_run(int(run_id), user.id):
            raise UserError("That run has already finished, or is not yours.")

    def stop_queued(self, user: User) -> None:
        """Stop all of the developer's queued runs; the ones in progress go on."""
        if not self.queue.stop_queued(user.id):
            raise UserError("None of your runs is queued.")
