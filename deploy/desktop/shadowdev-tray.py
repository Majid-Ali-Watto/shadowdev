#!/usr/bin/python3
"""ShadowDev on the Linux desktop: an icon in the top bar (StatusNotifierItem) and an entry in the app
menu, to start and stop the server and open its page and log. Installed by `make desktop`
(deploy/README.md, Desktop).

    shadowdev-tray.py                  the top-bar icon (one per session); run again: opens the page
    shadowdev-tray.py open|start|stop  do that once, without the icon (the app menu's actions)

Opening the page (the app menu entry, the icon, Open ShadowDev) starts the server first when it
isn't running.
    shadowdev-tray.py install|remove   write or delete the menu entry, the autostart entry and the icons
    shadowdev-tray.py package DESTDIR  write them for the .deb under DESTDIR (deploy/deb/build.sh)

It serves a checkout (`make desktop`) or the installed .deb, whose code is in /usr/lib/shadowdev and whose
server is the systemd user service shadowdev (`systemctl --user`), run as the `shadowdev` command.
It runs with the system's Python, using PyGObject (Gio, GdkPixbuf) and libdbusmenu-glib; it never uses
ShadowDev's .venv, and the server never imports it. On GNOME the icon needs the AppIndicator extension,
which Ubuntu turns on by default. The server is started and stopped as `make upd` and `make down` do,
or through systemd when `make service` installed it. Whether it runs is asked of its /health, so a
server started in a terminal (`make up`, `make dev`) shows as running too. It never reads .env: the
addresses come from `python -m shadowdev addresses`."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKOUT = (ROOT / "pyproject.toml").exists()  # else the .deb's copy, in /usr/lib/shadowdev
SERVER = [str(ROOT / ".venv" / "bin" / "python"), "-m", "shadowdev"] if CHECKOUT else ["/usr/bin/shadowdev"]
RUN_IT = "make up" if CHECKOUT else "shadowdev"  # run in a terminal, it says why the server doesn't start
LOGO = ROOT / "shadowdev" / "views" / "assets" / "logo.jpg"
UNIT = Path("/etc/systemd/system/shadowdev.service")  # make service
INSTALLED_TRAY = "/usr/lib/shadowdev/deploy/desktop/shadowdev-tray.py"  # where the .deb puts this file
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
THEME_ICONS = Path("icons") / "hicolor" / "256x256" / "apps"
ICONS = DATA / THEME_ICONS if CHECKOUT else Path("/usr/share") / THEME_ICONS
MENU_ENTRY = DATA / "applications" / "shadowdev.desktop"
AUTOSTART = CONFIG / "autostart" / "shadowdev-tray.desktop"
POLL_SECONDS = 5  # how often /health is asked: well within its rate limit
START_SECONDS = 60  # how long a server started to open the page gets to answer
FALLBACK = {"local": "http://127.0.0.1:8080", "page": "http://localhost:8080", "log": ""}
BROWSERS = ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")  # opened as an app window

# Held only to keep one icon per session; the icon registers under the connection's unique name.
BUS_NAME = "org.kde.StatusNotifierItem-shadowdev"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/MenuBar"
ITEM_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
    <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
    <signal name="NewIcon"/>
  </interface>
</node>
"""


def addresses() -> dict[str, str]:
    try:
        out = subprocess.run([*SERVER, "addresses"], cwd=ROOT, capture_output=True, text=True, timeout=30, check=True).stdout
        found = json.loads(out)
        return {"local": str(found["local"]), "page": str(found["page"]), "log": str(found.get("log", ""))}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return FALLBACK


def running(local: str) -> bool:
    try:
        with urllib.request.urlopen(f"{local}/health", timeout=2) as answer:  # noqa: S310 (the server's own address)
            return answer.status == 200
    except OSError:
        return False


def notify(title: str, body: str = "") -> None:
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "--app-name=ShadowDev", f"--icon={ICONS / 'shadowdev.png'}", title, body])
    else:
        print(f"{title} {body}".strip(), file=sys.stderr)


