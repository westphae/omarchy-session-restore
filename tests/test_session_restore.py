"""Matching, Chrome-session snapshot, and layout-order helpers.

These do not talk to Hyprland. They lock the restore behavior that failed on
a two-profile Chrome desk: titles that move, one profile stealing the other's
windows, and a clean exit that must be allowed to put the pre-logout session
back.
"""

import importlib.machinery
import importlib.util
import json
import os
import resource
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BIN = os.path.join(_ROOT, "bin", "omarchy-session")
_loader = importlib.machinery.SourceFileLoader("omarchy_session", _BIN)
_spec = importlib.util.spec_from_loader("omarchy_session", _loader)
m = importlib.util.module_from_spec(_spec)
_loader.exec_module(m)

GMAIL = "Inbox (345) - alice@example.com - Gmail - Google Chrome"
GMAIL_SHORT = "Gmail - Google Chrome"
WORKMAIL = "Inbox (1,811) - bob@example.org - Example Corp Mail - Google Chrome"
JLCPCB = "PCB Prototype & PCB Fabrication Manufacturer - JLCPCB - Google Chrome"
JLCPCB_SHORT = "JLCPCB - Google Chrome"
YOUTUBE = "SpaceX conducts Static Fire of Booster 22 - YouTube - Google Chrome"
MONITOR = "monitor - Google Chrome"
AGENDA = "agenda - Google Chrome"


class TitleMatchTests(unittest.TestCase):
    def test_unread_count_does_not_change_the_window(self):
        other = "Inbox (2) - alice@example.com - Gmail - Google Chrome"
        self.assertEqual(m.title_similarity(GMAIL, other), 1.0)

    def test_short_site_title_matches_the_full_one(self):
        self.assertGreaterEqual(m.title_similarity(JLCPCB, JLCPCB_SHORT), m._TITLE_ACCEPT)
        self.assertGreaterEqual(m.title_similarity(MONITOR, "monitor - Google Chrome"), 1.0)

    def test_two_inboxes_do_not_cross(self):
        self.assertLess(m.title_similarity(GMAIL, WORKMAIL), m._TITLE_ACCEPT)
        self.assertFalse(m.only_candidate_match(WORKMAIL, GMAIL_SHORT))

    def test_loading_gmail_title_matches_only_when_it_is_the_last_window(self):
        self.assertLess(m.title_similarity(GMAIL, GMAIL_SHORT), m._TITLE_ACCEPT)
        self.assertTrue(m.only_candidate_match(GMAIL, GMAIL_SHORT))
        saved = [{"title": GMAIL, "workspace": 5}, {"title": YOUTUBE, "workspace": 5},
                 {"title": JLCPCB, "workspace": 4}]
        clients = [{"title": GMAIL_SHORT, "profile": "Default", "address": "a"}]
        pairs, notes = m.match_saved_windows(saved, clients, "Default")
        self.assertEqual(pairs, [])
        self.assertEqual(len(notes), 3)
        pairs, notes = m.match_saved_windows(
            [{"title": GMAIL, "workspace": 5}], clients, "Default")
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][0], 0)
        self.assertEqual(notes, [])

    def test_profiles_do_not_take_each_others_windows(self):
        saved = [{"title": GMAIL, "workspace": 5}, {"title": JLCPCB, "workspace": 4}]
        clients = [
            {"title": WORKMAIL, "profile": "Profile 1", "address": "p1"},
            {"title": JLCPCB, "profile": "Default", "address": "jlc"},
            {"title": GMAIL, "profile": "Default", "address": "gm"},
        ]
        pairs, notes = m.match_saved_windows(saved, clients, "Default")
        got = {clients[ci]["address"] for _wi, ci, _s in pairs}
        self.assertEqual(got, {"jlc", "gm"})
        self.assertEqual(notes, [])
        work_saved = [{"title": WORKMAIL, "workspace": 2}, {"title": MONITOR, "workspace": 2},
                          {"title": AGENDA, "workspace": 1}]
        pairs, notes = m.match_saved_windows(work_saved, clients, "Profile 1")
        self.assertEqual(len(pairs), 1)
        self.assertEqual(clients[pairs[0][1]]["address"], "p1")
        self.assertEqual(len(notes), 2)

    def test_same_desk_as_the_reboot_log(self):
        """Second login: five Chrome titles came back; Gmail was still 'Gmail'."""
        default = [
            {"title": "TIDAL - Google Chrome", "workspace": 5},
            {"title": GMAIL, "workspace": 5},
            {"title": JLCPCB, "workspace": 4},
        ]
        clients = [
            {"title": "TIDAL - Google Chrome", "profile": "Default", "address": "t"},
            {"title": GMAIL_SHORT, "profile": "Default", "address": "g"},
            {"title": JLCPCB_SHORT, "profile": "Default", "address": "j"},
            {"title": WORKMAIL, "profile": "Profile 1", "address": "d"},
            {"title": MONITOR, "profile": "Profile 1", "address": "m"},
            {"title": AGENDA, "profile": "Profile 1", "address": "a"},
        ]
        pairs, notes = m.match_saved_windows(default, clients, "Default")
        self.assertEqual(notes, [])
        self.assertEqual({clients[ci]["address"] for _w, ci, _s in pairs}, {"t", "g", "j"})


class LeftoverClaimTests(unittest.TestCase):
    def test_finished_profile_does_not_claim_the_other_profiles_windows(self):
        clients = [
            {"address": "mine", "class": "google-chrome", "profile": "Profile 1"},
            {"address": "other", "class": "google-chrome", "profile": "Default"},
            {"address": "unknown", "class": "google-chrome", "profile": ""},
            {"address": "term", "class": "ghostty", "profile": ""},
        ]
        claimed = m.leftover_claim_ids("Profile 1", "google-chrome", True, clients)
        self.assertEqual(claimed, ["mine"])

    def test_last_group_can_claim_an_unknown_window(self):
        clients = [{"address": "unknown", "class": "google-chrome", "profile": ""}]
        claimed = m.leftover_claim_ids("Default", "google-chrome", False, clients)
        self.assertEqual(claimed, ["unknown"])


