"""The sandbox's own rules: package caches per project, the git dirs it mounts, the resource caps (through
systemd when it can give a scope, and nothing when it can't), tmpfs sizes where bwrap has them, and that
every caller passes the config (a sandbox is never skipped for lack of one)."""
import dataclasses
import http.server
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from shadowdev import config as settings
from shadowdev.automation import agent, gitops, sandbox, verify
from shadowdev.automation.cancel import Cancelled, CancelToken
from tests.helpers import make_cfg


class CachesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = make_cfg(self.tmp, sandbox_caches=(".npm",))
        for run in ("1-PROJ-1", "2-PROJ-1"):
            (self.cfg.worktree_root / run / "app").mkdir(parents=True)

    def test_each_project_gets_its_own_cache_folder(self):
        cwd = self.cfg.worktree_root / "1-PROJ-1" / "app"
        ok, output = verify.run_command(cwd, 'echo poisoned > "$HOME/.npm/marker"', self.cfg, "test command")
        self.assertTrue(ok, output)
        self.assertTrue((self.cfg.cache_root / "1" / ".npm" / "marker").exists())
        other = self.cfg.worktree_root / "2-PROJ-1" / "app"
        ok, output = verify.run_command(other, 'ls "$HOME/.npm" && cat "$HOME/.npm/marker"; true', self.cfg, "test command")
        self.assertNotIn("poisoned", output)  # the other project's commands never see it
        self.assertFalse((self.cfg.cache_root / "2" / ".npm" / "marker").exists())

    def test_a_command_writes_only_its_own_folders_and_reads_the_rest_of_the_run(self):
        workspace = self.cfg.worktree_root / "1-PROJ-1"
        (workspace / "web").mkdir()
        (workspace / "web" / "x.js").write_text("clean\n")
        scratch = self.cfg.worktree_root / "1-PROJ-1.shadowdev"
        (scratch / "reports" / "app").mkdir(parents=True)
        (scratch / "app.index").write_text("index\n")
        (scratch / "baseline" / "app").mkdir(parents=True)
        command = ("echo mine > mine.txt && echo r > ../../1-PROJ-1.shadowdev/reports/app/r.xml && cat ../web/x.js; "
                   "echo planted > ../web/x.js; ln -sf /etc/passwd ../../1-PROJ-1.shadowdev/app.index; "
                   "ln -s /tmp ../../1-PROJ-1.shadowdev/reports/elsewhere; true")
        ok, output = verify.run_command(workspace / "app", command, self.cfg, "test command", writable=[scratch / "reports" / "app"])
        self.assertIn("clean", output)  # the other clone is readable, not writable
        self.assertEqual((workspace / "web" / "x.js").read_text(), "clean\n")
        self.assertTrue((workspace / "app" / "mine.txt").exists())
        self.assertTrue((scratch / "reports" / "app" / "r.xml").exists())  # its report folder is writable
        self.assertFalse((scratch / "app.index").is_symlink())  # where ShadowDev writes, nothing is planted
        self.assertFalse((scratch / "reports" / "elsewhere").exists())
        # A baseline worktree's command writes in it, and not beside it.
        verify.run_command(scratch / "baseline" / "app", "echo b > b.txt; echo x > ../x.txt; true", self.cfg, "baseline")
        self.assertTrue((scratch / "baseline" / "app" / "b.txt").exists())
        self.assertFalse((scratch / "baseline" / "x.txt").exists())

    def test_a_run_folder_name_gives_its_projects_key(self):
        self.assertEqual(sandbox.cache_key(Path("/w/12-MAR-1")), "12")
        self.assertIsNone(sandbox.cache_key(Path("/w/MAR-1")))  # not a run of a project

    def test_a_command_outside_any_run_gets_no_cache_and_nothing_writable(self):
        outside = Path(tempfile.mkdtemp())
        argv = sandbox.wrap_command("true", self.cfg, outside)
        self.assertNotIn(str(self.cfg.cache_root), " ".join(argv))
        self.assertNotIn("--bind", argv)

    def test_the_git_dirs_of_a_run_are_mounted_read_only_at_their_own_path_and_in_the_clone(self):
        workspace = self.cfg.worktree_root / "1-PROJ-1"
        gits = gitops.gitdirs_of(workspace)
        (gits / "app").mkdir(parents=True)
        mounts = sandbox.git_mounts(workspace)
        self.assertIn((gits / "app", gits / "app"), mounts)
        self.assertIn((gits / "app", workspace / "app" / ".git"), mounts)  # only for a clone that exists
        self.assertEqual(sandbox.git_mounts(self.cfg.worktree_root / "9-PROJ-1"), [])


