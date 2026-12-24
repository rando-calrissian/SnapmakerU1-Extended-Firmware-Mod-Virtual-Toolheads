#!/usr/bin/env python3
"""Tests for the Spool Tags ACE hook (multiACE tag writing). Run: python3 test/test_spool_tags_ace.py

multiACE is not installed in the test, so a small fake of its tag reader stands in. Its method
names and call shapes are the ones multiACE 2.00 has (write_slot, _openspool_encode,
_rc_user_page_limit); nothing here has run against a real ACE 2 Pro.
"""
import json
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
EXTRAS = os.path.join(os.path.dirname(HERE), "root", "home", "lava", "klipper", "klippy", "extras")
sys.path.insert(0, EXTRAS)
import spool_tags_ace as sta  # noqa: E402


def decode(data):
    """The JSON out of an NDEF tag as spool_tags_writer.ndef_bytes lays it out."""
    assert data[0] == 0x03
    rec = data[2:2 + data[1]]
    tl, pl = rec[1], rec[2]
    return json.loads(rec[3 + tl:3 + tl + pl])


BASE = dict(material="PLA", color_hex="1A1A1A", brand="Sunlu", min_temp="215", max_temp="235")
EXTRAS_FULL = dict(subtype="Matte", bed=60, weight=1000, alpha="80", cost=24.99)


