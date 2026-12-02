"""Monitor blips: a returning monitor must not leave windows one workspace high,
and nothing may save the shifted layout."""

import importlib.machinery
import importlib.util
import os
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BIN = os.path.join(_ROOT, "bin", "omarchy-session")
_loader = importlib.machinery.SourceFileLoader("omarchy_session_mb", _BIN)
_spec = importlib.util.spec_from_loader("omarchy_session_mb", _loader)
m = importlib.util.module_from_spec(_spec)
_loader.exec_module(m)


def sess(*wss, preserved=()):
    items = [{"class": "app", "windows": [{"workspace": w}]} for w in wss]
    items += [{"class": "crashed", "preserved_from": "crash", "windows": [{"workspace": w}]} for w in preserved]
    return {"items": items}


class MonitorHelpers(unittest.TestCase):
    def test_fallback_is_not_a_real_monitor(self):
        mons = [{"name": "FALLBACK"}, {"name": "HDMI-A-1"}, {"name": "DP-1", "disabled": True}]
        self.assertEqual(m.real_monitor_names(mons), ["HDMI-A-1"])
        self.assertEqual(m.real_monitor_names([{"name": "FALLBACK"}]), [])

    def test_blocks_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "workspaces")
            self.assertTrue(m.omarchy_blocks_ready(["HDMI-A-1"], path))   # no file
            with open(path, "w") as f:
                f.write("0\tHDMI-A-1\tSamsung X\n1\t\tFALLBACK\n")
            self.assertTrue(m.omarchy_blocks_ready(["HDMI-A-1"], path))
            self.assertFalse(m.omarchy_blocks_ready(["DP-2"], path))

    def test_occupancy_ignores_dialogs_special_and_preserved(self):
        s = sess(1, 2, 2, -98, preserved=(7,))
        self.assertEqual(m.session_occupied_workspaces(s), {1, 2})
        live = [{"class": "app", "workspace": {"id": 3}}, {"class": "hyprland-dialog", "workspace": {"id": 9}}]
        self.assertEqual(m.occupied_workspaces(live), {3})


class WaitForMonitors(unittest.TestCase):
    def run_wait(self, timeline, timeout=20, ready=lambda names: True):
        t = [0.0]
        seq = list(timeline)

        def monitors():
            return seq.pop(0) if len(seq) > 1 else seq[0]

        def sleep(x):
            t[0] += x

        return m.wait_for_monitors(timeout, now=lambda: t[0], sleep=sleep,
                                   monitors_fn=monitors, ready_fn=ready), t[0]

    def mon(self, name="HDMI-A-1", ws=1):
        return {"name": name, "activeWorkspace": {"id": ws}}

    def test_waits_past_fallback(self):
        ok, t = self.run_wait([[self.mon("FALLBACK")]] * 4 + [[self.mon()]])
        self.assertTrue(ok)
        self.assertGreaterEqual(t, 2.0)

    def test_times_out_with_only_fallback(self):
        ok, t = self.run_wait([[self.mon("FALLBACK")]], timeout=5)
        self.assertFalse(ok)

    def test_waits_for_omarchy_mapping(self):
        calls = {"n": 0}

        def ready(names):
            calls["n"] += 1
            return calls["n"] > 3
        ok, _ = self.run_wait([[self.mon()]], ready=ready)
        self.assertTrue(ok)


class RepairAfterBlip(unittest.TestCase):
    def run_repair(self, lives, cfg=None):
        lives = list(lives)
        relayouts = []

        def live_fn():
            return lives.pop(0) if len(lives) > 1 else lives[0]
        r = m.repair_after_blip(sess(1, 2, 3, 4, 5), cfg or {}, waits=(0, 0), sleep=lambda x: None,
                                live_fn=live_fn, relayout_fn=lambda s, c: relayouts.append(s))
        return r, relayouts

    def test_unchanged_does_nothing(self):
        r, rel = self.run_repair([{1, 2, 3, 4, 5}])
        self.assertEqual((r, rel), ("ok", []))

    def test_settles_by_itself(self):
        r, rel = self.run_repair([{2, 3, 4, 5, 6}, {1, 2, 3, 4, 5}])
        self.assertEqual((r, rel), ("ok", []))

    def test_shift_is_repaired(self):
        r, rel = self.run_repair([{2, 3, 4, 5, 6}] * 3 + [{1, 2, 3, 4, 5}])
        self.assertEqual(r, "repaired")
        self.assertEqual(len(rel), 1)

    def test_repair_can_fail(self):
        r, rel = self.run_repair([{2, 3, 4, 5, 6}])
        self.assertEqual(r, "failed")

    def test_repair_off(self):
        r, rel = self.run_repair([{2, 3, 4, 5, 6}], {"monitor_repair": False})
        self.assertEqual((r, rel), ("skipped", []))

    def test_empty_snapshot_is_skipped(self):
        r = m.repair_after_blip({"items": []}, {}, waits=(), sleep=lambda x: None, live_fn=lambda: {2})
        self.assertEqual(r, "skipped")


if __name__ == "__main__":
    unittest.main()
