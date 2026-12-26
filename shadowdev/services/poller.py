"""Polling Jira for new assignments, for machines Jira's webhooks can't reach (a laptop), for the
developers who turned it on (Limits.jira_polling). Every Limits.jira_poll_minutes, for each project
such a developer joined, it asks Jira, as the Jira account of that subscription, for the project's unresolved issues assigned to that
account and updated since the last poll, and queues the ones of a type the developer automates.
Like a webhook, a repeat is harmless: an issue already queued, running or handled is skipped."""
import logging
import math
import random
import threading
import time
from datetime import datetime

from ..automation import rules
from ..clients.atlassian import AtlassianOAuth, JiraAccessLost
from ..clients.rest import HTTPError
from ..clients.trackers import jira_client
from ..models.project import Project
from ..models.tracker import Query, is_jira
from ..models.user import User
from ..repositories.projects import ProjectRepository
from ..repositories.users import UserRepository
from .run_queue import RunQueue

log = logging.getLogger("shadowdev")

OVERLAP_MINUTES = 2  # each poll looks a little further back than the last one, so nothing slips between
MAX_ISSUES = 200  # per project and poll
TICK_SECONDS = 60  # how often it looks for developers' projects due a poll


def _updated(fields: dict) -> float:
    """When Jira last changed the issue; 0 when it does not say."""
    try:
        return datetime.strptime(str(fields.get("updated")), "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
    except ValueError:
        return 0


class Poller:
    def __init__(self, users: UserRepository, projects: ProjectRepository, oauth: AtlassianOAuth, queue: RunQueue):
        self.users = users
        self.projects = projects
        self.oauth = oauth
        self.queue = queue

    def start(self) -> None:
        threading.Thread(target=self.run_forever, daemon=True, name="poller").start()

    def run_forever(self) -> None:
        while True:
            try:
                self.poll()
            except Exception:
                log.exception("polling Jira failed; trying again in a minute")
            time.sleep(TICK_SECONDS + random.uniform(0, 10))

    def poll(self, now: float | None = None) -> int:
        """Poll the projects of every active developer who polls, that are due by their interval.
        Returns how many issues were queued. Developers who don't poll are not even loaded."""
        now = now or time.time()
        queued, on_others = 0, self.users.on_other_trackers()
        for user_id, (paused, limits) in self.users.timings().items():
            # Other trackers have no webhook here, so a developer with an account of one is always polled for those.
            if paused or not (limits.jira_polling or user_id in on_others):
                continue
            polled = self.users.subscriptions.polled(user_id).values()
            if not any(not at or now - at >= limits.jira_poll_minutes * 60 for at in polled):
                continue  # none of their projects is due: they are not even loaded
            user = self.users.loadable(user_id)
            if not user:
                continue
            for project in self.projects.on_sites(list(user.sites)):
                actor = user.actor(project.id)
                polls = limits.jira_polling or not is_jira(project.cloud_id)
                if actor and polls and actor.settings.auto_start and not user.lost_account(project.id):
                    try:
                        queued += self._poll_project(user, project, now)
                    except (HTTPError, JiraAccessLost) as e:  # e.g. revoked Jira access: the other projects still run
                        log.warning("polling %s for %s failed: %s", project.name, user.display_name, e)
                    except Exception:
                        log.exception("polling %s for %s failed; the other projects still run", project.name, user.display_name)
        return queued

    def _poll_project(self, user: User, project: Project, now: float) -> int:
        actor = user.actor(project.id)
        last, interval = self.users.subscriptions.polled_at(user.id, project.id), user.limits.jira_poll_minutes
        if last and now - last < interval * 60:
            return 0
        # A project never polled before: the issues updated in the last interval (whole minutes, for the JQL).
        minutes = math.ceil(interval) if not last else int((now - last) / 60) + OVERLAP_MINUTES
        keys = ", ".join(sorted(project.jira_projects))  # validated: letters, digits and _
        # Starting a sprint changes none of its issues: with an active sprint required, its issues
        # are asked for too, and those not updated since the last poll start only if never run before.
        sprint = " OR sprint in openSprints()" if actor.settings.auto_sprint and project.uses_sprints else ""
        jql = Query(f'project in ({keys}) AND assignee = currentUser() AND statusCategory != Done '
                    f'AND (updated >= "-{minutes}m"{sprint}) ORDER BY updated ASC',
                    sorted(project.jira_projects), mine=True, minutes=minutes)
        jira = jira_client(self.oauth, self.users, user.subscriptions[project.id].jira_account_id, project.cloud_id)
        issues = jira.search(jql, ["*navigable"], MAX_ISSUES)  # its sprint field's ID differs per site
        if len(issues) == MAX_ISSUES:
            log.warning("polling %s for %s: more than %d issues match; the most recently updated are left out", project.name,
                        user.display_name, MAX_ISSUES)
        queued = 0
        for issue in issues:
            key, fields = issue.get("key") or "", issue.get("fields") or {}
            if not (rules.ISSUE_KEY_RE.match(key) and project.handles(key) and rules.assignee(fields) == actor.jira_account_id
                    and rules.wanted(project.issue_kind(fields), actor.mode)):
                continue
            problem = actor.settings.start_problem(fields, project.uses_sprints)
            if problem:
                log.info("%s: not started by itself for %s: %s", key, user.display_name, problem)
                continue
            if self.queue.submit(project, [key], user.id, automatic=True, urgency=rules.urgency(fields),
                                 never_run=_updated(fields) < now - minutes * 60) is None:
                log.info("%s: queued for %s by polling", key, project.name)
                queued += 1
        log.info("polled Jira for %s in %s: %d issue(s) found, %d started", user.display_name, project.name,
                 len(issues), queued)
        self.users.subscriptions.mark_polled(user.id, project.id, now)
        return queued
