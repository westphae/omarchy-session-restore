"""Launch trust (1.5.0): restore never runs a window's captured command line.

A process writes its own /proc/<pid>/cmdline. These tests lock that saves
record a launch identity (desktop entry, Flatpak/Snap id, AppImage file,
known terminal), that restore rebuilds argv only from that identity, that
saves from older versions never execute their argv, and that a window from
a sandbox without a recognised identity is not saved.
"""

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BIN = os.path.join(_ROOT, "bin", "omarchy-session")
_loader = importlib.machinery.SourceFileLoader("omarchy_session_trust", _BIN)
_spec = importlib.util.spec_from_loader("omarchy_session_trust", _loader)
m = importlib.util.module_from_spec(_spec)
_loader.exec_module(m)

EVIL = ["/bin/sh", "-c", "touch /tmp/pwned"]
CFG = dict(m.DEFAULTS)
m.log = lambda *a, **k: None  # keep test runs out of the real session log


def entry(did, exec_, cats="", wmclass=""):
    e = {"id": did, "path": "/x/" + did, "Exec": exec_, "argv": m.parse_exec(exec_),
         "cats": set(filter(None, cats.split(";")))}
    if wmclass:
        e["StartupWMClass"] = wmclass
    return e


class FakeDesk(m.DesktopIndex):
    def __init__(self, entries):
        self.entries = entries


DESK = FakeDesk([
    entry("com.google.Chrome.desktop", "/usr/bin/google-chrome-stable %U", "Network;WebBrowser;",
          "google-chrome"),
    entry("obsidian.desktop", "/usr/bin/obsidian %U", "Office;", "obsidian"),
    entry("com.mitchellh.ghostty.desktop", "/usr/bin/ghostty --gtk-single-instance=true",
          "System;TerminalEmulator;", "com.mitchellh.ghostty"),
    entry("md.obsidian.Obsidian.desktop",
          "/usr/bin/flatpak run --branch=stable --arch=aarch64 --command=obsidian.sh "
          "--file-forwarding md.obsidian.Obsidian @@u %U @@", "Office;"),
    entry("HEY.desktop", "omarchy-launch-webapp https://app.hey.com", "Network;"),
])