class LayoutOrderTests(unittest.TestCase):
    def test_column_groups_and_inversions(self):
        groups = m.column_groups([("a", 12), ("b", 20), ("c", 1727)])
        self.assertEqual([[i for i, _x in g] for g in groups], [["a", "b"], ["c"]])
        desired = ["a", "b", "c"]
        self.assertEqual(m.inversion_index(["c", "a", "b"], desired), 0)
        self.assertIsNone(m.inversion_index(desired, desired))

    def test_session_stamp_is_newer_than_any_existing_file(self):
        self.assertEqual(m.next_session_stamp(["Session_10", "Tabs_12", "notes"]), 13)
        self.assertEqual(m.next_session_stamp([]), 1)


class ChromeSessionSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ud = os.path.join(self.tmp, "google-chrome")
        self.prof = "Default"
        self.sessions = os.path.join(self.ud, self.prof, "Sessions")
        os.makedirs(self.sessions)
        self.side = m.chrome_sidecar_dir(self.ud, self.prof)
        self.addCleanup(shutil.rmtree, self.side, True)

    def _prefs(self, exit_type, clean):
        with open(os.path.join(self.ud, self.prof, "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": exit_type, "exited_cleanly": clean}}, f)

    def _sidecar(self, payload=b"SNSS-full-session"):
        os.makedirs(self.side, mode=0o700, exist_ok=True)
        with open(os.path.join(self.side, "Session"), "wb") as f:
            f.write(payload)
        with open(os.path.join(self.side, "Tabs"), "wb") as f:
            f.write(b"SNSS-tabs")

    def test_clean_exit_installs_a_newer_snapshot_and_keeps_the_old_file(self):
        with open(os.path.join(self.sessions, "Session_10"), "wb") as f:
            f.write(b"SNSS-collapsed")
        with open(os.path.join(self.sessions, "Tabs_10"), "wb") as f:
            f.write(b"SNSS-collapsed-tabs")
        self._prefs("Crashed", False)
        self._sidecar()
        ok, why = m.install_chromium_session(self.ud, self.prof, running=False, enabled=True)
        self.assertFalse(ok)
        self.assertEqual(why, "crashed-exit")
        self.assertFalse(os.path.exists(os.path.join(self.sessions, "Session_11")))

        self._prefs("Normal", True)
        ok, why = m.install_chromium_session(self.ud, self.prof, running=True, enabled=True)
        self.assertEqual((ok, why), (False, "already-running"))

        ok, why = m.install_chromium_session(self.ud, self.prof, running=False, enabled=False)
        self.assertEqual((ok, why), (False, "disabled"))

        ok, why = m.install_chromium_session(self.ud, self.prof, running=False, enabled=True)
        self.assertEqual((ok, why), (True, "installed"))
        installed = os.path.join(self.sessions, "Session_11")
        with open(installed, "rb") as f:
            data = f.read()
        self.assertEqual(data, b"SNSS-full-session")
        with open(os.path.join(self.sessions, "Tabs_11"), "rb") as f:
            self.assertEqual(f.read(), b"SNSS-tabs")
        with open(os.path.join(self.sessions, "Session_10"), "rb") as f:
            self.assertEqual(f.read(), b"SNSS-collapsed")
        self.assertEqual(os.stat(installed).st_mode & 0o777, 0o600)

    def test_save_copies_the_newest_snss_pair(self):
        with open(os.path.join(self.sessions, "Session_1"), "wb") as f:
            f.write(b"SNSS-old")
        with open(os.path.join(self.sessions, "Session_9"), "wb") as f:
            f.write(b"SNSS-current")
        with open(os.path.join(self.sessions, "Tabs_9"), "wb") as f:
            f.write(b"SNSS-current-tabs")
        with open(os.path.join(self.sessions, "Session_broken"), "wb") as f:
            f.write(b"nope")
        argv = ["google-chrome", "--user-data-dir=" + self.ud, "--profile-directory=Default"]
        m.copy_chromium_sessions({
            "items": [{"kind": "browser", "profile": "Default", "argv": argv}],
        })
        with open(os.path.join(self.side, "Session"), "rb") as f:
            self.assertEqual(f.read(), b"SNSS-current")
        with open(os.path.join(self.side, "Tabs"), "rb") as f:
            self.assertEqual(f.read(), b"SNSS-current-tabs")

    def test_restore_flag_is_added_for_chromium_only(self):
        argv = m.with_restore_last_session(["/usr/bin/google-chrome-stable", "--profile-directory=Default"])
        self.assertIn("--restore-last-session", argv)
        again = m.with_restore_last_session(argv)
        self.assertEqual(again.count("--restore-last-session"), 1)
        ff = m.with_restore_last_session(["firefox"])
        self.assertNotIn("--restore-last-session", ff)