def control(action: str) -> tuple[bool, str]:
    """Start or stop the server and wait for it; "now": stop the runs of a server that is stopping (a second
    SIGTERM). (worked, what it said)."""
    # make service's system unit (systemd asks for a password itself: polkit), or the .deb's user unit.
    systemd = ["systemctl"] if UNIT.exists() else None if CHECKOUT else ["systemctl", "--user"]
    if systemd:
        cmd = [*systemd, *(["kill", "--kill-whom=main"] if action == "now" else [action]), "shadowdev"]
    else:
        cmd = ["make", "-C", str(ROOT), "--no-print-directory", "upd" if action == "start" else "down"]
    done = subprocess.run(cmd, capture_output=True, text=True)
    said = (done.stdout + done.stderr).strip().splitlines()
    if action == "stop" and "no detached server" in done.stdout and running(addresses()["local"]):
        return False, "it was started in a terminal (make up or make dev): stop it there with Ctrl+C"
    return done.returncode == 0, said[-1] if said else ""


def settings_ready() -> tuple[bool, str]:
    """The .deb's first start: `shadowdev init` writes ~/.config/shadowdev/.env with a new key, opened here to be
    filled in. (there were settings already, what to do)."""
    try:
        out = subprocess.run([*SERVER, "init"], capture_output=True, text=True, timeout=30, check=True).stdout
        made = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return False, f"shadowdev init failed: {error}"
    if not made.get("created"):
        return True, ""
    subprocess.Popen(["xdg-open", str(made["env"])], start_new_session=True)
    return False, f"fill in {made['env']} (INSTALL.md, step 2), then open ShadowDev again"


def ensure_running(local: str) -> tuple[bool, str]:
    """Start the server unless it answers already, and wait until it does. (it answers, why not)."""
    if running(local):
        return True, ""
    if not CHECKOUT:
        ready, why = settings_ready()
        if not ready:
            return False, why
    notify("Starting ShadowDev…")
    ok, said = control("start")
    deadline = time.monotonic() + START_SECONDS
    while ok and time.monotonic() < deadline:
        if running(local):
            return True, ""
        time.sleep(0.5)
    return False, said if not ok else f"it did not answer within {START_SECONDS} s: run {RUN_IT} in a terminal to see why"


def start_or_stop(action: str, where: dict[str, str]) -> tuple[bool, str]:
    """Started is when it answers (a user service's start returns before the server could fail)."""
    return ensure_running(where["local"]) if action == "start" else control(action)


def open_page(where: dict[str, str]) -> None:
    """Start the server if it isn't running, then open its page: in its own app window when a
    Chromium-based browser is installed, else in the default browser."""
    up, why = ensure_running(where["local"])
    if not up:
        notify("ShadowDev could not start", why)
        return
    browser = next((b for b in BROWSERS if shutil.which(b)), None)
    command = [browser, f"--app={where['page']}"] if browser else ["xdg-open", where["page"]]
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# --- install, remove ---------------------------------------------------------------------------------------

def write_entries(icons: Path, menu_entry: Path, autostart: Path, me: str, icon: str) -> None:
    """The icons, the app menu entry and the autostart entry; `me` runs this file, `icon` names the icon."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    icons.mkdir(parents=True, exist_ok=True)
    logo = GdkPixbuf.Pixbuf.new_from_file_at_size(str(LOGO), 256, 256)
    logo.savev(str(icons / "shadowdev.png"), "png", [], [])
    stopped = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 256, 256)
    stopped.fill(0)  # transparent
    logo.composite(stopped, 0, 0, 256, 256, 0, 0, 1, 1, GdkPixbuf.InterpType.BILINEAR, 90)  # faded while the server is stopped
    stopped.savev(str(icons / "shadowdev-stopped.png"), "png", [], [])
    menu_entry.parent.mkdir(parents=True, exist_ok=True)
    menu_entry.write_text(f"""[Desktop Entry]
Type=Application
Name=ShadowDev
Comment=Start and stop ShadowDev, and open its page
Exec={me}
Icon={icon}
Terminal=false
Categories=Development;
StartupNotify=false
Actions=open;start;stop;

[Desktop Action open]
Name=Open ShadowDev
Exec={me} open

[Desktop Action start]
Name=Start server
Exec={me} start

