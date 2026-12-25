#!/usr/bin/env bash
# Builds ShadowDev's .deb (`make deb`, and the release workflow on each vX.Y.Z tag) into dist/.
# Needs dpkg-deb and the system's python3 with GdkPixbuf (python3-gi, gir1.2-gdkpixbuf-2.0) for the icons.
#
# What it installs (deploy/README.md, Desktop):
#   /usr/lib/shadowdev/                         the code, .env.example and the tray
#   /usr/bin/shadowdev                          the command (python3 -m shadowdev)
#   /usr/lib/systemd/user/shadowdev.service     the server, started by the tray
#   /usr/share/applications, icons, /etc/xdg/autostart   the app menu entry, icons, the tray at login
# Settings and data stay in each user's ~/.config/shadowdev and ~/.local/share/shadowdev (config.places);
# removing the package leaves them.
set -euo pipefail
cd "$(dirname "$0")/../.."

version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
[[ -n "$version" ]] || { echo "no version in pyproject.toml" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
root="$work/shadowdev_${version}_all"
lib="$root/usr/lib/shadowdev"

mkdir -p "$lib/deploy/desktop" "$root/usr/bin" "$root/usr/lib/systemd/user" "$root/usr/share/doc/shadowdev" "$root/DEBIAN"
# The package's code only: no tests, .env, data/ or worktrees/, and no pyproject.toml, which marks a checkout.
tar -C . --exclude=__pycache__ -cf - shadowdev | tar -C "$lib" -xf -
install -m 644 .env.example "$lib/.env.example"
install -m 755 deploy/desktop/shadowdev-tray.py "$lib/deploy/desktop/shadowdev-tray.py"
install -m 755 deploy/deb/shadowdev "$root/usr/bin/shadowdev"
install -m 644 deploy/deb/shadowdev.service "$root/usr/lib/systemd/user/shadowdev.service"
install -m 644 LICENSE "$root/usr/share/doc/shadowdev/copyright"
/usr/bin/python3 deploy/desktop/shadowdev-tray.py package "$root"

cat > "$root/DEBIAN/control" <<CONTROL
Package: shadowdev
Version: $version
Architecture: all
Section: devel
Priority: optional
Maintainer: Majid Ali <majidaliqau@gmail.com>
Homepage: https://github.com/Majid-Ali-Watto/shadowdev
Installed-Size: $(du -sk "$root" | cut -f1)
Depends: python3 (>= 3.11), python3-cryptography, git, bubblewrap, util-linux, python3-gi, gir1.2-glib-2.0, gir1.2-dbusmenu-glib-0.4
Recommends: libnotify-bin, passt, xdg-utils
Description: Works on your Jira bugs and tasks with Claude Code, as you
 ShadowDev analyses a Jira issue assigned to you, changes the project's repos,
 runs their tests in a bubblewrap sandbox and opens a pull request with your
 own GitHub token. This package runs it on your desktop: an app menu entry and
 a tray icon start and stop the server and open its page. It needs the claude
 CLI (https://claude.com/claude-code) on PATH.
CONTROL
echo /etc/xdg/autostart/shadowdev-tray.desktop > "$root/DEBIAN/conffiles"

chmod -R u+rwX,go+rX,go-w "$root"  # whatever the umask: root-owned, readable by all
mkdir -p dist
dpkg-deb --root-owner-group --build "$root" "dist/shadowdev_${version}_all.deb"