class NamePlacementTests(unittest.TestCase):
    def test_xdg_tag_identifies_the_window_across_a_title_change(self):
        saved = {"title": "Inbox (345) - me - Gmail", "xdg_tag": "mail-main", "initial_title": ""}
        live = {"title": "Gmail", "xdgTag": "mail-main", "initialTitle": "Google Chrome"}
        self.assertEqual(m.window_name_score(saved, live), 1.0)

    def test_loading_name_is_taken_only_for_the_last_window_of_that_profile(self):
        saved = [
            {"class": "google-chrome", "profile": "Default", "title": GMAIL,
             "initial_title": "", "xdg_tag": "", "workspace": 5, "ws_name": "5"},
            {"class": "google-chrome", "profile": "Default", "title": YOUTUBE,
             "initial_title": "", "xdg_tag": "", "workspace": 5, "ws_name": "5"},
        ]
        clients = [
            {"class": "google-chrome", "profile": "Default", "title": GMAIL_SHORT,
             "initialTitle": "Google Chrome", "xdgTag": ""},
            {"class": "google-chrome", "profile": "Profile 1", "title": WORKMAIL,
             "initialTitle": WORKMAIL, "xdgTag": ""},
        ]
        pairs = m.match_windows_by_name(saved, clients)
        self.assertEqual(pairs, [])
        pairs = m.match_windows_by_name(saved[:1], clients[:1])
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][0], 0)

    def test_rule_uses_the_window_name_and_escapes_it(self):
        sess = {"items": [{
            "class": "google-chrome",
            "windows": [
                {"title": "Inbox (1) - a+b", "initial_title": "", "xdg_tag": "",
                 "workspace": 4, "ws_name": "4"},
                {"title": "Inbox (1) - a+b", "initial_title": "", "xdg_tag": "",
                 "workspace": 3, "ws_name": "3"},
                {"title": "TIDAL - Google Chrome", "initial_title": "TIDAL - Google Chrome",
                 "xdg_tag": "", "workspace": 5, "ws_name": "5"},
            ],
        }]}
        specs = m.name_rule_specs(sess)
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]["workspace"], "5")
        self.assertEqual(specs[0]["field"], "initial_title")
        lua = m.lua_window_rule(specs[0])
        self.assertIn("initial_title", lua)
        self.assertIn("5 silent", lua)
        self.assertIn(m.title_regex("TIDAL - Google Chrome"), lua)
        self.assertNotIn("a+b", lua)
        self.assertNotIn("notify-send", lua)

    def test_session_ended_reboot_still_installs_the_snapshot(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ud = os.path.join(tmp, "google-chrome")
        sessions = os.path.join(ud, "Default", "Sessions")
        os.makedirs(sessions)
        side = m.chrome_sidecar_dir(ud, "Default")
        self.addCleanup(shutil.rmtree, side, True)
        os.makedirs(side, mode=0o700, exist_ok=True)
        with open(os.path.join(side, "Session"), "wb") as f:
            f.write(b"SNSS-ended")
        with open(os.path.join(side, "Tabs"), "wb") as f:
            f.write(b"SNSS-tabs")
        with open(os.path.join(ud, "Default", "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": "SessionEnded", "exited_cleanly": False}}, f)
        ok, why = m.install_chromium_session(ud, "Default", running=False, enabled=True)
        self.assertEqual((ok, why), (True, "installed"))
        with open(os.path.join(sessions, "Session_1"), "rb") as f:
            self.assertEqual(f.read(), b"SNSS-ended")


class RebootLogTests(unittest.TestCase):
    """The 2026-10-31 reboot: titles matched and were still dropped."""

    CHROME = (
        "/usr/bin/google-chrome-stable --disable-accelerated-video-decode "
        "--profile-directory=Profile 1 --restore-last-session"
    )

    def test_joined_cmdline_keeps_profile_1(self):
        argv = m.split_joined_argv(self.CHROME)
        self.assertIn("--profile-directory=Profile 1", argv)
        self.assertEqual(m.profile_from_argv(argv), "Profile 1")
        self.assertNotIn("--profile-directory=Profile", argv)

    def test_shared_process_profile_is_unknown_when_two_profiles_are_saved(self):
        self.assertEqual(m.client_profile("Profile 1", "google-chrome", ["Default", "Profile 1"]), "")
        self.assertEqual(m.client_profile("Profile", "google-chrome", ["Default", "Profile 1"]), "")
        self.assertEqual(m.client_profile("Default", "google-chrome", ["Default"]), "Default")
        self.assertEqual(
            m.client_profile("Profile 1", "chrome-ilbcbhpbmggihnbldpmmbppiclfnifck-Default", ["Default", "Profile 1"]),
            "Default")

    def test_exact_titles_match_once_the_bogus_profile_is_ignored(self):
        youtube = "SpaceX Has Never Moved This Fast With Starship! - YouTube - Google Chrome"
        metar = "METAR KCXO - Conroe/North Houston Regional Airport - Google Chrome"
        docs = "Elon Musk (Isaacson) – Book Club Discussion Guide, Nov 1, 2026 - Google Docs - Google Chrome"
        saved = [{"title": youtube}, {"title": metar}, {"title": docs}]
        clients = [
            {"title": "(28) " + youtube, "profile": "", "address": "y"},
            {"title": metar, "profile": "", "address": "m"},
            {"title": docs, "profile": "", "address": "d"},
            {"title": "agenda - Google Chrome", "profile": "", "address": "a"},
        ]
        blocked, blocked_notes = m.match_saved_windows(
            saved, [dict(c, profile="Profile") for c in clients], "Default")
        self.assertEqual(blocked, [])
        self.assertEqual(blocked_notes[0]["profile_candidates"], 0)
        pairs, notes = m.match_saved_windows(saved, clients, "Default")
        self.assertEqual(notes, [])
        self.assertEqual({clients[ci]["address"] for _w, ci, _s in pairs}, {"y", "m", "d"})

    def test_omarchy_terminal_keeps_its_class(self):
        argv = ["ghostty", "--gtk-single-instance=false", "--working-directory=/home/user"]
        out = m.ensure_terminal_class(argv, "org.omarchy.terminal", m.TERMINALS["ghostty"])
        self.assertIn("--class=org.omarchy.terminal", out)
        plain = m.ensure_terminal_class(argv, "com.mitchellh.ghostty", m.TERMINALS["ghostty"])
        self.assertNotIn("--class=com.mitchellh.ghostty", plain)


class NotifyTests(unittest.TestCase):
    def test_unmatched_titles_do_not_fit_in_a_notification(self):
        # The notification builder rejects anything that is not a count.
        with self.assertRaises(TypeError):
            m.restore_notify_message("incomplete", placed=GMAIL, total=1)
        summary, body = m.restore_notify_message("incomplete", placed=5, total=9)
        self.assertNotIn("Inbox", summary + body)
        self.assertNotIn("@", summary + body)




