"""Tests for the thermostat logic. Run with:  python3 -m unittest discover -s tests -v

No hub, token or network needed: the hub API is replaced by a fake.
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
os.environ["THERMOSTAT_CONFIG"] = os.path.join(ROOT, "config.example.json")
os.environ["THERMOSTAT_SETTINGS"] = os.path.join(tempfile.mkdtemp(), "settings.json")

import thermostat as t          # noqa: E402
import list_devices             # noqa: E402

NOW = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
ROOM_A = {"name": "A", "sensor": "s1_1", "heater": "p1_1", "target": 18.0}
ROOM_B = {"name": "B", "sensor": "s2_1", "heater": "p2_1", "target": 18.0}


def devices(sid, pid, temp, on, reachable=True, last_seen=NOW, watts=1000):
    return {
        sid: {"id": sid, "isReachable": reachable, "lastSeen": last_seen,
              "attributes": {"currentTemperature": temp}},
        sid.rsplit("_", 1)[0] + "_2": {"id": sid.rsplit("_", 1)[0] + "_2", "attributes": {"currentRH": 50}},
        pid: {"id": pid, "isReachable": True, "attributes": {"isOn": on}},
        pid.rsplit("_", 1)[0] + "_2": {"id": pid.rsplit("_", 1)[0] + "_2", "attributes": {"currentActivePower": watts}},
    }


class ThermostatTests(unittest.TestCase):
    def setUp(self):
        t.ROOMS[:] = [dict(ROOM_A), dict(ROOM_B)]
        t.SETTINGS.clear()
        t.SETTINGS.update({"A": {"target": 18.0, "enabled": True},
                           "B": {"target": 18.0, "enabled": True}})
        t.AWAY["on"] = False
        t.STATE.clear()
        t.LAST_LOG.clear()
        t.ROOM_FAILS.clear()
        self.calls = []
        self.mails = []
        p1 = mock.patch.object(t, "api", lambda m, path, body=None: self.calls.append((m, path, body)))
        p2 = mock.patch.object(t, "send_mail", lambda s, b: self.mails.append(s))
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)

    def run_room(self, room, devs):
        t.control_room(room, devs, set())

    def patches(self):
        return [(c[1], c[2][0]["attributes"]["isOn"]) for c in self.calls if c[0] == "PATCH"]

    def test_cold_room_turns_heating_on(self):
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 16.0, False))
        self.assertEqual(self.patches(), [("/devices/p1_1", True)])

    def test_warm_room_turns_heating_off(self):
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 19.0, True))
        self.assertEqual(self.patches(), [("/devices/p1_1", False)])

    def test_inside_hysteresis_leaves_state_alone(self):
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 18.2, True))
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 17.8, False))
        self.assertEqual(self.patches(), [])

    def test_stale_sensor_switches_off_and_mails(self):
        old = "2020-01-01T00:00:00Z"
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 16.0, True, last_seen=old))
        self.assertEqual(self.patches(), [("/devices/p1_1", False)])
        self.assertEqual(len(self.mails), 1)

    def test_unreachable_sensor_switches_off(self):
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 16.0, True, reachable=False))
        self.assertEqual(self.patches(), [("/devices/p1_1", False)])

    def test_away_mode_uses_away_temperature(self):
        t.AWAY["on"] = True   # target 18 would heat at 15.0, away target 14 must not
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 15.0, False))
        self.assertEqual(self.patches(), [])
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 13.0, False))
        self.assertEqual(self.patches(), [("/devices/p1_1", True)])

    def test_away_mode_heats_disabled_rooms_and_the_ui_shows_it(self):
        t.SETTINGS["A"]["enabled"] = False
        t.AWAY["on"] = True
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 10.0, False))
        self.assertEqual(self.patches(), [("/devices/p1_1", True)])
        room = [r for r in t.status_payload()["rooms"] if r["name"] == "A"][0]
        self.assertTrue(room["enabled"])   # card must match reality

    def test_away_mode_can_leave_disabled_rooms_off(self):
        t.SETTINGS["A"]["enabled"] = False
        t.AWAY["on"] = True
        with mock.patch.object(t, "AWAY_INCLUDES_DISABLED", False):
            self.run_room(ROOM_A, devices("s1_1", "p1_1", 10.0, False))
            room = [r for r in t.status_payload()["rooms"] if r["name"] == "A"][0]
        self.assertEqual(self.patches(), [])
        self.assertFalse(room["enabled"])

    def test_disabled_room_is_switched_off(self):
        t.SETTINGS["A"]["enabled"] = False
        self.run_room(ROOM_A, devices("s1_1", "p1_1", 10.0, True))
        self.assertEqual(self.patches(), [("/devices/p1_1", False)])

    def test_total_power_counts_only_heaters_that_are_on(self):
        devs = {}
        devs.update(devices("s1_1", "p1_1", 18.0, True, watts=1500))
        devs.update(devices("s2_1", "p2_1", 18.0, False, watts=999))
        for r in t.ROOMS:
            self.run_room(r, devs)
        self.assertEqual(t.status_payload()["total_power"], 1500)

    def test_one_failing_room_does_not_stop_the_others(self):
        seen = []

        def fake_control(room, devs, alerted, limit=None):
            if room["name"] == "A":
                raise RuntimeError("boom")
            seen.append(room["name"])

        with mock.patch.object(t, "control_room", fake_control), \
             mock.patch.object(t, "api", lambda *a, **k: []):
            t.run_once(set())
        self.assertEqual(seen, ["B"])
        self.assertEqual(t.ROOM_FAILS["A"], 1)

    def test_clamp_target_rounds_to_half_degrees_and_limits(self):
        self.assertEqual(t.clamp_target(18.3), 18.5)
        self.assertEqual(t.clamp_target(99), t.MAX_TEMP)
        self.assertEqual(t.clamp_target(-5), t.MIN_TEMP)

    def test_max_temp_is_20_and_saved_targets_above_it_are_lowered(self):
        self.assertEqual(t.MAX_TEMP, 20.0)
        import json
        with open(t.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"A": {"target": 24.0}, "B": {"target": 19.5}}, f)
        t.load_settings()
        self.assertEqual(t.SETTINGS["A"]["target"], 20.0)
        self.assertEqual(t.SETTINGS["B"]["target"], 19.5)


class OffPeakTests(unittest.TestCase):
    def setUp(self):
        t.ROOMS[:] = [dict(ROOM_A), dict(ROOM_B)]
        t.SETTINGS.clear()
        t.SETTINGS.update({"A": {"target": 18.0, "enabled": True}, "B": {"target": 18.0, "enabled": True}})
        t.AWAY["on"] = True
        t.STATE.clear(); t.LAST_LOG.clear(); t.WAITING.clear(); t.ROOM_FAILS.clear()
        self.calls = []
        for p in (mock.patch.object(t, "OFFPEAK_SCHEDULES", t._parse_schedules([["20:45", "04:45"]])),
                  mock.patch.object(t, "AWAY_PEAK_TEMP", 8.0),
                  mock.patch.object(t, "api", self.fake_api),
                  mock.patch.object(t, "send_mail", lambda s, b: None)):
            p.start(); self.addCleanup(p.stop)

    def fake_api(self, method, path, body=None):
        if method == "GET":
            return list(self.devs.values())
        self.calls.append((path, body[0]["attributes"]["isOn"]))

    def test_window_crossing_midnight(self):
        d = lambda h, m: datetime(2026, 12, 10, h, m)
        self.assertTrue(t.in_offpeak(d(22, 0)))
        self.assertTrue(t.in_offpeak(d(3, 0)))
        self.assertTrue(t.in_offpeak(d(20, 45)))
        self.assertFalse(t.in_offpeak(d(4, 45)))
        self.assertFalse(t.in_offpeak(d(12, 0)))

    def test_away_heats_to_full_target_only_in_offpeak(self):
        self.devs = devices("s1_1", "p1_1", 11.0, False)
        with mock.patch.object(t, "in_offpeak", lambda now=None: False):
            t.control_room(ROOM_A, self.devs, set())
        self.assertEqual(self.calls, [])                     # peak: 11° is above the 8° floor
        with mock.patch.object(t, "in_offpeak", lambda now=None: True):
            t.control_room(ROOM_A, self.devs, set())
        self.assertEqual(self.calls, [("/devices/p1_1", True)])   # off-peak: heat towards 14°

    def test_frost_floor_still_heats_at_peak(self):
        self.devs = devices("s1_1", "p1_1", 7.0, False)
        with mock.patch.object(t, "in_offpeak", lambda now=None: False):
            t.control_room(ROOM_A, self.devs, set())
        self.assertEqual(self.calls, [("/devices/p1_1", True)])

    def test_max_heaters_on_makes_rooms_wait(self):
        self.devs = {**devices("s1_1", "p1_1", 10.0, False), **devices("s2_1", "p2_1", 10.0, False)}
        with mock.patch.object(t, "MAX_HEATERS_ON", 1), mock.patch.object(t, "in_offpeak", lambda now=None: True):
            t.run_once(set())
        self.assertEqual(self.calls, [("/devices/p1_1", True)])   # the second room waits


class SeasonalOffPeakTests(unittest.TestCase):
    SEASONAL = [
        {"from": "11-01", "to": "03-31", "windows": [["20:50", "04:50"]]},
        {"from": "04-01", "to": "10-31", "windows": [["23:50", "04:50"], ["14:20", "17:20"]]},
    ]

    def check(self, month, day, hour, minute):
        with mock.patch.object(t, "OFFPEAK_SCHEDULES", t._parse_schedules(self.SEASONAL)):
            return t.in_offpeak(datetime(2026, month, day, hour, minute))

    def test_winter_window(self):
        self.assertTrue(self.check(12, 10, 21, 0))
        self.assertFalse(self.check(12, 10, 20, 49))
        self.assertTrue(self.check(1, 15, 3, 0))
        self.assertFalse(self.check(12, 10, 15, 0))      # the summer afternoon window does not apply

    def test_summer_windows(self):
        self.assertTrue(self.check(7, 15, 15, 0))        # 14:20-17:20
        self.assertTrue(self.check(7, 15, 23, 55))
        self.assertFalse(self.check(7, 15, 21, 0))       # winter evening window does not apply

    def test_season_boundaries(self):
        self.assertTrue(self.check(3, 31, 22, 0))
        self.assertFalse(self.check(4, 1, 22, 0))        # summer: starts 23:50
        self.assertFalse(self.check(10, 31, 22, 0))
        self.assertTrue(self.check(11, 1, 22, 0))

    def test_simple_form_applies_all_year(self):
        with mock.patch.object(t, "OFFPEAK_SCHEDULES", t._parse_schedules([["20:45", "04:45"]])):
            self.assertTrue(t.in_offpeak(datetime(2026, 7, 1, 22, 0)))
            self.assertTrue(t.in_offpeak(datetime(2026, 12, 1, 22, 0)))


class ListDevicesTests(unittest.TestCase):
    def test_summarize_finds_sensors_and_outlets(self):
        devs = [
            {"id": "a_1", "type": "sensor", "isReachable": True, "room": {"name": "Hall "},
             "attributes": {"currentTemperature": 20.5, "customName": "Hall Temp", "model": "TIMMERFLOTTE temp/hmd sensor"}},
            {"id": "a_2", "type": "sensor", "attributes": {"currentRH": 55}},
            {"id": "b_1", "type": "outlet", "isReachable": True, "room": {"name": "Hall "},
             "attributes": {"isOn": False, "customName": "Hall Heater", "model": "GRILLPLATS Plug"}},
            {"id": "b_2", "type": "unknown", "attributes": {"currentActivePower": 0}},
        ]
        sensors, outlets = list_devices.summarize(devs)
        self.assertEqual([s["id"] for s in sensors], ["a_1"])
        self.assertEqual(sensors[0]["humidity"], 55)
        self.assertEqual(sensors[0]["room"], "Hall")
        self.assertEqual([o["id"] for o in outlets], ["b_1"])
        self.assertTrue(outlets[0]["power_meter"])


if __name__ == "__main__":
    unittest.main()