[Desktop Action stop]
Name=Stop server
Exec={me} stop
""")
    autostart.parent.mkdir(parents=True, exist_ok=True)
    autostart.write_text(f"""[Desktop Entry]
Type=Application
Name=ShadowDev tray
Comment=ShadowDev's icon in the top bar
Exec={me}
Icon={icon}
Terminal=false
X-GNOME-Autostart-enabled=true
""")


def install() -> None:
    write_entries(ICONS, MENU_ENTRY, AUTOSTART, f'"{Path(__file__).resolve()}"', str(ICONS / "shadowdev.png"))
    print(f"installed: {MENU_ENTRY}, {AUTOSTART} (the icon starts at login)")


def package(dest: Path) -> None:
    """For the .deb: the same entries, system-wide, running the installed copy of this file."""
    write_entries(dest / "usr" / "share" / THEME_ICONS, dest / "usr/share/applications/shadowdev.desktop",
                  dest / "etc/xdg/autostart/shadowdev-tray.desktop", INSTALLED_TRAY, "shadowdev")


def remove() -> None:
    for path in (MENU_ENTRY, AUTOSTART, ICONS / "shadowdev.png", ICONS / "shadowdev-stopped.png"):
        path.unlink(missing_ok=True)
    print("removed the menu entry, the autostart entry and the icons")


# --- the icon: a StatusNotifierItem over D-Bus, its menu through libdbusmenu ----------------------------------

def tray() -> None:
    import gi
    gi.require_version("Dbusmenu", "0.4")
    from gi.repository import Dbusmenu, Gio, GLib

    if CHECKOUT and not (ICONS / "shadowdev.png").exists():
        install()
    where = addresses()
    loop = GLib.MainLoop()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    state = {"up": False, "busy": ""}  # busy: "starting", "stopping", or ""
    properties = {
        "Category": GLib.Variant("s", "ApplicationStatus"),
        "Id": GLib.Variant("s", "shadowdev"),
        "Title": GLib.Variant("s", "ShadowDev"),
        "Status": GLib.Variant("s", "Active"),
        "IconName": GLib.Variant("s", "shadowdev-stopped"),
        "IconThemePath": GLib.Variant("s", str(ICONS)),
        "ItemIsMenu": GLib.Variant("b", False),
        "Menu": GLib.Variant("o", MENU_PATH),
    }
    root = Dbusmenu.Menuitem.new()

    def item(label: str = "", act=None, separator: bool = False):
        entry = Dbusmenu.Menuitem.new()
        if separator:
            entry.property_set(Dbusmenu.MENUITEM_PROP_TYPE, Dbusmenu.CLIENT_TYPES_SEPARATOR)
        else:
            entry.property_set(Dbusmenu.MENUITEM_PROP_LABEL, label)
        if act:
            entry.connect("item-activated", lambda *_: act())
        elif not separator:
            entry.property_set_bool(Dbusmenu.MENUITEM_PROP_ENABLED, False)
        root.child_append(entry)
        return entry

    def in_background(work, *args) -> None:
        threading.Thread(target=work, args=args, daemon=True).start()

    def act(action: str) -> None:
        state["busy"] = "starting" if action == "start" else "stopping"
        show()

        def work() -> None:
            where.update(addresses())
            ok, said = start_or_stop(action, where)
            GLib.idle_add(finished, action, ok, said)

        in_background(work)

    def finished(action: str, ok: bool, said: str) -> bool:
        state["busy"] = ""
        if ok:
            notify("ShadowDev started" if action == "start" else "ShadowDev stopped", where["page"] if action == "start" else "")
        else:
            notify(f"ShadowDev could not {action}", said or f"run {RUN_IT} in a terminal to see why")
        refresh()
        return False

    def open_log() -> None:
        def work() -> None:
            where.update(addresses())
            if where["log"] and Path(where["log"]).exists():
                subprocess.Popen(["xdg-open", where["log"]], start_new_session=True)
            else:
                notify("No log yet today")

        in_background(work)

    def open_from_tray() -> None:  # starts the server first when it isn't running: "starting…" meanwhile
        if not state["up"] and not state["busy"]:
            state["busy"] = "starting"
            show()

        def work() -> None:
            where.update(addresses())  # .env may have been written or changed since the icon started
            open_page(where)
            GLib.idle_add(opened)

        in_background(work)

    def opened() -> bool:
        if state["busy"] == "starting":
            state["busy"] = ""
        refresh()
        return False

    item("Open ShadowDev", open_from_tray)
    item(separator=True)
    status = item("ShadowDev: checking…")
    starter = item("Start server", lambda: act("start"))
    stopper = item("Stop server (runs in progress finish first)", lambda: act("stop"))
    now = item("Stop now (stops runs in progress)", lambda: in_background(control, "now"))
    item("Open today's log", open_log)
    item(separator=True)
    item("Hide icon until next login (the server keeps running)", loop.quit)
    menu = Dbusmenu.Server.new(MENU_PATH)
    menu.set_root(root)

    def show() -> None:
        up, busy = state["up"], state["busy"]
        status.property_set(Dbusmenu.MENUITEM_PROP_LABEL,
                            f"ShadowDev: {busy}…" if busy else "ShadowDev: running" if up else "ShadowDev: stopped")
        starter.property_set_bool(Dbusmenu.MENUITEM_PROP_VISIBLE, not up and not busy)
        stopper.property_set_bool(Dbusmenu.MENUITEM_PROP_VISIBLE, up and not busy)
        now.property_set_bool(Dbusmenu.MENUITEM_PROP_VISIBLE, busy == "stopping")
        icon = "shadowdev" if up else "shadowdev-stopped"
        if properties["IconName"].get_string() != icon:
            properties["IconName"] = GLib.Variant("s", icon)
            bus.emit_signal(None, ITEM_PATH, "org.kde.StatusNotifierItem", "NewIcon", None)

    def refresh() -> bool:
        def ask() -> None:
            up = running(where["local"])
            GLib.idle_add(lambda: (state.update(up=up), show(), False)[-1])

        in_background(ask)
        return GLib.SOURCE_CONTINUE

    def on_get(_bus, _sender, _path, _interface, name):
        return properties.get(name)

    def on_call(_bus, _sender, _path, _interface, method, _params, invocation):
        if method in ("Activate", "SecondaryActivate"):  # a click on the icon
            open_from_tray()
        invocation.return_value(None)

    interface = Gio.DBusNodeInfo.new_for_xml(ITEM_XML).interfaces[0]
    register = getattr(bus, "register_object_with_closures2", bus.register_object)  # renamed in GLib 2.84
    register(ITEM_PATH, interface, on_call, on_get, None)

    def registered(connection, result) -> None:
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            print(f"the top bar refused the icon: {error.message}", file=sys.stderr)

    def announce(*_) -> None:  # again whenever the top bar's watcher (re)appears
        bus.call("org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher", "org.kde.StatusNotifierWatcher",
                 "RegisterStatusNotifierItem", GLib.Variant("(s)", (bus.get_unique_name(),)), None,
                 Gio.DBusCallFlags.NONE, -1, None, registered)

    def acquired(*_) -> None:
        Gio.bus_watch_name_on_connection(bus, "org.kde.StatusNotifierWatcher", Gio.BusNameWatcherFlags.NONE,
                                         announce, None)
        refresh()
        GLib.timeout_add_seconds(POLL_SECONDS, refresh)

    def lost(*_) -> None:  # the icon runs already: started from the app menu, it opens the page instead
        open_page(where)
        loop.quit()

    Gio.bus_own_name_on_connection(bus, BUS_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, acquired, lost)
    loop.run()


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "install":
        return install()
    if command == "remove":
        return remove()
    if command == "package" and len(sys.argv) == 3:
        return package(Path(sys.argv[2]))
    if command in ("start", "stop"):
        ok, said = start_or_stop(command, addresses())
        notify({"start": "ShadowDev started", "stop": "ShadowDev stopped"}[command] if ok
               else f"ShadowDev could not {command}", said)
        return
    if command == "open":
        return open_page(addresses())
    if command:
        sys.exit(__doc__)
    tray()


if __name__ == "__main__":
    main()
