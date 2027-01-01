"""Usage:
    python -m shadowdev            # the server: the page on this computer, the Jira webhook at /webhook
    python -m shadowdev open [--print]  # open the page, signed in, with a link that works once (or only print the link)
    python -m shadowdev --reload   # the server, restarted whenever ShadowDev's code changes (development)
    python -m shadowdev dry-run --summary "..." [--description "..."] [--type Bug|Task] [--note "..."] [--project NAME]
                                   # try the pipeline on a made-up issue; nothing goes to Jira or GitHub
    python -m shadowdev backup     # a copy of the database in data/backups/, safe while the server runs
    python -m shadowdev audit [--since YYYY-MM-DD] [--format csv|json]
                                   # what ran, with which accounts, how it ended and its cost, on standard output
    python -m shadowdev rotate-key # encrypt everything stored with a new key (with the server stopped)
    python -m shadowdev import-env FILE  # take the key and settings of an older ShadowDev's .env; the file stays as it is
    python -m shadowdev addresses  # where the server answers on this machine, its page and its log, as JSON
                                   # (for the desktop tray, deploy/desktop/shadowdev-tray.py)

Nothing has to be set up first: the first start makes its key (startup.py), and the page has the rest. A checkout keeps
data/ and worktrees/ beside the code; the installed .deb (the `shadowdev` command) in ~/.local/share/shadowdev/
(config.places).
"""
import argparse
import json
import logging
import urllib.request
import webbrowser
from pathlib import Path

from .audit import since_of
from .config import INSTALLED, STATE_DIR, Config, check_tools
from .repositories.database import COPY_DAYS
from .startup import import_env, load_config, replace_key


def day(text: str) -> float:
    """--since: the start of a day, as the audit wants it."""
    try:
        return since_of(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a day like 2026-01-31") from None


def addresses(cfg: Config) -> dict[str, str]:
    """`local`: where the server answers on this machine (its /health); `page`: the page; `log`: today's log."""
    host = "127.0.0.1" if cfg.host in ("", "0.0.0.0", "::") else cfg.host  # noqa: S104 (listening on all: asked here)
    host = f"[{host}]" if ":" in host else host
    return {"local": f"http://{host}:{cfg.port}", "page": cfg.local_url, "log": str(cfg.data_dir / "logs" / "shadowdev.log")}


def answers(cfg: Config) -> bool:
    """Whether the server is running."""
    try:
        with urllib.request.urlopen(addresses(cfg)["local"] + "/health", timeout=3):  # noqa: S310 (this machine's own server)
            return True
    except OSError:
        return False


def link(cfg: Config) -> str:
    """Opens the page signed in, once: who can run this can read ShadowDev's files, which is what counts here."""
    from .app import database
    from .repositories.sessions import SessionRepository

    return f"{cfg.local_url}/open?key={SessionRepository(database(cfg)).create_link()}"


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m shadowdev")
    parser.add_argument("--reload", action="store_true",
                        help="restart the server whenever ShadowDev's code changes (for development)")
    commands = parser.add_subparsers(dest="command")
    opener = commands.add_parser("open", help="open the page in the browser, signed in")
    opener.add_argument("--print", action="store_true", dest="only_print", help="only print the link: it works once, for five minutes")
    dry = commands.add_parser("dry-run", help="run the pipeline on a made-up issue, without Jira or GitHub")
    dry.add_argument("--summary", required=True, help="the made-up issue's title")
    text = dry.add_mutually_exclusive_group()
    text.add_argument("--description", default="", help="the made-up issue's description")
    text.add_argument("--description-file", type=Path, help="read the description from a file")
    dry.add_argument("--type", default="Bug", choices=["Bug", "Task", "Story"], help="issue type (default Bug)")
    dry.add_argument("--note", default="", help="a developer's note for Claude, as on the Run issues now form")
    dry.add_argument("--project", help="project name, e.g. marketplace (default: your only one)")
    commands.add_parser("backup", help="copy the database to data/backups/ (safe while the server runs)")
    audit = commands.add_parser("audit", help="write the kept runs, with their cost, as CSV or JSON")
    audit.add_argument("--since", type=day, default="", help="only runs updated on or after this day, YYYY-MM-DD (default: all kept)")
    audit.add_argument("--format", dest="way", choices=["csv", "json"], default="csv", help="default csv")
    commands.add_parser("rotate-key", help="encrypt everything stored with a new key (stop the server first)")
    commands.add_parser("addresses", help="where the server answers here, its page and its log, as JSON")
    old = commands.add_parser("import-env", help="take the key and settings of an older ShadowDev's .env file")
    old.add_argument("file", type=Path)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    if args.reload:
        if args.command:
            parser.error("--reload is for the server only")
        from .reload import watch

        return watch([])  # the server itself runs in a child process, restarted on changes
    if args.command == "import-env":
        kept = import_env(args.file, STATE_DIR / "data")
        return print(f"imported: {', '.join(kept) or 'only its key'}. Restart the server if it is running.")
    cfg = load_config()
    if args.command == "addresses":
        return print(json.dumps(addresses(cfg)))
    if args.command == "open":
        if args.only_print:
            return print(link(cfg))
        if not answers(cfg):
            raise SystemExit(f"ShadowDev is not running: start it with {'its icon' if INSTALLED else 'make up'} first")
        webbrowser.open(link(cfg))
    elif args.command == "backup":
        from .app import database

        print(f"backed up to {database(cfg).backup()} (kept {COPY_DAYS} days; its tokens open only with the key)")
    elif args.command == "rotate-key":
        if answers(cfg):
            raise SystemExit("Stop the server first: it would go on with the old key")
        print(f"{replace_key(cfg)} stored value(s) encrypted with a new key, and the copies of the database deleted")
    elif args.command == "audit":
        from . import audit as audit_log
        from .app import database
        from .repositories.runs import RunRepository

        audit_log.write(audit_log.entries(RunRepository(database(cfg)), args.since), args.way)
    elif args.command == "dry-run":
        from .app import database
        from .automation import sandbox
        from .dryrun import dry_run
        from .repositories.projects import ProjectRepository
        from .repositories.users import UserRepository

        description = args.description_file.read_text() if args.description_file else args.description
        sandbox.probe(cfg)
        db = database(cfg)
        dry_run(cfg, UserRepository(db), ProjectRepository(db), args.project, args.type, args.summary, description, args.note.strip())
    else:
        from .automation import sandbox
        from .logfiles import write_to_files
        from .server import serve

        check_tools()
        write_to_files(cfg.data_dir / "logs")
        sandbox.probe(cfg)  # stops here when runs can't be isolated
        serve(cfg)


if __name__ == "__main__":
    main()
