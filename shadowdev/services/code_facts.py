"""What a repo's files say at a branch, for the Slack assistant to answer from ("what is the maximum upload size on
release/15?"): read through GitHub with the developer's token, no checkout. Read only. The repo's file list at the ref
is searched by the words of the question, the likeliest files are read, and only the lines that match are shown. Files
that hold secrets are never read, and a line that looks like one is hidden: the text goes to Claude, and back to
Slack. Its words are other people's (the repo's), so they are given as data, like a ticket's."""
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from ..automation.verify import CODE_SECRET_RE
from ..clients.github import GitHub
from ..clients.rest import HTTPError

log = logging.getLogger("shadowdev")

MAX_SCAN = 24  # files read, at most, to look for the words
MAX_SHOWN = 6  # files shown
MAX_FILE_BYTES = 100_000  # a bigger file is not read
LINES_PER_FILE = 12  # matching lines shown of one file
LINE_CHARS = 200
HEAD_LINES = 30  # of a file named outright that has no line with the words
TOTAL_CHARS = 14000  # of all of it
PER_HINT = 2  # files found for one file name
READERS = 6  # files read at once
SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:\.env[^/]*|\.npmrc|\.netrc|\.pypirc|\.git-credentials|id_(?:rsa|dsa|ecdsa|ed25519)|kubeconfig|credentials?[^/]*"
    r"|secrets?(?:\.[^/]*)?|[^/]*\.(?:pem|key|p12|pfx|jks|keystore|crt|cer|kdbx|tfstate))\Z", re.IGNORECASE)
NOT_CODE_RE = re.compile(
    r"(?:^|/)(?:node_modules|vendor|dist|build|\.git|\.nuxt|\.next|coverage|__pycache__|\.venv)/|"
    r"(?:package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|\.min\.(?:js|css)|\.map|\.svg|\.snap|"
    r"\.(?:png|jpe?g|gif|ico|webp|pdf|zip|woff2?|ttf|eot|mp4|lock))\Z", re.IGNORECASE)
TESTS_RE = re.compile(r"(?:^|/)(?:tests?|__tests__|specs?|e2e|fixtures?|mocks?)/|\.(?:test|spec)\.|(?:^|/)test_", re.IGNORECASE)
SECRET_VALUE_RE = re.compile(
    r"((?:pass(?:word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential|authorization|bearer)[\w.-]*[\"']?\s*[:=]\s*)\S.*",
    re.IGNORECASE)
STOP_WORDS = frozenset("a an the of in on at is are was be we can to for and or what which how much many do does it this that "
                       "with from by as about code repo read tell me".split())
CONFIG_WORDS = frozenset("config configs configuration settings setting constants constant const consts limits limit validation "
                         "validator rules defaults options env schema".split())
HIDDEN = "<hidden>"


def hide_secrets(text: str) -> str:
    """The text with what looks like a secret hidden: a value after a name like password, secret or token, and any line
    that holds a known kind of token or a private key."""
    lines = []
    for line in text.splitlines():
        lines.append(HIDDEN if CODE_SECRET_RE.search(line) else SECRET_VALUE_RE.sub(rf"\1{HIDDEN}", line))
    return "\n".join(lines)


def tokens(text: str) -> list[str]:
    """The lower-case parts of the words in the text: MAX_FILE_SIZE_MB and maxFileSizeMb are max, file, size, mb."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def terms(words: str) -> list[str]:
    """What to look for: the parts of the words, once each, without the filler of a question."""
    return list(dict.fromkeys(t for t in tokens(words) if t not in STOP_WORDS and len(t) > 1))


def _near(term: str, token: str) -> bool:
    """The same word or the start of it, either way round (max, maximum): of at least 3 letters."""
    return term == token or (min(len(term), len(token)) >= 3 and (term.startswith(token) or token.startswith(term)))


def matches(line_tokens: list[str], wanted: list[str]) -> int:
    """How many of the wanted terms the tokens have."""
    return sum(1 for term in wanted if any(_near(term, token) for token in line_tokens))


def read_code(client: GitHub, github: str, ref: str, files: list[str], words: str, total: int = TOTAL_CHARS) -> list[str]:
    """Lines of facts: what the files of `github` at `ref` (a branch, tag or commit; "" is the default branch) say about
    the `words`: the lines that have them, of the files whose names or paths have them, those named in `files` and those
    that GitHub's code search finds. Never raises: what could not be read is said."""
    wanted = terms(words)
    try:
        ref = ref or client.default_branch(github) or ""
        commit = client.ref_commit(github, ref) if ref else None
        if not commit:
            log.info("%s: Slack code question: no branch, tag or commit %r", github, ref)
            return [f"Code of {github}: there is no branch, tag or commit {ref or '(default)'}."]
        tree, cut = client.files(github, commit)
        sizes = {f["path"]: f["size"] for f in tree}
        named = _named(list(sizes), files)
        searched: list[str] = []
        if wanted:
            try:
                searched = [p for p in client.search_code(github, " ".join(wanted)) if p in sizes]
            except HTTPError as e:
                log.info("%s: code search failed: %s", github, e)  # the paths still count
        candidates = list(dict.fromkeys(named + searched + _by_path(sizes, wanted) + _configish(sizes)))
        candidates = [p for p in candidates if not SECRET_FILE_RE.search(p) and sizes[p] <= MAX_FILE_BYTES][:MAX_SCAN]
        found = _read_all(client, github, commit, candidates)
        shown = _show(found, wanted, set(named), total)
        log.info("%s: Slack code question at %s: %d files read, %d shown", github, ref, len(found), len(shown))
        head = f"Code of {github} at {ref}, for '{' '.join(wanted) or ' '.join(files)}':"
        if not shown:
            return [head, f"- nothing matched in the {len(found)} files looked at"
                    + (" (the repo is too big to list completely)" if cut else "") + "."]
        return [head, *shown]
    except HTTPError as e:
        log.info("%s: Slack code question: GitHub refused: %s", github, e)
        return [f"Code of {github} could not be read ({str(e)[:100]})."]