class MidUpgradeChromeTests(unittest.TestCase):
    """2026-10-28: Chrome upgraded while running collapsed profiles on save."""

    def test_strip_deleted_exe(self):
        self.assertEqual(m.strip_deleted("/opt/google/chrome/chrome (deleted)"),
                         "/opt/google/chrome/chrome")
        self.assertEqual(m.strip_deleted("/opt/google/chrome/chrome"),
                         "/opt/google/chrome/chrome")

    def test_proc_basename_from_concatenated_argv_and_deleted_exe(self):
        self.assertEqual(
            m.proc_basename(
                ["/opt/google/chrome/chrome --type=zygote --no-zygote-sandbox"],
                "/opt/google/chrome/chrome (deleted)"),
            "chrome")
        self.assertEqual(
            m.proc_basename([], "/opt/google/chrome/chrome (deleted)"),
            "chrome")

    def test_chromium_user_data_recovers_from_deleted_exe(self):
        ud = os.path.join(os.path.expanduser("~"), ".config", "google-chrome")
        if not os.path.isdir(ud):
            self.skipTest("no ~/.config/google-chrome on this host")
        got = m.chromium_user_data(
            "chrome --type=zygote",
            "/opt/google/chrome/chrome (deleted)",
            ["/opt/google/chrome/chrome --type=gpu"],
            class_hint="google-chrome")
        self.assertEqual(got, ud)

    def test_save_guard_refuses_collapsed_profiles(self):
        old = {"items": [
            {"kind": "browser", "class": "google-chrome", "profile": "Default",
             "windows": [{"title": "a"}, {"title": "b"}, {"title": "c"}]},
            {"kind": "browser", "class": "google-chrome", "profile": "Profile 1",
             "windows": [{"title": "d"}, {"title": "e"}, {"title": "f"}]},
        ]}
        collapsed = {"items": [
            {"kind": "browser", "class": "google-chrome", "profile": "",
             "windows": [{"title": x} for x in "abcdef"]},
        ]}
        self.assertTrue(m.would_collapse_chrome_profiles(old, collapsed))
        self.assertFalse(m.would_collapse_chrome_profiles(old, old))
        self.assertFalse(m.would_collapse_chrome_profiles(collapsed, old))

    def test_save_guard_refuses_chrome_disappearing_after_a_crash(self):
        old = {"items": [
            {"kind": "browser", "class": "google-chrome", "profile": "Default",
             "windows": [{"title": "a"}, {"title": "b"}]},
            {"kind": "browser", "class": "google-chrome", "profile": "Profile 1",
             "windows": [{"title": "c"}]},
            {"kind": "terminal", "class": "com.mitchellh.ghostty",
             "windows": [{"title": "host: agenda"}]},
        ]}
        after_crash = {"items": [
            {"kind": "terminal", "class": "com.mitchellh.ghostty",
             "windows": [{"title": "host: agenda"}]},
            {"kind": "app", "class": "com.tmog.taskmanager",
             "windows": [{"title": "Task Manager"}]},
        ]}
        self.assertTrue(m.would_lose_chrome_session(old, after_crash))
        self.assertFalse(m.would_collapse_chrome_profiles(old, after_crash))
        self.assertFalse(m.would_lose_chrome_session(old, old))

    def _prof(self, name, n):
        return {"kind": "browser", "class": "google-chrome", "profile": name,
                "windows": [{"title": f"{name}{i}"} for i in range(n)]}

    def test_closing_a_window_or_a_whole_profile_is_normal(self):
        old = {"items": [self._prof("Default", 2), self._prof("Profile 1", 1), self._prof("Profile 2", 1)]}
        self.assertFalse(m.would_lose_chrome_session(old, {"items": [self._prof("Default", 1)] +
                                                           [self._prof("Profile 1", 1), self._prof("Profile 2", 1)]}))
        no_p2 = {"items": [self._prof("Default", 2), self._prof("Profile 1", 1)]}
        self.assertFalse(m.would_lose_chrome_session(old, no_p2))
        two_profiles_gone = {"items": [self._prof("Default", 2)]}
        self.assertFalse(m.would_lose_chrome_session(old, two_profiles_gone))

    def test_sudden_loss_of_most_windows_is_suspect(self):
        old = {"items": [self._prof("Default", 4), self._prof("Profile 1", 2)]}
        self.assertTrue(m.would_lose_chrome_session(old, {"items": [self._prof("Default", 2)]}))
        # Closing three of eight still counts as normal use (less than half).
        big = {"items": [self._prof("Default", 8)]}
        self.assertFalse(m.would_lose_chrome_session(big, {"items": [self._prof("Default", 5)]}))

    def test_a_suspect_loss_is_held_then_accepted(self):
        old = {"items": [self._prof("Default", 3)]}
        gone = {"items": []}
        with tempfile.TemporaryDirectory() as d:
            hold = os.path.join(d, "chrome-hold.json")
            self.assertTrue(m.chrome_loss_held(old, gone, 120, now=1000, path=hold))
            self.assertTrue(m.chrome_loss_held(old, gone, 120, now=1060, path=hold))
            self.assertFalse(m.chrome_loss_held(old, gone, 120, now=1121, path=hold))
            self.assertFalse(os.path.exists(hold))

    def test_hold_clock_resets_when_chrome_recovers(self):
        old = {"items": [self._prof("Default", 3)]}
        with tempfile.TemporaryDirectory() as d:
            hold = os.path.join(d, "chrome-hold.json")
            self.assertTrue(m.chrome_loss_held(old, {"items": []}, 120, now=1000, path=hold))
            self.assertFalse(m.chrome_loss_held(old, old, 120, now=1050, path=hold))
            self.assertTrue(m.chrome_loss_held(old, {"items": []}, 120, now=1100, path=hold))
            self.assertTrue(m.chrome_loss_held(old, {"items": []}, 120, now=1200, path=hold))
            self.assertFalse(m.chrome_loss_held(old, {"items": []}, 120, now=1221, path=hold))

    def test_zero_hold_accepts_immediately(self):
        old = {"items": [self._prof("Default", 3)]}
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(m.chrome_loss_held(old, {"items": []}, 0, now=5, path=os.path.join(d, "h")))


