"""The file tools of an AI that works through an API (api_agent.py), run inside the sandbox by an isolated Python:
one JSON request a line on stdin, {tool, args}, one JSON answer a line on stdout, {ok, text}. It has no secret and
no import of ShadowDev's; only what is under the folder it starts in is read or written, links out of it included."""
import base64
import fnmatch
import json
import os
import re
import sys

ROOT = os.path.realpath(os.getcwd())
SKIPPED = {".git", "node_modules", "__pycache__", ".venv", "venv", ".gradle", ".next"}  # not searched unless asked for
MAX_LINES, MAX_LINE, MAX_TEXT = 2000, 2000, 60000
MAX_FOUND = 200
MAX_SEARCHED = 2 * 1024 * 1024  # bytes of a file
MAX_READ = 20 * 1024 * 1024
MAX_IMAGE = 5 * 1024 * 1024
IMAGES = {b"\x89PNG\r\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF8": "image/gif"}  # how each starts


class Refused(Exception):
    pass


def inside(path, write=False):
    full = os.path.realpath(os.path.join(ROOT, str(path or ".")))
    if full != ROOT and not full.startswith(ROOT + os.sep):
        raise Refused("that path is outside the working folder")
    if write and ".git" in os.path.relpath(full, ROOT).split(os.sep):
        raise Refused(".git can't be changed")
    return full


def load(full):
    if not os.path.isfile(full):
        raise Refused("no such file")
    if os.path.getsize(full) > MAX_READ:
        raise Refused("the file is too big")
    with open(full, "rb") as f:
        data = f.read()
    if b"\0" in data:
        raise Refused("a binary file: it can't be shown as text")
    return data.decode("utf-8", "surrogateescape")


def save(full, text):
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(text.encode("utf-8", "surrogateescape"))


def number(value, default):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def image(full):
    """A picture as a data: URL; None for any other file."""
    if not os.path.isfile(full) or os.path.getsize(full) > MAX_IMAGE:
        return None
    with open(full, "rb") as f:
        data = f.read()
    kind = next((k for start, k in IMAGES.items() if data.startswith(start)), None)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind = "image/webp"
    return f"data:{kind};base64,{base64.b64encode(data).decode()}" if kind else None


def read(file_path, offset=1, limit=MAX_LINES):
    picture = image(inside(file_path))
    if picture:
        return {"text": "(the picture follows)", "image": picture}
    lines = load(inside(file_path)).splitlines()
    start = number(offset, 1)
    shown, size = [], 0
    for n, line in enumerate(lines[start - 1:start - 1 + min(number(limit, MAX_LINES), MAX_LINES)], start):
        entry = f"{n}\t{line[:MAX_LINE]}"
        size += len(entry)
        if size > MAX_TEXT:
            break
        shown.append(entry)
    last = start - 1 + len(shown)
    more = f"\n({len(lines) - last} more lines: read on with offset {last + 1})" if last < len(lines) else ""
    return ("\n".join(shown) or "(nothing there)") + more


def walk(top):
    for folder, dirs, names in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIPPED)
        for name in sorted(names):
            full = os.path.join(folder, name)
            real = os.path.realpath(full)
            if real.startswith(ROOT + os.sep) and os.path.isfile(real):
                yield full


def pattern_re(pattern):
    """A glob as a regex: ** any folders, * and ? within a name, {a,b}."""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
            continue
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
            continue
        end = pattern.find("}", i)
        if c == "{" and end > 0:
            out, i = out + "(?:" + "|".join(re.escape(p) for p in pattern[i + 1:end].split(",")) + ")", end + 1
            continue
        out += {"*": "[^/]*", "?": "[^/]"}.get(c, re.escape(c))
        i += 1
    return re.compile(out + r"\Z")


def matching(full, top, wanted, pattern):
    return wanted.match(os.path.relpath(full, top)) or ("/" not in pattern and fnmatch.fnmatch(os.path.basename(full), pattern))


def cut(found):
    text = "\n".join(found[:MAX_FOUND])[:MAX_TEXT]
    return text + ("\n(more were found: narrow the search)" if len(found) > MAX_FOUND else "") if found else "(nothing found)"


def glob(pattern, path="."):
    top, wanted, found = inside(path), pattern_re(str(pattern)), []
    for full in walk(top):
        if matching(full, top, wanted, str(pattern)):
            found.append(os.path.relpath(full, ROOT))
            if len(found) > MAX_FOUND:
                break
    return cut(found)


def grep(pattern, path=".", glob=None, ignore_case=False, files_only=False):
    try:
        wanted = re.compile(str(pattern), re.IGNORECASE if ignore_case else 0)
    except re.error as e:
        raise Refused(f"not a regular expression: {e}") from None
    top, found = inside(path), []
    names = pattern_re(str(glob)) if glob else None
    for full in [top] if os.path.isfile(top) else walk(top):
        if (names and not matching(full, top, names, str(glob))) or os.path.getsize(full) > MAX_SEARCHED:
            continue
        try:
            text = load(os.path.realpath(full))
        except (Refused, OSError):
            continue
        shown = os.path.relpath(full, ROOT)
        for n, line in enumerate(text.splitlines(), 1):
            if wanted.search(line):
                found.append(shown if files_only else f"{shown}:{n}:{line[:300]}")
                if files_only or len(found) > MAX_FOUND:
                    break
        if len(found) > MAX_FOUND:
            break
    return cut(found)


def edit(file_path, old_string, new_string, replace_all=False):
    full = inside(file_path, write=True)
    text, old, new = load(full), str(old_string), str(new_string)
    if "\r\n" in text and "\r\n" not in old:  # models write \n; the file keeps its line endings
        old, new = old.replace("\n", "\r\n"), new.replace("\r\n", "\n").replace("\n", "\r\n")
    count = text.count(old) if old else 0
    if old == new or not count:
        raise Refused("nothing to change: old_string and new_string are the same" if old == new else
                      "old_string is not in the file: copy it exactly, without the line numbers")
    if count > 1 and not replace_all:
        raise Refused(f"old_string is there {count} times: give more of the text around it, or set replace_all")
    save(full, text.replace(old, new))
    return f"Changed {count} place(s)."


def write(file_path, content):
    full = inside(file_path, write=True)
    if os.path.isdir(full):
        raise Refused("that is a folder")
    save(full, str(content))
    return "Written."


TOOLS = {"Read": read, "Glob": glob, "Grep": grep, "Edit": edit, "Write": write}


def main():
    for line in sys.stdin:
        try:
            request = json.loads(line)
            found = TOOLS[request["tool"]](**request["args"])
            answer = {"ok": True, **(found if isinstance(found, dict) else {"text": found})}
        except Refused as e:
            answer = {"ok": False, "text": str(e)}
        except TypeError as e:
            answer = {"ok": False, "text": f"wrong arguments: {e}"}
        except Exception as e:  # a tool's failure is the AI's to read, not the end of its work
            answer = {"ok": False, "text": f"{type(e).__name__}: {getattr(e, 'strerror', None) or e}"}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