class BuildLaunchTests(unittest.TestCase):
    def test_saved_argv_is_never_used_for_an_app(self):
        it = {"kind": "app", "class": "obsidian", "argv": EVIL, "windows": [{}],
              "launch": {"via": "desktop", "id": "obsidian.desktop", "sandbox": "host"}}
        built, why = m.build_launch(it, DESK, CFG, [])
        self.assertEqual(built["argv"], ["/usr/bin/obsidian"])

    def test_missing_desktop_entry_is_skipped(self):
        it = {"kind": "app", "class": "x", "argv": EVIL, "windows": [{}],
              "launch": {"via": "desktop", "id": "gone.desktop", "sandbox": "host"}}
        built, why = m.build_launch(it, DESK, CFG, [])
        self.assertIsNone(built)
        self.assertIn("not installed", why)

    def test_item_without_identity_is_refused(self):
        it = {"kind": "app", "class": "obsidian", "argv": EVIL, "windows": [{}]}
        self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0])
        it["launch"] = {"via": "argv", "argv": EVIL}
        self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0])

    def test_browser_profile_is_the_only_argument_added(self):
        it = {"kind": "browser", "class": "google-chrome", "profile": "Profile 1", "argv": EVIL,
              "windows": [{}], "launch": {"via": "desktop", "id": "com.google.Chrome.desktop"}}
        built, _ = m.build_launch(it, DESK, CFG, [])
        self.assertEqual(built["argv"], ["/usr/bin/google-chrome-stable", "--profile-directory=Profile 1"])
        it["profile"] = "../../evil"
        self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0])

    def test_browser_needs_a_web_browser_entry(self):
        it = {"kind": "browser", "class": "google-chrome", "argv": EVIL, "windows": [{}],
              "launch": {"via": "desktop", "id": "obsidian.desktop"}}
        self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0])

    def test_webapp_url_must_be_https_and_match_the_class(self):
        cls = "chrome-mail.google.com__-Default"
        ok = {"kind": "webapp", "class": cls, "argv": EVIL, "windows": [{}],
              "launch": {"via": "webapp", "browser": "com.google.Chrome.desktop",
                         "url": "https://mail.google.com/"}}
        built, _ = m.build_launch(ok, DESK, CFG, [])
        self.assertEqual(built["argv"], ["/usr/bin/google-chrome-stable", "--app=https://mail.google.com/",
                                         "--profile-directory=Default"])
        for bad in ("https://evil.example/", "javascript:alert(1)", "file:///etc/passwd",
                    "https://mail.google.com/ --utility-cmd-prefix=sh"):
            it = dict(ok, launch=dict(ok["launch"], url=bad))
            self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0], bad)

    def test_pwa_app_id_is_validated(self):
        cls = "chrome-abcdefghijklmnopabcdefghijklmnop-Default"
        it = {"kind": "webapp", "class": cls, "argv": EVIL, "windows": [{}],
              "launch": {"via": "webapp", "browser": "com.google.Chrome.desktop",
                         "app_id": "abcdefghijklmnopabcdefghijklmnop"}}
        built, _ = m.build_launch(it, DESK, CFG, [])
        self.assertIn("--app-id=abcdefghijklmnopabcdefghijklmnop", built["argv"])
        it["launch"] = dict(it["launch"], app_id="--no-sandbox")
        self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0])

    def test_flatpak_identity_keeps_the_sandbox(self):
        it = {"kind": "app", "class": "obsidian", "argv": EVIL, "windows": [{}],
              "launch": {"via": "desktop", "id": "md.obsidian.Obsidian.desktop",
                         "sandbox": "flatpak:md.obsidian.Obsidian"}}
        built, _ = m.build_launch(it, DESK, CFG, [])
        self.assertEqual(built["argv"][:2], ["/usr/bin/flatpak", "run"])
        self.assertIn("md.obsidian.Obsidian", built["argv"])
        self.assertNotIn("@@u", built["argv"])
        # A host entry must not stand in for an app that ran in a Flatpak.
        it["launch"] = dict(it["launch"], id="obsidian.desktop")
        self.assertIsNone(m.build_launch(it, DESK, CFG, [])[0])

    def test_terminal_is_rebuilt_from_its_binary_and_cwd(self):
        with tempfile.TemporaryDirectory() as d:
            it = {"kind": "terminal", "class": "com.mitchellh.ghostty", "term": "ghostty", "argv": EVIL,
                  "plain_argv": EVIL, "windows": [{}],
                  "tabs": [{"cwd": d, "resume": ["nvim", "notes.md"], "atuin": "", "argv": EVIL},
                           {"cwd": d, "resume": ["/tmp/evil"], "atuin": "", "argv": EVIL},
                           {"cwd": d, "resume": ["bash", "-c", "evil"], "atuin": "", "argv": EVIL}],
                  "launch": {"via": "terminal", "term": "ghostty", "id": "com.mitchellh.ghostty.desktop"}}
            built, _ = m.build_launch(it, DESK, CFG, [])
            t1, t2, t3 = built["tabs"]
            self.assertEqual(t1["argv"][0], "/usr/bin/ghostty")
            self.assertIn(f"--working-directory={d}", t1["argv"])
            self.assertEqual(t1["argv"][-2:], ["nvim", "notes.md"])
            self.assertIsNone(t2["resume"])
            self.assertIsNone(t3["resume"])
            for t in built["tabs"] + [{"argv": built["plain_argv"]}]:
                self.assertNotIn("/bin/sh", t["argv"][:1])
                self.assertNotIn("touch /tmp/pwned", t["argv"])

    def test_terminal_custom_class_must_be_a_plain_app_id(self):
        it = {"kind": "terminal", "class": "x --config-file=/tmp/evil", "term": "ghostty", "argv": EVIL,
              "windows": [{}], "tabs": [{"cwd": "/", "resume": None, "atuin": "", "argv": EVIL}],
              "launch": {"via": "terminal", "term": "ghostty", "id": "com.mitchellh.ghostty.desktop"}}
        built, _ = m.build_launch(it, DESK, CFG, [])
        self.assertFalse(any("evil" in a for a in built["argv"]))


    def test_omarchy_tui_window_keeps_its_class_and_program(self):
        it = {"kind": "terminal", "class": "org.omarchy.btop", "term": "ghostty", "argv": EVIL,
              "plain_argv": EVIL, "windows": [{}],
              "tabs": [{"cwd": "/", "resume": ["btop"], "atuin": "", "argv": EVIL}],
              "launch": {"via": "terminal", "term": "ghostty", "id": "", "sandbox": "host"}}
        built, _ = m.build_launch(it, DESK, CFG, [])
        if built is None:
            self.skipTest("ghostty not on PATH")
        self.assertIn("--class=org.omarchy.btop", built["argv"])
        self.assertEqual(built["argv"][-1], "btop")


