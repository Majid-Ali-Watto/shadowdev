"""Usage:
    python -m shadowdev            # the server: web page at PUBLIC_URL, Jira webhook at /webhook
    python -m shadowdev --reload   # the same, restarted whenever ShadowDev's code or .env changes (development)
    python -m shadowdev dry-run --summary "..." [--description "..."] [--type Bug|Task] [--note "..."]
                                [--project NAME] [--as DEVELOPER]
                                   # try the pipeline on a made-up issue; nothing goes to Jira or GitHub
    python -m shadowdev backup     # a copy of the database in data/backups/, safe while the server runs
    python -m shadowdev audit [--since YYYY-MM-DD] [--format csv|json]
                                   # who ran what, with which accounts, how it ended and its cost, on standard output
    python -m shadowdev rotate-key # encrypt the stored tokens again with the first key of SHADOWDEV_SECRET_KEY
    python -m shadowdev addresses  # where the server answers on this machine, the page developers open and its log, as JSON
                                   # (for the desktop tray, deploy/desktop/shadowdev-tray.py)
    python -m shadowdev init       # write .env from .env.example with a new key, unless there is one; prints it as JSON

A checkout keeps .env, data/ and worktrees/ beside the code; the installed .deb (the `shadowdev` command) keeps
.env in ~/.config/shadowdev/ and the others in ~/.local/share/shadowdev/ (config.places).
"""
import argparse
import json
import logging
from pathlib import Path

from .audit import since_of
from .config import ENV_FILE, INSTALLED, PROJECT_ROOT, Config, create_env_file, read_settings
from .repositories.database import COPY_DAYS


def day(text: str) -> float:
    """--since: the start of a day, as the audit wants it."""
    try:
        return since_of(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a day like 2026-01-31") from None


def addresses(cfg: Config) -> dict[str, str]:
    """`local`: where the server answers on this machine (its /health); `page`: what developers open; `log`: today's log."""
    host = "127.0.0.1" if cfg.host in ("", "0.0.0.0", "::") else cfg.host  # noqa: S104 (listening on all: asked here)
    host = f"[{host}]" if ":" in host else host
    return {"local": f"http://{host}:{cfg.port}", "page": cfg.public_url, "log": str(cfg.data_dir / "logs" / "shadowdev.log")}


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m shadowdev")
    parser.add_argument("--reload", action="store_true",
                        help="restart the server whenever ShadowDev's code or .env changes (for development)")
    commands = parser.add_subparsers(dest="command")
    dry = commands.add_parser("dry-run", help="run the pipeline on a made-up issue, without Jira or GitHub")
    dry.add_argument("--summary", required=True, help="the made-up issue's title")
    text = dry.add_mutually_exclusive_group()
    text.add_argument("--description", default="", help="the made-up issue's description")
    text.add_argument("--description-file", type=Path, help="read the description from a file")
    dry.add_argument("--type", default="Bug", choices=["Bug", "Task", "Story"], help="issue type (default Bug)")
    dry.add_argument("--note", default="", help="a developer's note for Claude, as on the Run issues now form")
    dry.add_argument("--project", help="project name, e.g. marketplace (default: your only one)")
    dry.add_argument("--as", dest="who", help="developer: name, GitHub login or Jira account ID (default: the only one)")
    commands.add_parser("backup", help="copy the database to data/backups/ (safe while the server runs)")
    audit = commands.add_parser("audit", help="write every developer's kept runs, with their cost, as CSV or JSON")
    audit.add_argument("--since", type=day, default="", help="only runs updated on or after this day, YYYY-MM-DD (default: all kept)")
    audit.add_argument("--format", dest="way", choices=["csv", "json"], default="csv", help="default csv")
    commands.add_parser("rotate-key", help="encrypt the stored tokens again with the first key of SHADOWDEV_SECRET_KEY")
    commands.add_parser("addresses", help="where the server answers here, the page developers open and its log, as JSON")
    commands.add_parser("init", help="write .env from .env.example with a new key, unless there is one")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    if args.reload:
        if args.command:
            parser.error("--reload is for the server only")
        from .reload import watch

        return watch([])  # the server itself runs in a child process, restarted on changes
    if args.command == "init":
        created = create_env_file(ENV_FILE, PROJECT_ROOT / ".env.example")
        return print(json.dumps({"env": str(ENV_FILE), "created": created}))
    if INSTALLED and not ENV_FILE.exists():
        raise SystemExit(f"No settings yet: run `shadowdev init`, then fill in {ENV_FILE} (INSTALL.md, step 2)")
    cfg = Config.from_env(read_settings(ENV_FILE))
    if args.command == "addresses":
        return print(json.dumps(addresses(cfg)))
    if args.command in ("backup", "rotate-key"):
        from .app import database

        db = database(cfg)
        if args.command == "backup":
            print(f"backed up to {db.backup()} (kept {COPY_DAYS} days; its tokens open only with this key)")
        else:
            count = db.rotate()
            print(f"{count} stored value(s) encrypted with the new key, and the copies of the database deleted.\n"
                  "Now remove the old key from SHADOWDEV_SECRET_KEY in .env, and restart the server.")
    elif args.command == "audit":
        from . import audit as audit_log
        from .app import database
        from .repositories.runs import RunRepository

        audit_log.write(audit_log.entries(RunRepository(database(cfg)), args.since), args.way)
    elif args.command == "dry-run":
        from .app import database
        from .dryrun import dry_run
        from .repositories.projects import ProjectRepository
        from .repositories.users import UserRepository

        description = args.description_file.read_text() if args.description_file else args.description
        db = database(cfg)
        dry_run(cfg, UserRepository(db), ProjectRepository(db), args.project, args.who,
                args.type, args.summary, description, args.note.strip())
    else:
        from .automation import sandbox
        from .logfiles import write_to_files
        from .server import serve

        write_to_files(cfg.data_dir / "logs")
        sandbox.probe(cfg)  # logs which resource limits runs get
        serve(cfg)


if __name__ == "__main__":
    main()