class MachineTest(unittest.TestCase):
    """What of the machine a command can see and reach."""

    def setUp(self):
        self.cfg = make_cfg(Path(tempfile.mkdtemp()))
        self.app = self.cfg.worktree_root / "1-PROJ-1" / "app"
        self.app.mkdir(parents=True)

    def run_in(self, command, **overrides):
        return verify.run_command(self.app, command, dataclasses.replace(self.cfg, **overrides), "test command")[1].strip()

    def service(self) -> int:
        """Something that listens on this machine's localhost, like a dev database."""
        server = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    CONNECT = ("python3 -c 'import socket,sys\ntry: socket.create_connection((\"127.0.0.1\", {}), 5); print(\"reached\")\n"
               "except OSError: print(\"refused\")'")

    def test_logs_mail_other_drives_and_other_homes_are_empty(self):
        for own_network in (False, True):
            if own_network and not sandbox._pasta_works():
                continue
            with mock.patch.object(sandbox, "_pasta_works", return_value=own_network):
                self.assertEqual(self.run_in("ls -A /var/log /var/backups /mnt /media /root 2>/dev/null | grep -v :$ | grep ."), "")
                # Only the names of other homes are left.
                self.assertEqual(self.run_in('for d in /home/*; do case $d in "$HOME"|/home/linuxbrew) ;; *) ls -A "$d";; esac; done'), "")

    def test_the_sandboxs_own_messages_are_not_in_a_commands_output_unless_it_never_ran(self):
        noisy = ["sh", "-c", 'echo "no IPv6" >&2; exec "$@"', "sh"]
        with mock.patch.object(sandbox, "limits_prefix", return_value=noisy):
            self.assertEqual(self.run_in("echo out; echo err >&2; echo out2; exit 1"), "out\nerr\nout2")
            self.assertEqual(self.run_in("exit 1"), "")  # it failed without a word, like grep
        broken = ["sh", "-c", 'echo "cannot start" >&2; exit 1', "sh"]
        with mock.patch.object(sandbox, "limits_prefix", return_value=broken):
            self.assertEqual(self.run_in("echo out"), "cannot start")

    def test_this_machines_services_are_out_of_reach_but_the_ports_allowed(self):
        if not sandbox._pasta_works():
            self.skipTest("pasta (the passt package) is not installed here, or may not run")
        port, other = self.service(), self.service()
        self.assertEqual(self.run_in(self.CONNECT.format(port)), "refused")
        self.assertEqual(self.run_in(self.CONNECT.format(port), sandbox_host_ports=(port,)), "reached")
        self.assertEqual(self.run_in(self.CONNECT.format(other), sandbox_host_ports=(port,)), "refused")
        self.assertEqual(self.run_in(self.CONNECT.format(port), sandbox_host_ports=settings.ALL_PORTS), "reached")
        # Its own localhost works, and it is the same user, not root (which Postgres and Chromium refuse).
        self.assertEqual(self.run_in("python3 -c 'import socket\ns = socket.create_server((\"127.0.0.1\", 0))\n"
                                     "socket.create_connection(s.getsockname()); print(\"ok\")'; id -u; touch mine"),
                         f"ok\n{os.getuid()}")
        self.assertEqual((self.app / "mine").stat().st_uid, os.getuid())

    def test_a_stopped_command_in_its_own_network_is_killed(self):
        if not sandbox._pasta_works():
            self.skipTest("pasta (the passt package) is not installed here, or may not run")
        token = CancelToken()
        threading.Timer(1, token.cancel).start()
        with self.assertRaises(Cancelled):
            verify.run_command(self.app, "for i in $(seq 200); do date +%N > beat; sleep 0.05; done", self.cfg, "test command", token)
        time.sleep(0.3)
        last = (self.app / "beat").read_text()
        time.sleep(0.3)
        self.assertEqual((self.app / "beat").read_text(), last)

    def test_killing_a_command_kills_what_its_first_process_started_itself(self):
        # As pasta under its AppArmor profile: it can't take its child down with it, which keeps the output open.
        proc = sandbox.Process(["sh", "-c", "sleep 20 & echo started; wait"], stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        self.assertEqual(proc.stdout.readline(), b"started\n")
        started = time.monotonic()
        proc.kill()
        self.assertEqual(proc.stdout.read(), b"")  # returns once nothing holds it
        self.assertLess(time.monotonic() - started, 5)
        proc.wait()
        proc.kill()  # again, once it ended: nothing

    def test_without_pasta_the_server_does_not_start_unless_that_was_chosen(self):
        with mock.patch.object(sandbox, "_pasta_works", return_value=False):
            with mock.patch.object(Path, "exists", return_value=False), self.assertRaisesRegex(SystemExit, "passt"):
                sandbox.probe(self.cfg)
            sandbox.probe(dataclasses.replace(self.cfg, sandbox_host_ports=settings.ALL_PORTS))

    def test_this_machines_other_networks_are_out_of_reach(self):
        if not sandbox._pasta_works():
            self.skipTest("pasta (the passt package) is not installed here, or may not run")
        connect = ("python3 -c 'import socket\ntry: socket.create_connection((\"203.0.113.1\", 80), 5)\n"
                   "except OSError as e: print(e.strerror)'; ip route del unreachable 203.0.113.0/24 2>/dev/null && echo removed")
        with mock.patch.object(sandbox, "host_networks", return_value=["203.0.113.0/24", "2001:db8::/64"]):
            self.assertEqual(self.run_in(connect), "No route to host")

    def test_the_networks_are_those_of_its_bridges_and_its_own_addresses(self):
        def address(ip, prefix, scope="global"):
            return {"local": ip, "prefixlen": prefix, "scope": scope}
        links = [{"ifname": "lo", "addr_info": [address("127.0.0.1", 8, "host")]},
                 {"ifname": "wifi0", "addr_info": [address("192.168.1.7", 24), address("fe80::1", 64, "link")]},
                 {"ifname": "docker0", "addr_info": [address("172.17.0.1", 16)]},
                 {"ifname": "br0", "addr_info": [address("10.0.0.5", 24)]}]

        def ip(argv, **_):
            out = links if argv[-1] == "address" else [{"dst": "default", "dev": "br0"}] if "-4" in argv else []
            return subprocess.CompletedProcess(argv, 0, json.dumps(out).encode())
        with mock.patch.object(sandbox.subprocess, "run", ip), \
                mock.patch.object(Path, "exists", lambda path: path.parts[-2] in ("docker0", "br0")):
            self.assertEqual(sandbox.host_networks(), ["10.0.0.5/32", "172.17.0.0/16", "192.168.1.7/32"])

    def test_the_ports_come_from_the_environment(self):
        self.assertEqual(settings._ports(None), ())
        self.assertEqual(settings._ports(" 5432, 6379,"), (5432, 6379))
        self.assertEqual(settings._ports("All"), settings.ALL_PORTS)
        for bad in ("0", "70000", "redis", "5432-5440", "²"):
            with self.assertRaises(SystemExit):
                settings._ports(bad)


class LimitsTest(unittest.TestCase):
    def test_without_systemd_a_scope_there_is_no_limit_and_nothing_fails(self):
        cfg = make_cfg(Path(tempfile.mkdtemp()))
        with mock.patch.object(sandbox, "_scope_works", return_value=False):
            self.assertEqual(sandbox.limits_prefix(cfg), [])
            ok, output = verify.run_command(Path(tempfile.mkdtemp()), "echo still-runs", cfg, "test command")
        self.assertTrue(ok, output)
        self.assertIn("still-runs", output)

    def test_a_limit_of_zero_is_off(self):
        cfg = make_cfg(Path(tempfile.mkdtemp()), sandbox_memory_mb=0, sandbox_tasks_max=0)
        with mock.patch.object(sandbox, "_scope_works", return_value=True):
            self.assertEqual(sandbox.limits_prefix(cfg), [])

    def test_a_command_runs_in_a_scope_with_its_memory_cap_when_systemd_gives_one(self):
        if not sandbox._scope_works():
            self.skipTest("systemd gives no user scope here")
        cfg = make_cfg(Path(tempfile.mkdtemp()), sandbox_memory_mb=512, sandbox_tasks_max=64)
        command = 'cat "/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.max"'
        ok, output = verify.run_command(Path(tempfile.mkdtemp()), command, cfg, "test command")
        self.assertTrue(ok, output)
        self.assertEqual(output.strip(), str(512 * 1024**2))

    def test_the_limit_prefix_runs_the_command_outside_the_sandbox(self):
        cfg = make_cfg(Path(tempfile.mkdtemp()))
        with mock.patch.object(sandbox, "_scope_works", return_value=True):
            argv = sandbox.limits_prefix(cfg)
        self.assertEqual(argv[:4], ["systemd-run", "--user", "--scope", "--quiet"])
        self.assertIn("MemoryMax=4096M", argv)
        self.assertIn("TasksMax=2048", argv)
        self.assertIn(f"RuntimeMaxSec={cfg.claude_timeout_seconds + 60}", argv)  # ends what a killed server left

    def test_the_bus_is_unset_inside_the_sandbox(self):
        cfg = make_cfg(Path(tempfile.mkdtemp()))
        argv = sandbox.wrap(["true"], cfg, [])
        for name in sandbox.BUS_ENV:
            self.assertEqual(argv[argv.index(name) - 1], "--unsetenv")


class TmpfsSizeTest(unittest.TestCase):
    def setUp(self):
        sandbox.bwrap_supports_size.cache_clear()
        self.addCleanup(sandbox.bwrap_supports_size.cache_clear)

    def version(self, text):
        with mock.patch.object(sandbox.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, text, "")):
            sandbox.bwrap_supports_size.cache_clear()
            return sandbox.bwrap_supports_size()

    def test_bwrap_ten_and_later_size_the_tmpfs_others_do_not(self):
        self.assertFalse(self.version("bubblewrap 0.8.0\n"))  # Docker's bookworm
        self.assertTrue(self.version("bubblewrap 0.10.0\n"))
        self.assertTrue(self.version("bubblewrap 0.11.1\n"))
        self.assertFalse(self.version(""))

    def test_the_tmpfs_gets_its_size_only_when_bwrap_takes_one(self):
        cfg = make_cfg(Path(tempfile.mkdtemp()), sandbox_tmp_mb=100)
        with mock.patch.object(sandbox, "bwrap_supports_size", return_value=True):
            argv = sandbox.wrap(["true"], cfg, [])
        tmp = argv.index("/tmp")  # noqa: S108 (a bwrap argument, not a file)
        self.assertEqual(argv[tmp - 3:tmp], ["--size", str(100 * 1024**2), "--tmpfs"])
        with mock.patch.object(sandbox, "bwrap_supports_size", return_value=False):
            argv = sandbox.wrap(["true"], cfg, [])
        self.assertNotIn("--size", argv)


class RequiredConfigTest(unittest.TestCase):
    def test_claude_is_never_started_without_its_config(self):
        with self.assertRaises(TypeError):
            agent.ClaudeSession(Path(tempfile.mkdtemp()), {"CLAUDE_CONFIG_DIR": "x"})  # no cfg: no sandbox, refused
        with self.assertRaises(TypeError):
            agent.check_token("sk-ant-oat01-x", Path(tempfile.mkdtemp()))

    def test_limits_from_the_environment_are_whole_numbers(self):
        self.assertEqual(settings._cap(None, 4096, "SANDBOX_MEMORY_MB"), 4096)
        self.assertEqual(settings._cap("0", 4096, "SANDBOX_MEMORY_MB"), 0)
        with self.assertRaises(SystemExit):
            settings._cap("4G", 4096, "SANDBOX_MEMORY_MB")


if __name__ == "__main__":
    unittest.main()