class PendingFinishTests(unittest.TestCase):
    def test_can_finish_after_reopen_has_stopped(self):
        r = m.Restorer.__new__(m.Restorer)
        now = 1000.0
        r.pending = [{"kind": "browser", "remaining": [{"title": "x"}],
                      "reopen_after": now - 20, "reopen_stop": True,
                      "reopen_attempts": 1, "reopen_budget": 2,
                      "deadline": now + 40, "needs_launch": None}]
        self.assertTrue(r._pending_can_finish(now))

    def test_cannot_finish_before_reopen_after(self):
        r = m.Restorer.__new__(m.Restorer)
        now = 1000.0
        r.pending = [{"kind": "browser", "remaining": [{"title": "x"}],
                      "reopen_after": now + 10, "reopen_stop": False,
                      "reopen_attempts": 0, "reopen_budget": 2,
                      "deadline": now + 40, "needs_launch": None}]
        self.assertFalse(r._pending_can_finish(now))

    def test_cannot_finish_while_a_profile_is_still_deferred(self):
        r = m.Restorer.__new__(m.Restorer)
        now = 1000.0
        r.pending = [{"kind": "browser", "remaining": [{"title": "x"}],
                      "reopen_after": now - 1, "reopen_stop": True,
                      "reopen_attempts": 1, "reopen_budget": 1,
                      "deadline": now + 40, "needs_launch": ["/usr/bin/google-chrome-stable"]}]
        self.assertFalse(r._pending_can_finish(now))

    def test_cannot_finish_while_tab_listed_windows_wait_for_session_files(self):
        r = m.Restorer.__new__(m.Restorer)
        r._chrome_sessions_seen_at = None
        now = 1000.0
        r.pending = [{"kind": "browser",
                      "remaining": [{"title": "Healthchecks.io",
                                     "chrome": {"tabs": [{"url": "https://h.example/", "title": "Healthchecks.io"}]}}],
                      "reopen_after": now - 20, "reopen_stop": True,
                      "reopen_attempts": 1, "reopen_budget": 1,
                      "deadline": now + 40, "needs_launch": None}]
        self.assertFalse(r._pending_can_finish(now))
        r._chrome_sessions_seen_at = now - 10
        self.assertTrue(r._pending_can_finish(now))


class TerminalNameMatchTests(unittest.TestCase):

    """Two Ghostty windows must not be swapped just because both start as Ghostty."""

    def test_ghostty_initial_title_is_not_distinctive(self):
        self.assertFalse(m.distinctive_name("Ghostty"))
        self.assertFalse(m.distinctive_name("kitty"))

    def test_two_ghostty_windows_pair_by_real_title_not_initial(self):
        saved = [
            {"class": "com.mitchellh.ghostty", "profile": "",
             "title": "eric@host:~/downloads/project", "initial_title": "Ghostty",
             "xdg_tag": "", "workspace": 3},
            {"class": "com.mitchellh.ghostty", "profile": "",
             "title": "host: agenda", "initial_title": "Ghostty",
             "xdg_tag": "", "workspace": 1},
        ]
        live = [
            {"class": "com.mitchellh.ghostty", "profile": "",
             "title": "host: agenda", "initialTitle": "Ghostty", "xdgTag": ""},
            {"class": "com.mitchellh.ghostty", "profile": "",
             "title": "~/Downloads", "initialTitle": "Ghostty", "xdgTag": ""},
        ]
        # Shared "Ghostty" initial titles must not score as a perfect match.
        self.assertLess(
            m.window_name_score(saved[0], live[0]), m._TITLE_ACCEPT)
        self.assertGreaterEqual(
            m.window_name_score(saved[1], live[0]), m._TITLE_ACCEPT)
        self.assertGreaterEqual(
            m.window_name_score(saved[0], live[1]), m._TITLE_ACCEPT)
        pairs = m.match_windows_by_name(saved, live)
        by_saved = {si: ci for si, ci, _score in pairs}
        self.assertEqual(by_saved[0], 1)  # downloads <-> ~/Downloads
        self.assertEqual(by_saved[1], 0)  # agenda <-> host: agenda


class NtpStandinTests(unittest.TestCase):
    def test_whats_new_and_new_tab_are_placeholders(self):
        self.assertTrue(m.is_ntp_like_title("What's New - Google Chrome"))
        self.assertTrue(m.is_ntp_like_title("New Tab - Google Chrome"))
        self.assertTrue(m.is_ntp_like_title("Google Chrome"))
        self.assertTrue(m.is_ntp_like_title(""))

    def test_real_mail_titles_are_not_placeholders(self):
        self.assertFalse(m.is_ntp_like_title(GMAIL))
        self.assertFalse(m.is_ntp_like_title(WORKMAIL))
        self.assertFalse(m.is_ntp_like_title(GMAIL_SHORT))
        self.assertFalse(m.is_ntp_like_title(MONITOR))

    def test_claim_log_does_not_say_content_restore_failed(self):
        with open(_BIN, encoding="utf-8") as f:
            src = f.read()
        start = src.index("def _claim_ntp_standin")
        end = src.index("def _close_ntp_standin")
        body = src[start:end]
        self.assertIn("placeholder; will use it as the reopen-closed-window target", body)
        self.assertNotIn("content restore failed", body)