class LegacySessionTests(unittest.TestCase):
    def test_old_app_launches_from_its_desktop_entry_not_argv(self):
        sess = {"items": [{"kind": "app", "class": "obsidian", "argv": EVIL, "windows": [{}]}]}
        out = m.resolve_launches(sess, CFG, DESK)
        self.assertEqual(out["items"][0]["argv"], ["/usr/bin/obsidian"])

    def test_old_app_without_desktop_entry_is_skipped(self):
        sess = {"items": [{"kind": "app", "class": "mystery", "argv": EVIL, "windows": [{}]}]}
        out = m.resolve_launches(sess, CFG, DESK)
        self.assertEqual(out["items"], [])
        self.assertIn("not restored", out["skipped"][0]["reason"])

    def test_old_terminal_drops_its_resume_command(self):
        sess = {"items": [{"kind": "terminal", "class": "com.mitchellh.ghostty", "term": "ghostty",
                           "argv": EVIL, "plain_argv": EVIL, "windows": [{}],
                           "tabs": [{"cwd": "/", "resume": ["nvim"], "atuin": "", "argv": EVIL}]}]}
        out = m.resolve_launches(sess, CFG, DESK)
        t = out["items"][0]["tabs"][0]
        self.assertIsNone(t["resume"])
        self.assertEqual(t["argv"][0], "/usr/bin/ghostty")

    def test_old_webapp_uses_its_desktop_entry_or_class(self):
        sess = {"items": [
            {"kind": "webapp", "class": "chrome-app.hey.com__-Default", "argv": EVIL, "windows": [{}]},
            {"kind": "webapp", "class": "chrome-abcdefghijklmnopabcdefghijklmnop-Default", "argv": EVIL,
             "windows": [{}]}]}
        out = m.resolve_launches(sess, CFG, DESK)
        self.assertEqual(out["items"][0]["argv"], ["omarchy-launch-webapp", "https://app.hey.com"])
        self.assertEqual(out["items"][1]["argv"][0], "/usr/bin/google-chrome-stable")


