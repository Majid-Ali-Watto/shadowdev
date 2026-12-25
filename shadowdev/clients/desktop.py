"""Notifications on the desktop of the computer ShadowDev runs on (Linux: notify-send)."""
import html
import logging
import os
import shutil
import subprocess

log = logging.getLogger("shadowdev")

# What notify-send needs to find the desktop; nothing else of the server's environment is passed on.
ENV = ("PATH", "HOME", "LANG", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY")


def available() -> bool:
    """Not on a server without a desktop session, nor in Docker."""
    return bool(shutil.which("notify-send") and (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("XDG_RUNTIME_DIR")))


def notify(title: str, body: str) -> None:
    """Never raises: a notification is not worth a run. `body` may come from a ticket: desktops read it as markup."""
    try:
        done = subprocess.run(["notify-send", "--app-name=ShadowDev", "--", title, html.escape(body, quote=False)],
                              env={k: os.environ[k] for k in ENV if k in os.environ}, capture_output=True, text=True, timeout=10)
        if done.returncode != 0:
            log.debug("notify-send: %s", done.stderr.strip())
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("notify-send: %s", e)