def _named(paths: list[str], hints: list[str]) -> list[str]:
    """The files whose name has one of the hints, exact names first, then the shorter paths (the nearer to the root)."""
    found: list[str] = []
    for hint in hints:
        wanted = hint.lower()
        matches_ = sorted((p for p in paths if wanted in p.rsplit("/", 1)[-1].lower() and p not in found),
                          key=lambda p: (p.rsplit("/", 1)[-1].lower() != wanted, p.count("/"), p))
        found += matches_[:PER_HINT]
    return found


def _by_path(sizes: dict[str, int], wanted: list[str]) -> list[str]:
    """The files whose paths have the most of the wanted terms (a file is rarely named for what is in it, but the folders
    and the names often are), best first; test files, generated and vendored ones last or not at all."""
    scored = []
    for path in sizes:
        if NOT_CODE_RE.search(path):
            continue
        score = matches(tokens(path), wanted) * 2 - (1 if TESTS_RE.search(path) else 0)
        if score > 0:
            scored.append((-score, sizes[path], path))
    return [path for _, _, path in sorted(scored)]


def _configish(sizes: dict[str, int]) -> list[str]:
    """Files that are likely to hold a limit or a setting whatever the words are: named config, settings, constants and the
    like, the nearer the root the earlier (a limit is often a constant in a file that is not named for it)."""
    found = [path for path in sizes if not NOT_CODE_RE.search(path) and not TESTS_RE.search(path)
             and CONFIG_WORDS & set(tokens(path.rsplit("/", 1)[-1]))]
    return sorted(found, key=lambda p: (p.count("/"), sizes[p], p))


def _read_all(client: GitHub, github: str, commit: str, paths: list[str]) -> dict[str, str]:
    """The text of each file (secrets hidden), read a few at a time; a file that can't be read is left out."""
    def read(path: str) -> tuple[str, str | None]:
        try:
            text = client.file_text(github, path, commit, MAX_FILE_BYTES)
        except HTTPError:
            return path, None
        return path, None if text is None else hide_secrets(text)
    with ThreadPoolExecutor(max_workers=READERS) as pool:
        return {path: text for path, text in pool.map(read, paths) if text is not None}


def _show(found: dict[str, str], wanted: list[str], named: set[str], total: int) -> list[str]:
    """The best of the files as lines of facts: each with the lines that have the wanted terms (at least two of them when
    there are several), the files with the most matching lines first; a file named outright without any shows its start."""
    need = min(2, len(wanted))
    ranked = []
    for path, text in found.items():
        hits = []
        for number, line in enumerate(text.splitlines(), 1):
            score = matches(tokens(line), wanted) if wanted else 0
            if wanted and score >= need:
                hits.append((score, number, line.strip()[:LINE_CHARS]))
        if hits or path in named:
            top = sorted(hits, key=lambda h: (-h[0], h[1]))[:LINES_PER_FILE]
            ranked.append((bool(TESTS_RE.search(path)), -max((h[0] for h in top), default=0), -len(hits), path,
                           sorted(top, key=lambda h: h[1]), text))
    lines, left = [], total
    for _, _, _, path, hits, text in sorted(ranked)[:MAX_SHOWN]:
        body = ([f"  L{number}: {line}" for _, number, line in hits] if hits
                else [f"  {line.strip()[:LINE_CHARS]}" for line in text.splitlines()[:HEAD_LINES]])
        block = "\n".join([f"File {path}:", *body])[:max(left, 0)]
        if not block:
            break
        left -= len(block)
        lines.append(block)
    return lines
