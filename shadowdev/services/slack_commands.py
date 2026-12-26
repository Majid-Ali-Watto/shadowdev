"""Messages the developer writes to themselves in Slack (their own direct message conversation), for those who
turned it on (Limits.slack_commands). A message that starts with the trigger word (ShadowDev, any capitals) is for
the assistant. The exact forms "shadowdev work on MAR-10, use the existing helper" and "shadowdev review <PR link>"
are done as they stand; anything else, in any words, is understood by Claude (automation/assistant.py): a loose
request to work on issues or review PRs, or a question, answered from the issues, PRs and runs the message names and
the developer's own recent runs and PRs. Read by polling, every Limits.slack_poll_minutes. Only messages the
developer wrote themselves count: nobody else can write in that conversation. Each is answered in its thread.
Which issues and PRs are acted on is read from the message itself, never from what Claude says."""
import logging
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..automation import assistant, rules
from ..clients.atlassian import JiraAccessLost
from ..clients.forges import forge
from ..clients.github import GitHub
from ..clients.messengers import messenger
from ..clients.rest import HTTPError
from ..clients.slack import escape
from ..clients.trackers import jira_client
from ..config import Config
from ..models.forge import prs_in
from ..models.overview import pr_state
from ..models.tracker import Query
from ..models.user import SlackAccount, User
from ..repositories.command_log import CommandLog
from ..repositories.projects import ProjectRepository
from ..repositories.reviews import ReviewRepository
from ..repositories.runs import RunRepository
from ..repositories.users import UserRepository
from .code_facts import read_code
from .errors import UserError
from .projects import run_all
from .runs import RunService
from .slack_text import pretty

log = logging.getLogger("shadowdev")

TICK_SECONDS = 15  # how often it looks for developers whose Slack is due
RECENT_MESSAGES = 30  # of the conversation, read each time (and the threads of those that ShadowDev answered)
MAX_PRS = 10  # reviews one message may ask for
MAX_COMMANDS = 10  # answered per reading of a conversation; the rest on the next
MAX_PARALLEL = 4  # developers whose conversations are read at once
MAX_FACT_ISSUES = 3  # issues and PRs a question is answered from, of those it names
MAX_ASSIGNED = 25  # of the developer's unfinished issues a question shows
MAX_FACT_ROWS = 8  # of the developer's own latest runs, and of their PRs in review
MAX_CODE_REPOS = 3  # repos one question reads files of
TOTAL_CODE_CHARS = 14000  # of files, shared by those repos
MAX_MOVES = 10  # issues one message may move
MAX_HITS = 5  # of each kind a search shows, per project or repo
MAX_SEARCH_LINES = 20
MAX_OWN_PRS = 15  # of their open PRs on GitHub
FACT_CHARS = 1500  # of an issue's description or a PR's text
COMMENT_CHARS = 300
MAX_REPLY_CHARS = 300  # of anything but an answer to a question: short, the reason is on the page
FAILED = "Couldn't work that out. Try again, or: work on MAR-10 / review <PR link>."
# Said at once, as it is, to every message that is for it, before anything is done, so the developer knows it arrived.
# It is in their own conversation with themselves, so it may name ShadowDev (nothing others see does).
ACK = "🕵️ ShadowDeving... ⚡"
# The trigger word, with any capitals, after at most two words of greeting.
TRIGGER_RE = re.compile(r"^\s*(?:(?:hey|hi|hello|ok|okay|yo|so|please|pls)\b[\s,.!:-]*){0,2}@?shadow[\s_-]?dev\b"
                        r"[\s,:;.!?-]*(.*)\Z", re.IGNORECASE | re.DOTALL)
WORK_RE = re.compile(r"(?:please\s+)?(?:work(?:\s+on)?|run|fix|start|handle|do)\b\s*(.*)\Z", re.IGNORECASE | re.DOTALL)
MOVE_RE = re.compile(r"(?:please\s+)?(?:move|transition)\b(.*)\Z", re.IGNORECASE | re.DOTALL)
STATUS_RE = re.compile(r"(?:to|into|as|=>)\s+(\S.*)\Z", re.IGNORECASE | re.DOTALL)
REVIEW_RE = re.compile(r"(?:please\s+)?(?:re-?review|review|approve)\b(.*)\Z", re.IGNORECASE | re.DOTALL)
SHORT_PR_RE = re.compile(r"(?<![\w/.-])((?:[A-Za-z0-9_.-]{1,100}/){1,10}[A-Za-z0-9_.-]{1,100})#([0-9]{1,9})\b")  # owner/name#12
PR_WORDS_RE = re.compile(r"\b(?:prs?|pulls?|pull requests?|merge[sd]?|open(?:ed)?|review(?:s|ed)?|approved|drafts?)\b", re.IGNORECASE)
KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]+-[0-9]+")
ISSUE_WORDS_RE = re.compile(r"\b(?:tickets?|issues?|tasks?|bugs?|assigned|assignee|to-?do|in progress|in review|backlog)\b",
                            re.IGNORECASE)
