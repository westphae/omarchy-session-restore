"""1.5.2: Ctrl+Shift+T must not leave a second copy of a window Chrome already restored.

2026-12-04: Chrome's own restore brought back one window per profile, and the
reopen fallback's first shortcut then opened a duplicate of that window
(the recently-closed list started with it). The duplicate is closed once the
last reopen is done, and only if this restore created it.
"""

import importlib.machinery
import importlib.util
import os
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_loader = importlib.machinery.SourceFileLoader("omarchy_session_dup", os.path.join(_ROOT, "bin", "omarchy-session"))
_spec = importlib.util.spec_from_loader("omarchy_session_dup", _loader)
m = importlib.util.module_from_spec(_spec)
_loader.exec_module(m)


def client(addr, title, cls="google-chrome"):
    return {"address": addr, "class": cls, "initialClass": cls, "title": title}


class DuplicateReopenTests(unittest.TestCase):
    def setUp(self):
        self.live = {
            "0xa": client("0xa", "agenda - Google Chrome"),
            "0xb": client("0xb", "Inbox (1,811) - alice@example.com - Mail - Google Chrome"),
            "0xc": client("0xc", "agenda - Google Chrome"),              # opened by the shortcut
            "0xd": client("0xd", "Something else entirely - Google Chrome"),
            "0xe": client("0xe", "agenda - Google Chrome", cls="chrome-app-Default"),
        }
        self.placed = {"0xa": {"title": "agenda - Google Chrome"},
                       "0xb": {"title": "Inbox (1,807) - alice@example.com - Mail - Google Chrome"}}

    def test_a_repeat_of_a_placed_window_is_a_duplicate(self):
        got = m.duplicate_reopens([("0xc", "google-chrome")], self.live, self.placed, {"0xa", "0xb"})
        self.assertEqual(got, ["0xc"])

    def test_unread_counts_do_not_hide_a_duplicate(self):
        self.live["0xc"]["title"] = "Inbox (1,811) - alice@example.com - Mail - Google Chrome"
        self.assertEqual(m.duplicate_reopens([("0xc", "google-chrome")], self.live, self.placed), ["0xc"])

    def test_a_window_with_new_content_is_kept(self):
        self.assertEqual(m.duplicate_reopens([("0xd", "google-chrome")], self.live, self.placed), [])

    def test_a_window_paired_with_a_saved_window_is_kept(self):
        placed = dict(self.placed, **{"0xc": {"title": "agenda - Google Chrome"}})
        self.assertEqual(m.duplicate_reopens([("0xc", "google-chrome")], self.live, placed), [])
        self.assertEqual(m.duplicate_reopens([("0xc", "google-chrome")], self.live, self.placed, {"0xc"}), [])

    def test_only_windows_the_restore_opened_are_considered(self):
        # 0xc exists but was not created by a reopen: never closed.
        self.assertEqual(m.duplicate_reopens([], self.live, self.placed), [])

    def test_other_classes_and_new_tab_pages_are_kept(self):
        self.assertEqual(m.duplicate_reopens([("0xe", "chrome-app-default")], self.live, self.placed), [])
        self.live["0xc"]["title"] = "New Tab - Google Chrome"
        self.assertEqual(m.duplicate_reopens([("0xc", "google-chrome")], self.live, self.placed), [])

    def test_a_vanished_window_is_ignored(self):
        self.assertEqual(m.duplicate_reopens([("0xzz", "google-chrome")], self.live, self.placed), [])

    def test_reopen_budget_allows_for_one_duplicate_per_profile(self):
        with open(os.path.join(_ROOT, "bin", "omarchy-session")) as f:
            self.assertIn('"reopen_budget": len(wins) + 2', f.read())


if __name__ == "__main__":
    unittest.main()