class NtpStandinCloseTests(unittest.TestCase):
    def _restorer(self, clients):
        r = m.Restorer.__new__(m.Restorer)
        r.cfg = {}
        r.claimed = set()
        r.placed = 0
        r.failed = []
        r.pending = []
        r.placed_at = {}
        live = {c["address"]: c for c in clients}
        r._client = lambda addr, _live=live: _live.get(addr)
        return r

    def _patch_dispatch(self):
        calls = []
        orig = m.dispatch
        m.dispatch = lambda lua, _c=calls: (_c.append(lua) or True)
        self.addCleanup(lambda: setattr(m, "dispatch", orig))
        return calls

    def test_closes_ntp_standin_once_remaining_is_empty(self):
        addr = "0xstandin"
        r = self._restorer([{"address": addr, "title": "New Tab - Google Chrome"}])
        r.placed_at[addr] = {"title": MONITOR, "workspace": 1}
        r.claimed.add(addr)
        calls = self._patch_dispatch()
        g = {"remaining": [], "reopen_standin": addr,
             "class": "google-chrome", "profile": "Default"}
        self.assertTrue(r._close_ntp_standin(g))
        self.assertEqual(calls, [f"hl.dsp.window.close({{ window = [[address:{addr}]] }})"])
        self.assertIsNone(g["reopen_standin"])
        self.assertNotIn(addr, r.placed_at)
        self.assertNotIn(addr, r.claimed)
        self.assertEqual(r.placed, 0)

    def test_leaves_standin_if_title_became_real_content(self):
        addr = "0xstandin"
        r = self._restorer([{"address": addr, "title": WORKMAIL}])
        r.placed_at[addr] = {"title": WORKMAIL, "workspace": 1}
        r.claimed.add(addr)
        calls = self._patch_dispatch()
        g = {"remaining": [], "reopen_standin": addr,
             "class": "google-chrome", "profile": "Default"}
        self.assertFalse(r._close_ntp_standin(g))
        self.assertEqual(calls, [])
        self.assertEqual(g["reopen_standin"], addr)
        self.assertIn(addr, r.placed_at)
        self.assertIn(addr, r.claimed)
        self.assertEqual(r.placed, 0)

    def test_leaves_standin_while_saved_windows_are_still_missing(self):
        addr = "0xstandin"
        r = self._restorer([{"address": addr, "title": "New Tab - Google Chrome"}])
        r.placed_at[addr] = {"title": MONITOR, "workspace": 1}
        r.claimed.add(addr)
        calls = self._patch_dispatch()
        g = {"remaining": [{"title": MONITOR}], "reopen_standin": addr,
             "class": "google-chrome", "profile": "Default"}
        self.assertFalse(r._close_ntp_standin(g))
        self.assertEqual(calls, [])
        self.assertEqual(g["reopen_standin"], addr)
        self.assertIn(addr, r.placed_at)

    def test_gone_standin_is_dropped_without_dispatch(self):
        addr = "0xstandin"
        r = self._restorer([])
        r.placed_at[addr] = {"title": MONITOR, "workspace": 1}
        r.claimed.add(addr)
        calls = self._patch_dispatch()
        g = {"remaining": [], "reopen_standin": addr,
             "class": "google-chrome", "profile": "Default"}
        self.assertFalse(r._close_ntp_standin(g))
        self.assertEqual(calls, [])
        self.assertIsNone(g["reopen_standin"])
        self.assertNotIn(addr, r.placed_at)
        self.assertNotIn(addr, r.claimed)
        self.assertEqual(r.placed, 0)


class ChromiumQuitHelpersTests(unittest.TestCase):
    def test_sess_chromium_profiles_dedupes(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ud = os.path.join(tmp, "google-chrome")
        os.makedirs(ud)
        argv = ["/usr/bin/google-chrome-stable", f"--user-data-dir={ud}",
                "--profile-directory=Default"]
        sess = {"items": [
            {"kind": "browser", "profile": "Default", "argv": argv},
            {"kind": "browser", "profile": "Default", "argv": argv},
            {"kind": "browser", "profile": "Profile 1",
             "argv": ["/usr/bin/google-chrome-stable", f"--user-data-dir={ud}",
                      "--profile-directory=Profile 1"]},
            {"kind": "app", "profile": "", "argv": ["obsidian"]},
        ]}
        got = m.sess_chromium_profiles(sess)
        profiles = sorted(p for _ud, p in got)
        self.assertEqual(profiles, ["Default", "Profile 1"])

    def test_exit_kind_normal_vs_crashed(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        ud = os.path.join(tmp, "google-chrome")
        prof = "Default"
        os.makedirs(os.path.join(ud, prof))
        with open(os.path.join(ud, prof, "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": "Normal", "exited_cleanly": True}}, f)
        self.assertEqual(m.chromium_exit_kind(ud, prof), "normal")
        with open(os.path.join(ud, prof, "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": "Crashed"}}, f)
        self.assertEqual(m.chromium_exit_kind(ud, prof), "crashed")
        with open(os.path.join(ud, prof, "Preferences"), "w") as f:
            json.dump({"profile": {"exit_type": "SessionEnded"}}, f)
        self.assertEqual(m.chromium_exit_kind(ud, prof), "ended")