BARE_NUMBER_RE = re.compile(r"(?<![\w#/.-])([0-9]{3,6})(?![\w.-])")  # 2207: an issue number written without its project
JOINERS = ("to", "and", "&", "..", "-", "–", "—")  # between the keys of a list or a range
# What ShadowDev itself says in a thread of the conversation, as the developer (acknowledgements, answers, and the
# reviews' "Reviewing PR 12", automation/review.py): not read as the developer asking again.
OWN_STARTS = ("Reviewing ", "Approved ", "Reviewed ", "Comments added on ")
HELP = "Ask about your issues, PRs or runs, or: work on MAR-10 / move MAR-10 to Done / review <PR link>."


@dataclass(frozen=True)
class Command:
    kind: str  # "work", "review", "move", or "other" (anything else after the trigger)
    keys: str = ""  # work: the issue keys as typed ("MAR-1 to MAR-3, MAR-7")
    note: str = ""  # work: the rest of the message, for Claude with the issues; move: the status
    prs: tuple[tuple[str, int], ...] = ()  # review: (owner/name, number) of each PR
    text: str = field(default="", compare=False)  # everything after the trigger, as written


def split_keys(text: str) -> tuple[str, str]:
    """The issue keys at the start of `text` (separated by spaces, commas, "and", or as a range: MAR-1 to MAR-3,
    MAR-1 to 3) on its first line, and what follows them, as a note: the lines after the first are all note."""
    line, _, more = text.partition("\n")
    last, previous = 0, ""
    for word in re.finditer(r"\S+", line):
        bare = word.group().rstrip(",;:").lower()
        if KEY_RE.fullmatch(bare) or (bare.isdigit() and previous in ("to", "..")):
            last = word.end()
        elif not (bare in JOINERS and last):
            break
        previous = bare
    note = "\n".join(part for part in (line[last:].strip().lstrip(":-–—,.").strip(), more.strip()) if part)
    return line[:last].strip().rstrip(",;:"), note


@dataclass(frozen=True)
class Message:
    ts: str  # its timestamp
    thread: str  # the thread it is answered in: the message that started it (its own timestamp when it starts one)
    command: Command
    earlier: tuple[str, ...] = ()  # what the developer wrote before it in that thread


def parse(text: str, follow_up: bool = False) -> Command | None:
    """What a message asks for, or None when it is not addressed with the trigger word. `follow_up`: it is a reply
    in a thread ShadowDev answered in, where the developer needs no trigger word."""
    found = TRIGGER_RE.match(text)
    if not found and not follow_up:
        return None
    rest = (found.group(1) if found else text).strip()
    if not rest and not found:
        return None
    if work := WORK_RE.match(rest):
        keys, note = split_keys(work.group(1))
        return Command("work", keys, note, text=rest)
    if move := MOVE_RE.match(rest):
        keys, after = split_keys(move.group(1))
        if (status := STATUS_RE.match(after.strip())) and keys:
            return Command("move", keys, status.group(1).strip(), text=rest)
    if review := REVIEW_RE.match(rest):
        body = review.group(1)
        prs = [(github, int(number)) for github, number in prs_in(body) + SHORT_PR_RE.findall(body)]
        return Command("review", prs=tuple(dict.fromkeys(prs)), text=rest)
    return Command("other", text=rest)