class Encoding(unittest.TestCase):
    def test_object_has_the_built_in_writers_fields(self):
        o = sta.openspool_object("PLA", "#1a1a1a", "Sunlu", "215", "235", EXTRAS_FULL)
        self.assertEqual(o, {"protocol": "openspool", "version": "1.0", "type": "PLA", "color_hex": "1A1A1A",
                             "brand": "Sunlu", "min_temp": 215, "max_temp": 235, "subtype": "Matte",
                             "bed_min_temp": 60, "bed_max_temp": 60, "alpha": "80", "weight": 1000, "cost": 24.99})

    def test_basic_subtype_and_empty_extras_are_left_out(self):
        o = sta.openspool_object("PLA", "FFFFFF", "", "", "", {"subtype": "Basic"})
        self.assertEqual(sorted(o), ["brand", "color_hex", "protocol", "type", "version"])

    def test_big_tag_keeps_everything(self):
        o = sta.openspool_object(*BASE.values(), EXTRAS_FULL)
        data, dropped = sta.encode_fitting(o, 129)
        self.assertEqual(dropped, [])
        self.assertEqual(decode(data)["cost"], 24.99)
        self.assertEqual(len(data) % 4, 0)

    def test_small_tag_drops_lowest_value_fields_first(self):
        o = sta.openspool_object(*BASE.values(), EXTRAS_FULL)
        data, dropped = sta.encode_fitting(o, sta.NTAG213_PAGES)
        self.assertLessEqual(len(data) // 4, sta.NTAG213_PAGES)
        self.assertEqual(dropped, list(sta.DROP_ORDER[:len(dropped)]))
        self.assertTrue(dropped and dropped[0] == "cost")
        got = decode(data)
        self.assertEqual((got["type"], got["color_hex"], got["brand"]), ("PLA", "1A1A1A", "Sunlu"))
        for k in dropped:
            self.assertNotIn(k, got)

    def test_nothing_fits_returns_none(self):
        o = sta.openspool_object(*BASE.values(), EXTRAS_FULL)
        data, dropped = sta.encode_fitting(o, 3)
        self.assertIsNone(data)


class FakeReader:
    LIMIT = 39            # NTAG213: last user page

    def __init__(self):
        self.calls = []

    @staticmethod
    def _openspool_encode(material, color_hex, brand='', min_temp='', max_temp='', version='1.0'):
        return b"ORIGINAL"

    def _rc_user_page_limit(self, idx, slot):
        if self.LIMIT == "boom":
            raise RuntimeError("cannot read page 0")
        return self.LIMIT

    def write_slot(self, idx, slot, ident, respond, max_mm=600, fmt='openspool'):
        self.calls.append((idx, slot, fmt))
        self.encoded = self._openspool_encode(ident['material'], ident['color'], ident['vendor'],
                                              ident.get('min_temp', ''), ident.get('max_temp', ''))


def fake_rc():
    cls = type("AceTagReader", (FakeReader,), {})
    return types.SimpleNamespace(AceTagReader=cls)


class Clock:
    def monotonic(self): return 1000.0


class FakeGcode:
    def __init__(self): self.cmds, self.ran = {}, []
    def register_command(self, name, fn, desc=None): self.cmds[name] = fn
    def run_script_from_command(self, s): self.ran.append(s)


class FakePrinter:
    def __init__(self, state="standby"):
        self.gcode, self.state = FakeGcode(), state
    def get_reactor(self): return Clock()
    def lookup_object(self, name, default=None):
        if name == "gcode": return self.gcode
        if name == "print_stats": return types.SimpleNamespace(get_status=lambda t: {"state": self.state})
        return default
    def register_event_handler(self, *a): pass


class Cfg:
    def __init__(self, p): self.p = p
    def get_printer(self): return self.p


class Gcmd:
    class error(Exception): pass
    def __init__(self, **kw): self.kw = {k.upper(): v for k, v in kw.items()}; self.out = []
    def get(self, k, d=None): return self.kw.get(k, d)
    def get_int(self, k, d=None, minval=None, maxval=None):
        if k not in self.kw:
            if d is None: raise self.error("missing " + k)
            return d
        return int(self.kw[k])
    def get_float(self, k, d=None, minval=None, maxval=None): return float(self.kw.get(k, d))
    def respond_info(self, m): self.out.append(m)


def hooked(state="standby"):
    p = FakePrinter(state)
    m = sta.SpoolTagsAce(Cfg(p))
    rc = fake_rc()
    m.installed, m.reason = m.install(rc)
    return m, p, rc.AceTagReader()


IDENT = dict(material="PLA", color="1A1A1A", vendor="Sunlu", min_temp="215", max_temp="235")


class Hook(unittest.TestCase):
    def test_plain_multiace_write_is_untouched(self):
        m, p, r = hooked()
        r.write_slot(0, 1, IDENT, lambda s: None)
        self.assertEqual(r.encoded, b"ORIGINAL")           # no RFID_WRITE_ACE request: multiACE's own tag

    def test_request_gets_the_fuller_tag_once(self):
        m, p, r = hooked()
        m.record(0, 1, EXTRAS_FULL)
        r.LIMIT = 135 * 1 + 3                               # NTAG215-ish
        r.write_slot(0, 1, IDENT, lambda s: None)
        self.assertEqual(decode(r.encoded)["subtype"], "Matte")
        r.write_slot(0, 1, IDENT, lambda s: None)           # the request was used up
        self.assertEqual(r.encoded, b"ORIGINAL")

    def test_request_is_for_one_slot(self):
        m, p, r = hooked()
        m.record(0, 1, EXTRAS_FULL)
        r.write_slot(0, 2, IDENT, lambda s: None)
        self.assertEqual(r.encoded, b"ORIGINAL")

    def test_small_tag_reports_what_was_left_off(self):
        m, p, r = hooked()
        said = []
        m.record(0, 0, EXTRAS_FULL)
        r.write_slot(0, 0, IDENT, said.append)
        got = decode(r.encoded)
        self.assertNotIn("cost", got)
        self.assertEqual(got["type"], "PLA")
        self.assertTrue(said and "left off" in said[0] and "cost" in said[0])
        self.assertNotIn("verified", said[0].lower())

    def test_unreadable_tag_size_assumes_ntag213(self):
        m, p, r = hooked()
        r.LIMIT = "boom"
        m.record(0, 0, EXTRAS_FULL)
        r.write_slot(0, 0, IDENT, lambda s: None)
        self.assertLessEqual(len(r.encoded) // 4, sta.NTAG213_PAGES)

    def test_nothing_fits_falls_back_to_multiace(self):
        m, p, r = hooked()
        r.LIMIT = 5
        m.record(0, 0, EXTRAS_FULL)
        r.write_slot(0, 0, IDENT, lambda s: None)
        self.assertEqual(r.encoded, b"ORIGINAL")           # multiACE then refuses with its own message

    def test_install_is_idempotent_and_checks_the_class(self):
        m, p, r = hooked()
        rc = fake_rc()
        self.assertEqual(m.install(rc), (True, "hooked"))
        self.assertEqual(m.install(rc), (True, "hooked"))
        ok, why = m.install(types.SimpleNamespace(AceTagReader=type("X", (), {})))
        self.assertFalse(ok)
        ok, why = m.install(types.SimpleNamespace())
        self.assertFalse(ok)


class Command(unittest.TestCase):
    def test_runs_ace_tag_write_and_records_extras(self):
        m, p, r = hooked()
        g = Gcmd(ACE=0, SLOT=2, MATERIAL="PLA", COLOR="1A1A1A", BRAND='Sun "lu"', MINTEMP=215, MAXTEMP=235,
                 SUBTYPE="Matte", BED=60, WEIGHT=1000)
        m.cmd_write(g)
        self.assertEqual(p.gcode.ran, ['ACE_TAG_WRITE ACE=0 SLOT=2 FORMAT=openspool MATERIAL=PLA COLOR=1A1A1A '
                                       'MINTEMP=215 MAXTEMP=235 BRAND="Sun lu"'])
        ex = m.take(0, 2)
        self.assertEqual((ex["subtype"], ex["bed"], ex["weight"]), ("Matte", 60, 1000))
        self.assertIsNone(m.take(0, 2))

    def test_refuses_while_printing_and_when_not_hooked(self):
        m, p, r = hooked("printing")
        with self.assertRaises(Gcmd.error):
            m.cmd_write(Gcmd(ACE=0, SLOT=0))
        m.installed, m.reason = False, "multiACE is not loaded"
        p.state = "standby"
        with self.assertRaises(Gcmd.error) as e:
            m.cmd_write(Gcmd(ACE=0, SLOT=0))
        self.assertIn("multiACE is not loaded", str(e.exception))
        self.assertEqual(p.gcode.ran, [])

    def test_bad_alpha_is_refused_and_failed_write_forgets_the_request(self):
        m, p, r = hooked()
        with self.assertRaises(Gcmd.error):
            m.cmd_write(Gcmd(ACE=0, SLOT=0, ALPHA="zz"))
        def boom(s): raise RuntimeError("busy")
        p.gcode.run_script_from_command = boom
        with self.assertRaises(RuntimeError):
            m.cmd_write(Gcmd(ACE=0, SLOT=0))
        self.assertIsNone(m.take(0, 0))


if __name__ == "__main__":
    unittest.main()