class CrashPreserveTests(unittest.TestCase):
    """Windows of a crashed app stay in the session; a clean close does not."""

    def setUp(self):
        self._deaths = dict(m._DEATHS)
        self._pidfds = dict(m._PIDFDS)
        m._DEATHS.clear()
        m._PIDFDS.clear()
        m._CLIENT_PIDS.clear()
        m._CLOSED_ALIVE.clear()
        m._DEATHS_LOADED = True  # do not read the user's deaths file
        self._old_journal = m._journal_death
        self._old_save = m._save_deaths
        m._journal_death = lambda pid: None
        m._save_deaths = lambda: None

    def tearDown(self):
        for fd in m._PIDFDS.values():
            try:
                os.close(fd)
            except OSError:
                pass
        m._DEATHS.clear()
        m._PIDFDS.clear()
        m._CLIENT_PIDS.clear()
        m._CLOSED_ALIVE.clear()
        m._DEATHS.update(self._deaths)
        m._PIDFDS.update(self._pidfds)
        m._journal_death = self._old_journal
        m._save_deaths = self._old_save

    def _item(self, kind="app", cls="foot", pid=None, profile="", windows=1, title="t"):
        wins = []
        for i in range(windows):
            w = {"title": title, "workspace": 2, "stable": 1000 + i}
            if pid:
                w["pid"] = pid
            wins.append(w)
        it = {"kind": kind, "class": cls, "argv": ["/usr/bin/foot"], "windows": wins}
        if profile:
            it["profile"] = profile
            it["kind"] = "browser"
            it["class"] = "google-chrome"
            it["argv"] = ["/usr/bin/google-chrome-stable", f"--profile-directory={profile}"]
        return it

    def test_pidfd_records_sigkill_and_sigsegv_as_crashes_and_zero_exit_as_clean(self):
        # Don't leave sleep(1) core files on the user's machine.
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        def death(sig=None):
            p = subprocess.Popen(["sleep", "5"] if sig else ["sleep", "0.05"])
            m.track_pid(p.pid)
            if sig:
                os.kill(p.pid, sig)
            try:
                for _ in range(50):
                    rec = m.harvest_pid(p.pid)
                    if rec:
                        return rec
                    time.sleep(0.04)
                self.fail("no death record for pid %s" % p.pid)
            finally:
                try:
                    p.wait(timeout=1)
                except Exception:
                    p.kill()

        rec = death(signal.SIGKILL)
        self.assertEqual(rec["kind"], "crash")
        self.assertIn("SIGKILL", rec["detail"])
        rec = death(signal.SIGSEGV)
        self.assertEqual(rec["kind"], "crash")
        self.assertIn("SIGSEGV", rec["detail"])
        rec = death(None)
        self.assertEqual(rec["kind"], "clean")
        self.assertEqual(rec["detail"], "exited 0")
        rec = death(signal.SIGTERM)
        self.assertEqual(rec["kind"], "clean")
        self.assertIn("SIGTERM", rec["detail"])

    def test_crashed_app_is_merged_back_into_the_snapshot(self):
        m._DEATHS[10_000_4242] = {"kind": "crash", "detail": "killed SIGKILL", "at": time.time()}
        old = {"items": [
            self._item(pid=10_000_4242, title="notes"),
            self._item(kind="terminal", cls="com.mitchellh.ghostty", pid=7, title="shell"),
        ]}
        new = {"items": [
            self._item(kind="terminal", cls="com.mitchellh.ghostty", pid=7, title="shell"),
        ]}
        sess, notes = m.merge_preserved_items(old, new)
        self.assertEqual(len(sess["items"]), 2)
        kept = sess["items"][1]
        self.assertEqual(kept["preserved_from"], "crash")
        self.assertEqual(kept["windows"][0]["title"], "notes")
        self.assertTrue(notes)

    def test_clean_exit_and_a_still_running_process_are_not_preserved(self):
        m._DEATHS[10_000_0011] = {"kind": "clean", "detail": "exited 0", "at": time.time()}
        old = {"items": [self._item(pid=10_000_0011, title="closed")]}
        sess, notes = m.merge_preserved_items(old, {"items": []})
        self.assertEqual(sess["items"], [])
        self.assertEqual(notes, [])

        p = subprocess.Popen(["sleep", "8"])
        self.addCleanup(p.kill)
        old = {"items": [self._item(pid=p.pid, title="still up, window closed")]}
        sess, notes = m.merge_preserved_items(old, {"items": []})
        self.assertEqual(sess["items"], [])
        self.assertEqual(notes, [])

    def test_relaunched_app_uses_live_windows_not_the_crashed_ones(self):
        m._DEATHS[10_000_0009] = {"kind": "crash", "detail": "dumped SIGSEGV", "at": time.time()}
        old = {"items": [self._item(kind="browser", profile="Default", pid=10_000_0009, windows=2, title="old")]}
        new = {"items": [self._item(kind="browser", profile="Default", pid=99, windows=1, title="new")]}
        sess, notes = m.merge_preserved_items(old, new)
        self.assertEqual(len(sess["items"]), 1)
        self.assertEqual(sess["items"][0]["windows"][0]["title"], "new")
        self.assertEqual(notes, [])

    def test_chrome_crashed_exit_type_is_enough_without_a_pid(self):
        orig = m.chromium_exit_kind
        m.chromium_exit_kind = lambda ud, prof: "crashed"
        orig_ud = m.chromium_user_data
        m.chromium_user_data = lambda *a, **k: "/tmp/fake-chrome"
        try:
            old = {"items": [
                self._item(kind="browser", profile="Default", pid=None, windows=3, title="mail"),
                self._item(kind="terminal", cls="com.mitchellh.ghostty", pid=7, title="shell"),
            ]}
            new = {"items": [
                self._item(kind="terminal", cls="com.mitchellh.ghostty", pid=7, title="shell"),
            ]}
            sess, notes = m.merge_preserved_items(old, new)
            self.assertEqual(len(sess["items"]), 2)
            self.assertEqual(sess["items"][1]["preserved_from"], "crash")
            self.assertIn("exit_type=Crashed", notes[0])
        finally:
            m.chromium_exit_kind = orig
            m.chromium_user_data = orig_ud

    def test_chrome_clean_exit_type_is_not_preserved(self):
        orig = m.chromium_exit_kind
        m.chromium_exit_kind = lambda ud, prof: "ended"
        orig_ud = m.chromium_user_data
        m.chromium_user_data = lambda *a, **k: "/tmp/fake-chrome"
        try:
            old = {"items": [self._item(kind="browser", profile="Default", windows=2, title="mail")]}
            sess, notes = m.merge_preserved_items(old, {"items": []})
            self.assertEqual(sess["items"], [])
            self.assertEqual(notes, [])
        finally:
            m.chromium_exit_kind = orig
            m.chromium_user_data = orig_ud

    def test_disabled_flag_does_not_merge(self):
        m._DEATHS[10_000_0003] = {"kind": "crash", "detail": "killed SIGKILL", "at": time.time()}
        old = {"items": [self._item(pid=10_000_0003)]}
        sess, notes = m.merge_preserved_items(old, {"items": []}, enabled=False)
        self.assertEqual(sess["items"], [])
        self.assertEqual(notes, [])

    def test_sibling_chrome_profile_is_also_kept_when_the_process_dies(self):
        m._DEATHS[10_000_0050] = {"kind": "crash", "detail": "dumped SIGTRAP", "at": time.time()}
        old = {"items": [
            self._item(kind="browser", profile="Default", pid=10_000_0050, windows=2, title="a"),
            self._item(kind="browser", profile="Profile 1", pid=10_000_0050, windows=1, title="b"),
        ]}
        sess, notes = m.merge_preserved_items(old, {"items": []})
        self.assertEqual(len(sess["items"]), 2)
        self.assertEqual({it["profile"] for it in sess["items"]}, {"Default", "Profile 1"})


    def test_process_dying_before_its_windows_close_is_preserved(self):
        # A vanished window whose pid is already gone (the parent reaped it)
        # is a crash, e.g. SIGKILL with no coredump.
        m._CLIENT_PIDS["0xabc"] = 10_000_0999
        m.track_live_client_pids(clients=[])
        rec = m.harvest_pid(10_000_0999)
        self.assertEqual(rec["kind"], "crash")
        self.assertIn("before its windows closed", rec["detail"])
        old = {"items": [self._item(pid=10_000_0999, title="editor")]}
        sess, notes = m.merge_preserved_items(old, {"items": []})
        self.assertEqual(len(sess["items"]), 1)
        self.assertEqual(sess["items"][0]["preserved_from"], "crash")

    def test_window_closed_while_running_is_not_preserved_after_the_process_exits(self):
        p = subprocess.Popen(["sleep", "8"])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        m._CLIENT_PIDS["0xdef"] = p.pid
        m.track_live_client_pids(clients=[])  # window gone, process still up
        self.assertIn(p.pid, m._CLOSED_ALIVE)
        p.terminate()
        p.wait(timeout=2)
        m.track_live_client_pids(clients=[])
        rec = m.harvest_pid(p.pid)
        self.assertEqual(rec["kind"], "clean")
        sess, notes = m.merge_preserved_items(
            {"items": [self._item(pid=p.pid, title="closed")]}, {"items": []})
        self.assertEqual(sess["items"], [])
        self.assertEqual(notes, [])