class SlackCommands:
    def __init__(self, cfg: Config, users: UserRepository, projects: ProjectRepository,
                 reviews: ReviewRepository, runs: RunRepository, run_service: RunService, history: CommandLog):
        self.cfg, self.users, self.projects = cfg, users, projects
        self.reviews, self.runs, self.run_service, self.history = reviews, runs, run_service, history
        self._polled: dict[int, float] = {}  # developer -> when their conversation was last read
        self._channels: dict[int, str] = {}  # chat account -> its conversation with itself
        self._failing: set[int] = set()  # chat accounts that failed last time: said once, not every minute

    def start(self) -> None:
        self.history.interrupted()
        threading.Thread(target=self.run_forever, daemon=True, name="slack-commands").start()

    def run_forever(self) -> None:
        while True:
            time.sleep(TICK_SECONDS + random.uniform(0, 3))
            try:
                self.poll()
            except Exception:
                log.exception("reading Slack commands failed; trying again shortly")

    def poll(self, now: float | None = None) -> int:
        """Read the conversation of every active developer who turned commands on and whose interval has passed
        (the developers at once, up to MAX_PARALLEL: a question takes Claude a while). Returns how many messages
        were answered."""
        now = now or time.time()
        due = [uid for uid, (paused, limits) in self.users.timings().items()
               if not paused and limits.slack_commands and now - self._polled.get(uid, 0) >= limits.slack_poll_minutes * 60]
        for uid in due:
            self._polled[uid] = now
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL, thread_name_prefix="slack-commands") as pool:
            return sum(pool.map(lambda uid: self._poll_user(uid, now), due))

    def _poll_user(self, uid: int, now: float) -> int:
        user = self.users.loadable(uid)
        # A token Slack kept refusing is not sent again.
        return sum(self._poll_account(user, account, now) for account in (user.slacks if user else ()) if not account.lost)

    def _poll_account(self, user: User, account: SlackAccount, now: float) -> int:
        try:
            answered = self._read(user, account, now)
            self._failing.discard(account.id)
            return answered
        except HTTPError as e:  # e.g. a token without the im scopes: said once
            if account.id not in self._failing:
                log.warning("reading the Slack commands of %s failed (a token saved before this needs the scopes "
                            "im:history and im:write): %s", user.display_name, e)
            self._failing.add(account.id)
            self._channels.pop(account.id, None)
        except Exception:
            log.exception("reading the Slack commands of %s failed", user.display_name)
        return 0

    def _read(self, user: User, account: SlackAccount, now: float) -> int:
        seen = self.users.commands_seen(account.id)
        if not seen:  # the first look: only what is said from now on counts
            self.users.mark_commands_seen(account.id, f"{now:.6f}")
            return 0
        slack, me = messenger(account), account.user_id
        channel = self._channels.get(account.id) or self._channels.setdefault(account.id, slack.own_dm(me))
        history = slack.history(channel, RECENT_MESSAGES)
        answered, replies = self.history.threads(user.id)  # the messages it answered, and its answers
        # Each new message, with the thread it is in and what the developer wrote before it there. Replies in a thread are
        # not in the conversation's history: they are read in the threads of the messages ShadowDev answered.
        events = [(str(m["ts"]), str(m["ts"]), m, ()) for m in history if m.get("ts") and float(m["ts"]) > float(seen)]
        for parent in history:
            if str(parent.get("ts")) in answered and float(parent.get("latest_reply") or 0) > float(seen):
                events += self._thread(slack, channel, parent, seen, me, replies)
        commands = []  # the messages for it
        for ts, thread, message, earlier in sorted(events, key=lambda e: float(e[0])):
            command = self._command(message, me, ts != thread, replies)
            if command:
                if len(commands) >= MAX_COMMANDS:
                    break  # the rest are read next time
                commands.append(Message(ts, thread, command, earlier))
            seen = max(seen, ts, key=float)
        for message in commands:  # all acknowledged first: a slow answer to one doesn't keep the next waiting
            self._acknowledge(user, slack, channel, message.thread)
        for message in commands:
            # Read before it is acted on: a crash never starts one twice. The ones after it are still unread, so a
            # restart (or a crash) answers them, instead of leaving them acknowledged and unanswered.
            self.users.mark_commands_seen(account.id, message.ts)
            self._answer(user, slack, channel, message)
        self.users.mark_commands_seen(account.id, seen)  # and the messages that were not for it
        return len(commands)

    def _thread(self, slack, channel: str, parent: dict, seen: str, me: str, replies: set[str]) -> list[tuple]:
        """The replies in the thread of a message ShadowDev answered, written since `seen`, as events (see _read)."""
        first = parse(str(parent.get("text") or ""))
        earlier = [first.text] if first and first.text else []  # what the developer wrote in the thread so far
        events = []
        for reply in slack.replies(channel, str(parent["ts"]), "0"):
            if float(reply["ts"]) > float(seen):
                events.append((str(reply["ts"]), str(parent["ts"]), reply, tuple(earlier)))
            if self._command(reply, me, True, replies):
                earlier.append(str(reply.get("text") or ""))
        return events

    @staticmethod
    def _command(message: dict, me: str, follow_up: bool, replies: set[str]) -> Command | None:
        """What a message of the developer's asks, None when it is not for ShadowDev: another's, a bot's, or in a thread
        what ShadowDev itself said there (it posts as the developer)."""
        if message.get("user") != me or message.get("subtype") or message.get("bot_id"):
            return None
        text = str(message.get("text") or "")
        # Teams' chat with oneself has no threads: its answers are beside the commands, so they are told apart there too.
        if str(message.get("ts")) in replies or follow_up and (text == ACK or text.startswith(OWN_STARTS)):
            return None
        return parse(text, follow_up=follow_up)

    def _acknowledge(self, user: User, slack, channel: str, thread: str) -> None:
        try:
            slack.post(channel, ACK, thread_ts=thread)
        except HTTPError as e:
            log.warning("could not acknowledge %s's Slack command: %s", user.display_name, e)

    def _answer(self, user: User, slack, channel: str, message: Message) -> None:
        """Do it, record how it ended (the Slack commands tab, the metrics) and say so in the thread."""
        command = message.command
        kind = command.kind if command.kind in ("work", "review", "move") else "question"
        record = self.history.add(user.id, message.ts, kind, command.text)
        status = "done"
        try:
            kind, reply = self._do(user, channel, message)
        except UserError as e:
            reply, status = _clip(str(e), MAX_REPLY_CHARS), "refused"
        except (HTTPError, JiraAccessLost, RuntimeError) as e:  # Claude or a service that could not be reached
            log.warning("a Slack command of %s could not be answered: %s", user.display_name, e)
            reply, status = FAILED, "failed"
        except Exception:
            log.exception("a Slack command of %s failed", user.display_name)
            reply, status = "That failed; the reason is in the server's log.", "failed"
        log.info("%s: Slack command %s: %s", user.display_name, kind, reply.splitlines()[0])
        posted = ""
        try:
            shown = escape(reply) if reply in (HELP, FAILED) else pretty(reply, self._ready(user))  # their examples stay text
            posted = slack.post(channel, shown, thread_ts=message.thread)
        except HTTPError as e:
            log.warning("could not answer %s's Slack command: %s", user.display_name, e)
        self.history.finish(record, kind, status, reply, posted)

    def _do(self, user: User, channel: str, message: Message) -> tuple[str, str]:
        """(what it was: work, review or question; the reply). The exact forms are done as written (unless the
        message is a question); anything else is understood by Claude."""
        command = message.command
        question = "?" in command.text
        if command.kind == "work" and command.keys and not question:
            return "work", self._work(user, command.keys, command.note)
        if command.kind == "move" and not question:
            return "move", self._move(user, command.keys, command.note)
        if command.kind == "review" and command.prs and not question:
            return "review", self._reviews(user, channel, message, command.prs)
        if not command.text.strip():
            return "question", HELP
        return self._assist(user, channel, message)

    def _work(self, user: User, keys: str, note: str) -> str:
        self.run_service.request(user, keys, together=False, note=note)
        return f"Queued {keys}."

    def _move(self, user: User, keys: str, status: str) -> str:
        """Move issues of the developer's to a status. Each must be assigned to them (as a run requires), in a project
        they joined, and the status one of the transitions Jira offers it from where it is: nothing else is tried."""
        status = status.strip()
        if not status:
            raise UserError("Say which status: move MAR-10 to In Review.")
        try:
            found, _ = rules.parse_keys(keys)
        except ValueError as e:
            raise UserError(f"{e}.") from None
        ready = self._ready(user)
        if not (found and ready):
            raise UserError("Name the issues, and set up a project with a code host and an AI account first.")
        return _lines([self._move_one(user, ready, key, status) for key in found[:MAX_MOVES]])

    def _move_one(self, user: User, ready: list, key: str, status: str) -> str:
        project = next((p for p in ready if p.handles(key)), None)
        if not project:
            return f"{key} is not in one of your projects."
        actor = user.actor(project.id)
        jira = jira_client(self.users, user.subscriptions[project.id].jira_account_id, project.cloud_id)
        try:
            fields = jira.get_issue(key)["fields"]
        except HTTPError:
            return f"{key} was not found in Jira, or you cannot see it."
        if rules.assignee(fields) != actor.jira_account_id:
            return f"{key} is not assigned to you."
        current = str((fields.get("status") or {}).get("name") or "")
        if current.lower() == status.lower():
            return f"{key} is already in {current}."
        try:
            options = jira.transitions(key)
            step = next((t for t in options if status.lower() in (str((t.get("to") or {}).get("name")).lower(),
                                                                  str(t.get("name")).lower())), None)
            if not step:
                names = ", ".join(dict.fromkeys(str(t["to"]["name"]) for t in options if t.get("to")))
                return _clip(f"{key} can't go to {status} from {current}. It can go to: {names or 'nowhere'}.",
                             MAX_REPLY_CHARS)
            jira.transition(key, step["id"])
        except HTTPError:
            return f"{key}: Jira refused the move (does it ask for a field?)"
        return f"{key}: {current} → {(step.get('to') or {}).get('name') or status}."

    def _reviews(self, user: User, channel: str, message: Message, prs) -> str:
        return _lines([self._review(user, channel, message, github, number) for github, number in tuple(prs)[:MAX_PRS]])

    def _review(self, user: User, channel: str, message: Message, github: str, number: int) -> str:
        """Queue the review of a PR in a repo of one of the developer's projects, answered in the command's thread."""
        found = self._repo(user, github)
        if not found:
            return f"{github}#{number} is not in a repo of your projects."
        project, repo = found
        if not user.actor(project.id).settings.reviews(repo.name):
            return f"Reviews of {repo.github} are switched off in {project.name}."
        self.reviews.request(user.id, project.id, repo.github, number, channel, message.thread, message.ts)
        return f"Queued the review of {repo.github}#{number}."

    def _repo(self, user: User, github: str):
        """(project, repo) of one of the developer's projects (joined, ready) that has the GitHub repo, or None."""
        return next(((p, r) for p in self._ready(user) for r in p.repos if r.github.lower() == github.lower()), None)

    def _ready(self, user: User) -> list:
        return [p for p in self.projects.on_sites(list(user.sites)) if p.id in user.subscriptions and user.actor(p.id)]

    # Anything else, in the developer's words

    def _assist(self, user: User, channel: str, message: Message) -> tuple[str, str]:
        text = _plain(message.command.text)
        ready = self._ready(user)
        if not ready:
            raise UserError("Connect a code host and an AI account, and add a project, first.")
        prefixes = frozenset(k for p in ready for k in p.jira_projects)
        keys, prs = _names(text)  # what may be acted on: only keys written whole, as MAR-10
        project = next((p for p in ready if keys and p.handles(keys[0])), ready[0])
        actor = user.actor(project.id)
        route = assistant.route(self.cfg, actor, text)
        log.info("%s: Slack message understood as %s (status %r, search %r, repo %r, ref %r, files %r)", user.display_name,
                 route.action, route.status, route.search, route.repo, route.ref, route.files)
        if route.action == "work" and keys:
            return "work", self._work(user, " ".join(keys), route.note)
        if route.action == "move" and keys:
            return "move", self._move(user, " ".join(keys), route.status)
        if route.action == "review" and prs:
            return "review", self._reviews(user, channel, message, prs)
        # A question asked again in a thread may leave out what it is about: the issues and PRs the developer named
        # earlier in the thread (their own words) are read for the answer too, never to start anything.
        before = _plain("\n".join(message.earlier))
        more_keys, more_prs = _names(before, prefixes)
        loose_keys, _ = _names(text, prefixes)  # for reading: "mar 2207", "2207 and 2208" too
        keys, prs = loose_keys or more_keys, prs or more_prs
        project = next((p for p in ready if keys and p.handles(keys[0])), project)
        facts = self._facts(user, ready, keys, prs, bool(PR_WORDS_RE.search(text)))
        if not keys and ISSUE_WORDS_RE.search(text):
            facts += "\n" + "\n".join(self._assigned(user, ready))
        if route.search:
            facts += "\n" + "\n".join(self._search(user, ready, route.search))
        if route.repo or route.files:
            facts += "\n" + "\n".join(self._code(user, ready, route))
        if message.earlier:
            written = "\n".join(f"- {_clip(e, COMMENT_CHARS)}" for e in message.earlier[-3:])
            facts += f"\nEarlier in this thread the developer wrote:\n{written}"
        reply = assistant.answer(self.cfg, actor, text, facts)
        return "question", reply

    def _facts(self, user: User, ready: list, keys: list[str], prs: list[tuple[str, int]], own_prs: bool = False) -> str:
        """What an answer is made from: the developer's own latest runs and PRs, and the issues and PRs the message
        names (those of their projects), as text."""
        facts = ["The developer's runs now:"]
        facts += [f"- {r['issue_key']} ({r['project']}): {r['status']}, {_clip(r['message'] or r['step'] or '', 100)}"
                  for r in self.runs.active(user.id)[:MAX_FACT_ROWS]] or ["- none"]
        facts.append("Their latest runs:")
        facts += [f"- {r['issue_key']} ({r['project']}): {r['status']}, {_clip(r['message'] or '', 150)}"
                  for r in self.runs.recent(user.id)[:MAX_FACT_ROWS]] or ["- none"]
        if own_prs:
            facts += self._open_prs(user, ready)
        facts.append("PRs that ShadowDev opened for them and still watches (not all of their PRs):")
        facts += [f"- {r['github']}#{r['number']} (branch {r['branch']}): {pr_state(r['review'])[0]}"
                  for r in self.reviews.prs_of(user.id)[:MAX_FACT_ROWS]] or ["- none"]
        facts += [self._issue_facts(user, ready, key) for key in keys[:MAX_FACT_ISSUES]]
        facts += [self._pr_facts(user, github, number) for github, number in prs[:MAX_FACT_ISSUES]]
        return "\n".join(facts)

    def _code(self, user: User, ready: list, route) -> list[str]:
        """What the files of the developer's repos say at a branch or tag (services/code_facts.py): the repos Claude read
        in the message (one or several: "services or fe"; names match whatever the dashes, capitals and prefix:
        marketplace-services is market-place-services), else all of them when there are only a few. They are always
        among those of the developer's projects; the branch, file names and words are cut to letters, digits and
        . _ - / so they only name things."""
        repos = list({r.github.lower(): (p, r) for p in ready for r in p.repos}.values())
        fillers = ("or", "and", "all", "both", "any")
        hints = [h for h in re.split(r"[\s,;]+", route.repo.lower()) if re.fullmatch(r"[\w./-]+", h) and h not in fillers]
        found = []
        for hint in hints:
            found += [m for m in _repos_named(repos, hint) if m not in found]
        found = found[:MAX_CODE_REPOS] if found else repos if len(repos) <= MAX_CODE_REPOS else []  # none matched: all
        log.info("%s: Slack code question: repos %s of %s", user.display_name, [r.github for _, r in found] or "none",
                 [r.github for _, r in repos])
        if not found:
            return ["Code: could not tell which repo is meant (" + ", ".join(sorted({r.name for _, r in repos})[:10]) + ")."]
        ref = re.sub(r"[^\w./-]", "", route.ref)[:100]
        files = re.findall(r"[\w.-]+", route.files)[:5]
        words = " ".join(re.findall(r"[\w.-]+", route.search))
        lines = []
        for project, repo in found:
            account = user.actor(project.id).github
            client = forge(account.host, account.token)
            lines += read_code(client, repo.github, "" if ".." in ref else ref, files, words, TOTAL_CODE_CHARS // len(found))
        return lines

    def _assigned(self, user: User, ready: list) -> list[str]:
        """The developer's unfinished issues in their projects, from Jira now: for "which tickets are assigned to me"."""
        lines: list[str] = []

        def issues(project, jira) -> None:
            keys = sorted(k for k in project.jira_projects if re.fullmatch(r"[A-Z][A-Z0-9_]*", k))
            if not keys:
                return
            found = jira.search(Query(f'project in ({", ".join(keys)}) AND assignee = currentUser() AND statusCategory != Done '
                                      "ORDER BY updated DESC", keys, mine=True), ["summary", "status", "issuetype"], MAX_ASSIGNED)
            lines.extend(f"- {i['key']}: {_clip(str((i.get('fields') or {}).get('summary') or ''), 100)} "
                         f"({((i.get('fields') or {}).get('status') or {}).get('name')})" for i in found)

        asks = [lambda p=p: issues(p, jira_client(self.users, user.subscriptions[p.id].jira_account_id, p.cloud_id))
                for p in ready]
        problems = [p for p in run_all([lambda a=a: self._tried(a) for a in asks]) if p]
        return ["Issues assigned to the developer that are not done, from Jira now:", *(lines[:MAX_ASSIGNED] or ["- none"]),
                *problems[:3]]

    def _search(self, user: User, ready: list, words: str) -> list[str]:
        """What the words find in the developer's projects: Jira issues, and the PRs and commits of their repos, with who
        made each. Only read; the words keep letters, digits and . - so they can't change the query."""
        words = " ".join(re.findall(r"[\w.-]+", words))
        if not words:
            return []
        jira_hits, pr_hits, commit_hits = [], [], []
        asks = []

        def issues(project, jira) -> None:
            keys = sorted(k for k in project.jira_projects if re.fullmatch(r"[A-Z][A-Z0-9_]*", k))
            if not keys:
                return
            found = jira.search(Query(f'project in ({", ".join(keys)}) AND text ~ "{words}" ORDER BY updated DESC', keys, words=words),
                                ["summary", "status", "assignee", "reporter"], MAX_HITS)
            for i in found:
                f = i.get("fields") or {}
                jira_hits.append(f"- {i['key']}: {_clip(str(f.get('summary') or ''), 100)} ({(f.get('status') or {}).get('name')}), "
                                 f"assignee {(f.get('assignee') or {}).get('displayName') or 'nobody'}, "
                                 f"reporter {(f.get('reporter') or {}).get('displayName') or 'unknown'}")

        def prs(client: GitHub, github: str) -> None:
            for p in client.search_prs(github, words):
                pr_hits.append(f"- {github}#{p['number']}: {_clip(str(p.get('title') or ''), 100)}, by "
                               f"{(p.get('user') or {}).get('login')}, {p.get('state')}, {str(p.get('created_at') or '')[:10]}")

        def commits(client: GitHub, github: str) -> None:
            for c in client.search_commits(github, words):
                head = str((c.get("commit") or {}).get("message") or "").splitlines()[:1] or [""]
                by = (c.get("author") or {}).get("login") or ((c.get("commit") or {}).get("author") or {}).get("name")
                commit_hits.append(f"- {github} {str(c.get('sha'))[:7]}: {_clip(head[0], 100)}, by {by}, "
                                   f"{str(((c.get('commit') or {}).get('author') or {}).get('date') or '')[:10]}")

        done = set()
        for project in ready:
            sub = user.subscriptions[project.id]
            asks.append(lambda p=project, s=sub: issues(p, jira_client(self.users, s.jira_account_id, p.cloud_id)))
            actor = user.actor(project.id)
            for repo in project.repos:
                if (actor.github.id, repo.github.lower()) not in done:
                    done.add((actor.github.id, repo.github.lower()))
                    client = forge(actor.github.host, actor.github.token)
                    asks += [lambda c=client, g=repo.github: prs(c, g), lambda c=client, g=repo.github: commits(c, g)]
        problems = [p for p in run_all([lambda a=a: self._tried(a) for a in asks]) if p]
        return [f"Search for '{words}' in the developer's projects:",
                "Jira issues:", *(jira_hits[:MAX_SEARCH_LINES] or ["- none"]),
                "Pull requests:", *(pr_hits[:MAX_SEARCH_LINES] or ["- none"]),
                "Commits:", *(commit_hits[:MAX_SEARCH_LINES] or ["- none"]), *problems[:3]]

    @staticmethod
    def _tried(ask) -> str | None:
        """Run one lookup of a search; what went wrong, for the facts, or None."""
        try:
            ask()
        except (HTTPError, JiraAccessLost) as e:
            return f"- a part of the search could not be read ({_clip(str(e), 100)})"
        return None

    def _open_prs(self, user: User, ready: list) -> list[str]:
        """Their open PRs now, in the repos of their projects (each with the GitHub account it runs with):
        those they opened by hand too, not only the ones ShadowDev did."""
        asks = {}
        for project in ready:
            actor = user.actor(project.id)
            for repo in project.repos:
                asks.setdefault((actor.github.id, repo.github.lower()), (actor, repo.github))

        def look(actor, github: str) -> list[str]:
            client = forge(actor.github.host, actor.github.token)
            try:
                found = client.open_prs(github, actor.github.login)[:MAX_OWN_PRS]
            except HTTPError as e:
                return [f"- {github}: could not be read ({_clip(str(e), 100)})"]

            def reviews(number: int) -> str:
                try:
                    verdicts = client.latest_reviews(github, number)
                except HTTPError:
                    return "reviews unknown"
                return "reviews: " + (", ".join(f"{r['author']} {r['state'].lower().replace('_', ' ')}" for r in verdicts)
                                      or "no verdicts yet")
            return [f"- {github}#{p['number']}: {_clip(str(p.get('title') or ''), 100)}"
                    f"{' (draft)' if p.get('draft') else ''}, opened {str(p.get('created_at') or '')[:10]}; {reviews(p['number'])}"
                    for p in found]

        lines = [line for found in run_all([lambda a=a, g=g: look(a, g) for a, g in asks.values()]) for line in found]
        return ["Their open PRs now, in the repos of their projects:", *(lines[:MAX_OWN_PRS] or ["- none"])]

    def _issue_facts(self, user: User, ready: list, key: str) -> str:
        project = next((p for p in ready if p.handles(key)), None)
        if not project:
            return f"Jira issue {key}: not in one of the developer's projects."
        try:
            jira = jira_client(self.users, user.subscriptions[project.id].jira_account_id, project.cloud_id)
            fields = jira.get_issue(key)["fields"]
        except (HTTPError, JiraAccessLost) as e:
            return f"Jira issue {key}: could not be read ({_clip(str(e), 100)})."
        name = lambda who: (who or {}).get("displayName") or "nobody"  # noqa: E731
        lines = [f"Jira issue {key} in {project.name}: {fields.get('summary') or ''}",
                 f"  Type: {(fields.get('issuetype') or {}).get('name')}; status: {(fields.get('status') or {}).get('name')}; "
                 f"assignee: {name(fields.get('assignee'))}; reporter: {name(fields.get('reporter'))}",
                 f"  Description: {_clip(str(fields.get('description') or 'none'), FACT_CHARS)}"]
        comments = (fields.get("comment") or {}).get("comments") or []
        lines += [f"  Comment by {name(c.get('author'))}: {_clip(str(c.get('body') or ''), COMMENT_CHARS)}"
                  for c in comments[-3:]]
        return "\n".join(lines)

    def _pr_facts(self, user: User, github: str, number: int) -> str:
        found = self._repo(user, github)
        if not found:
            return f"Pull request {github}#{number}: not in a repo of the developer's projects."
        project, repo = found
        try:
            account = user.actor(project.id).github
            client = forge(account.host, account.token)
            pr, reviews = client.pr(repo.github, number), client.latest_reviews(repo.github, number)
        except HTTPError as e:
            return f"Pull request {repo.github}#{number}: could not be read ({_clip(str(e), 100)})."
        extra = self._pr_more(client, repo.github, number)
        state = "merged" if pr.get("merged") else pr.get("state")
        verdicts = ", ".join(f"{r['author']} {r['state'].lower().replace('_', ' ')}" for r in reviews) or "no verdicts yet"
        return (f"Pull request {repo.github}#{number} in {project.name}: {pr.get('title')}\n"
                f"  State: {state}; by {(pr.get('user') or {}).get('login')}; {(pr.get('head') or {}).get('ref')} into "
                f"{(pr.get('base') or {}).get('ref')}; reviews: {verdicts}\n"
                f"  Description: {_clip(str(pr.get('body') or 'none'), FACT_CHARS)}{extra}")

    @staticmethod
    def _pr_more(client: GitHub, github: str, number: int) -> str:
        """The PR's checks and open review comments, as lines of facts; a part GitHub does not give is left out."""
        lines = []
        try:
            lines.append(f"\n  Checks: {(client.ci_state(github, number)[1] or 'none').lower()}")
        except HTTPError:
            pass
        try:
            open_threads = [t for t in client.review_threads(github, number)[1] if not t["resolved"] and t["comments"]]
            lines.append(f"\n  Open review comments: {len(open_threads)}")
            lines += [f"\n    - {t['comments'][0]['author']} on {t['path']}: {_clip(t['comments'][0]['body'], COMMENT_CHARS)}"
                      for t in open_threads[:3]]
        except HTTPError:
            pass
        return "".join(lines)


def _repos_named(repos: list, hint: str) -> list:
    """The (project, repo) pairs a name means: the same letters and digits as the repo's name or its owner/name, else
    (of 3 letters or more) one that has the other in it, so marketplace-services means market-place-services."""
    def plain(text: str) -> str:
        return re.sub(r"[^a-z0-9]", "", text.lower())
    want = plain(hint)
    exact = [(p, r) for p, r in repos if want in (plain(r.name), plain(r.github))]
    return exact or [(p, r) for p, r in repos if len(want) >= 3 and len(plain(r.name)) >= 3
                     and (want in plain(r.name) or plain(r.name) in want)]


def _lines(lines: list[str]) -> str:
    """One line each: a list of several is bullets (slack_text.pretty), one is just the line."""
    return "\n".join(f"- {line}" for line in lines) if len(lines) > 1 else "".join(lines)


def _plain(text: str) -> str:
    """Slack's escaping of < > & undone."""
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def _names(text: str, prefixes: frozenset[str] = frozenset()) -> tuple[list[str], list[tuple[str, int]]]:
    """The issue keys and the PRs (owner/name, number) a message names: read from the text itself, never from Claude.
    Keys are also found as "mar 2207" and "mar2207" (a project of the developer's), and a bare number ("2207 and 2208")
    takes the project of the first key in the message, or the developer's only project when the message says tickets."""
    spelled = text.upper()
    if prefixes:
        names = "|".join(re.escape(p) for p in sorted(prefixes, key=len, reverse=True))
        spelled = re.sub(rf"(?<![A-Z0-9_-])({names})[ #_]*([0-9]+)(?![\w-])", r"\1-\2", spelled)
    keys = list(dict.fromkeys(rules.ISSUE_KEYS_RE.findall(spelled)))
    default = keys[0].rpartition("-")[0] if keys else next(iter(prefixes)) if len(prefixes) == 1 and ISSUE_WORDS_RE.search(text) else ""
    if default:
        keys += [f"{default}-{n}" for n in BARE_NUMBER_RE.findall(spelled)]
    prs = list(dict.fromkeys((g, int(n)) for g, n in prs_in(text) + SHORT_PR_RE.findall(text)))
    return list(dict.fromkeys(keys))[:rules.MAX_KEYS], prs


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