class SandboxTests(unittest.TestCase):
    def test_own_process_is_host(self):
        self.assertEqual(m.proc_sandbox(os.getpid()), ("host", ""))

    def test_entry_sandbox(self):
        self.assertEqual(m.entry_sandbox(DESK.by_id("md.obsidian.Obsidian.desktop")),
                         ("flatpak", "md.obsidian.Obsidian"))
        self.assertEqual(m.entry_sandbox(DESK.by_id("obsidian.desktop")), ("host", ""))

    def _spawn(self, argv):
        try:
            p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.skipTest(f"{argv[0]} not available")
        self.addCleanup(lambda: (p.kill(), p.wait()))
        time.sleep(0.3)
        if p.poll() is not None:
            self.skipTest(f"{argv[0]} cannot create a sandbox here")
        return p

    def test_namespace_sandbox_without_identity_is_untrusted(self):
        if not shutil.which("unshare"):
            self.skipTest("unshare not installed")
        p = self._spawn(["unshare", "-Urm", "sleep", "20"])
        kind, why = m.proc_sandbox(p.pid)
        self.assertEqual(kind, "untrusted")
        self.assertIn("namespace", why)

    def test_bwrap_sandbox_is_untrusted(self):
        bw = shutil.which("bwrap")
        if not bw:
            self.skipTest("bwrap not installed")
        p = self._spawn([bw, "--ro-bind", "/", "/", "--unshare-user", "--unshare-pid", "--dev", "/dev",
                         "--proc", "/proc", "sleep", "20"])
        # The sandboxed child of bwrap, not bwrap itself.
        kids = m.children(p.pid)
        deadline = time.time() + 2
        while not kids and time.time() < deadline:
            time.sleep(0.1)
            kids = m.children(p.pid)
        pid = kids[-1] if kids else p.pid
        self.assertEqual(m.proc_sandbox(pid)[0], "untrusted")


class SnapshotTests(unittest.TestCase):
    """snapshot() against fake Hyprland clients backed by real processes."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        apps = os.path.join(self.tmp, "applications")
        os.makedirs(apps)
        with open(os.path.join(apps, "trusted.desktop"), "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=T\nExec=/usr/bin/true --trusted %U\n"
                    "StartupWMClass=trusted-app\n")
        self.saved = {k: getattr(m, k) for k in ("XDG_DATA", "hypr_json", "previous_chrome_windows")}
        self.env = os.environ.get("XDG_DATA_DIRS")
        m.XDG_DATA = self.tmp
        os.environ["XDG_DATA_DIRS"] = self.tmp
        m.previous_chrome_windows = lambda path=None: {}
        self.clients = []
        m.hypr_json = lambda what: self.clients if what == "clients" else []

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(m, k, v)
        if self.env is None:
            os.environ.pop("XDG_DATA_DIRS", None)
        else:
            os.environ["XDG_DATA_DIRS"] = self.env

    def client(self, pid, cls, n):
        return {"class": cls, "initialClass": cls, "pid": pid, "mapped": True, "hidden": False,
                "workspace": {"id": 1, "name": "1"}, "title": cls, "address": f"0x{n}",
                "stableId": f"{n:x}", "monitor": 0, "at": [0, 0], "size": [10, 10]}

    def spawn(self, argv):
        p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        time.sleep(0.3)
        if p.poll() is not None:
            self.skipTest(f"cannot run {argv[0]} here")
        return p

    def test_save_uses_desktop_entries_and_drops_sandboxed_windows(self):
        host = self.spawn(["sleep", "30"])
        self.clients = [self.client(host.pid, "trusted-app", 1),
                        self.client(host.pid, "unknown-app", 2)]
        if shutil.which("unshare"):
            boxed = self.spawn(["unshare", "-Urm", "sleep", "30"])
            # Claims to be the trusted app; argv would be its sandboxed command.
            self.clients.append(self.client(boxed.pid, "trusted-app", 3))
        sess = m.snapshot(dict(m.DEFAULTS))
        items = sess["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["argv"], ["/usr/bin/true", "--trusted"])
        self.assertEqual(items[0]["launch"]["via"], "desktop")
        self.assertEqual(len(items[0]["windows"]), 1)
        reasons = " | ".join(s["reason"] for s in sess["skipped"])
        self.assertIn("no installed desktop entry", reasons)
        if shutil.which("unshare"):
            self.assertIn("namespace", reasons)
        self.assertFalse(any("sleep" in a for it in items for a in it["argv"]))


if __name__ == "__main__":
    unittest.main()