if __name__ == "__main__":
    unittest.main()


class SecondProfilePlaceholderTests(unittest.TestCase):
    """Two profiles launched together: the forwarded one opens a New Tab."""

    def test_new_tab_is_not_matched_by_its_initial_title(self):
        saved = [{"class": "google-chrome", "profile": "Default", "title": WORKMAIL,
                  "initial_title": "New Tab - Google Chrome", "xdg_tag": "",
                  "workspace": 2}]
        live = [{"class": "google-chrome", "profile": "", "title": "New Tab - Google Chrome",
                 "initialTitle": "New Tab - Google Chrome", "xdgTag": ""}]
        self.assertEqual(m.match_windows_by_name(saved, live), [])

    def test_loading_title_still_matches_as_only_candidate(self):
        saved = [{"class": "google-chrome", "profile": "Default", "title": GMAIL,
                  "initial_title": "New Tab - Google Chrome", "xdg_tag": "", "workspace": 5}]
        live = [{"class": "google-chrome", "profile": "", "title": GMAIL_SHORT,
                 "initialTitle": "New Tab - Google Chrome", "xdgTag": ""}]
        self.assertEqual(len(m.match_windows_by_name(saved, live)), 1)

    def test_profile_with_most_windows_launches_first(self):
        sess = {"items": [
            {"kind": "browser", "class": "google-chrome", "profile": "Default",
             "windows": [{"workspace": 2}]},
            {"kind": "browser", "class": "google-chrome", "profile": "Profile 1",
             "windows": [{"workspace": 5}, {"workspace": 6}]},
        ]}
        self.assertEqual([i["profile"] for i in m.ordered_items(sess)], ["Profile 1", "Default"])

    def _restorer(self, clients):
        r = m.Restorer.__new__(m.Restorer)
        r.cfg = {}
        r.claimed = set()
        r.placed_at = {}
        r.sess = {"items": [
            {"kind": "browser", "class": "google-chrome", "profile": "Default", "windows": []},
            {"kind": "browser", "class": "google-chrome", "profile": "Profile 1", "windows": []},
        ]}
        r._prof_cache = {}
        r.clients = lambda _c=clients: list(_c)
        r._client = lambda addr, _c=clients: next((c for c in _c if c["address"] == addr), None)
        r._process_profile = lambda c: "Profile 1"
        return r

    def test_reopen_never_targets_another_profiles_window(self):
        other = {"address": "0xother", "class": "google-chrome", "pid": 7, "title": GMAIL}
        ntp = {"address": "0xntp", "class": "google-chrome", "pid": 7,
               "title": "New Tab - Google Chrome"}
        r = self._restorer([other, ntp])
        other_saved = {"title": GMAIL, "workspace": 5, "stable": 1}
        mine = {"title": WORKMAIL, "workspace": 2, "stable": 2}
        r.placed_at["0xother"] = other_saved
        g = {"class": "google-chrome", "profile": "Default", "windows": [mine],
             "remaining": [mine], "reopen_standin": None}
        target = r._reopen_target(g)
        self.assertNotEqual((target or {}).get("address"), "0xother")

    def test_reopen_uses_own_standin(self):
        other = {"address": "0xother", "class": "google-chrome", "pid": 7, "title": GMAIL}
        ntp = {"address": "0xntp", "class": "google-chrome", "pid": 7,
               "title": "New Tab - Google Chrome"}
        r = self._restorer([other, ntp])
        mine = {"title": WORKMAIL, "workspace": 2, "stable": 2}
        r.placed_at["0xother"] = {"title": GMAIL, "workspace": 5, "stable": 1}
        r.placed_at["0xntp"] = mine
        g = {"class": "google-chrome", "profile": "Default", "windows": [mine],
             "remaining": [mine], "reopen_standin": "0xntp"}
        self.assertEqual(r._reopen_target(g)["address"], "0xntp")


class DispatchSyntaxTests(unittest.TestCase):
    """Hyprland's Lua dispatcher rejects the old 'closewindow address:…' form."""

    def test_every_literal_dispatch_is_lua(self):
        import re
        with open(_BIN, encoding="utf-8") as f:
            src = f.read()
        calls = re.findall(r'dispatch\(\s*f?"([^"]*)', src)
        self.assertTrue(calls)
        for c in calls:
            self.assertTrue(c.startswith("hl.dsp."), c)
