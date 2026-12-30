#!/usr/bin/env python3
"""Tests for the Spool Tags card helpers and the mod's loader script / config.

Needs node. Run: python3 test/test_spool_tags_card.py
The card's DOM is not exercised here (no browser in this test); the logic that
builds the G-code and decides when to prompt is.
"""
import json
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.dirname(HERE)
CARD = os.path.join(MOD, "root", "home", "lava", "fluidd", "spool-tags-card.js")
LOADER = os.path.join(MOD, "scripts", "01-load-spool-tags-card.sh")
WRITER_MOD = MOD                      # one overlay holds the writer and the card


def js(expr):
    """Evaluate a JS expression against the card's exported helpers; returns JSON."""
    code = "const a=require(%s);console.log(JSON.stringify(%s))" % (json.dumps(CARD), expr)
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


SPOOL = {"id": 7, "remaining_weight": 812.4, "filament": {
    "name": "Matte Black", "material": "PLA", "color_hex": "1a1a1a", "weight": 1000,
    "settings_extruder_temp": 215, "settings_bed_temp": 60, "vendor": {"name": "Sunlu"},
    "extra": {"variant": "\"Matte\""}}}


class Helpers(unittest.TestCase):
    def test_uid_hex(self):
        self.assertEqual(js("a.uidHex([4,161,178,195,212,229,246])"), "04A1B2C3D4E5F6")
        self.assertEqual(js("a.uidHex([0,0,0,0])"), "")
        self.assertEqual(js("a.uidHex(null)"), "")

    def test_needs_prompt(self):
        info = [{"CARD_UID": [1, 2, 3, 4], "OFFICIAL": False}, {"CARD_UID": [0, 0, 0, 0]},
                {"CARD_UID": [9, 9, 9, 9], "OFFICIAL": True}, {"CARD_UID": [5, 6, 7, 8]}]
        ptc = {"filament_spool_id": [0, 0, 0, 12]}
        run = lambda ch, printing="false": js("a.needsPrompt(%d,%s,%s,%s)" % (
            ch, json.dumps(info), json.dumps(ptc), printing))
        self.assertTrue(run(0))            # tag, unlinked
        self.assertFalse(run(1))           # no tag
        self.assertFalse(run(2))           # official Snapmaker tag
        self.assertFalse(run(3))           # already linked to spool 12
        self.assertFalse(run(0, "true"))   # never while printing
        stale = lambda ch, printing="false": js("a.needsPrompt(%d,%s,%s,%s,true)" % (
            ch, json.dumps(info), json.dumps(ptc), printing))
        self.assertTrue(stale(3))          # a spool is on the head, but the tag belongs to none
        self.assertFalse(stale(1))
        self.assertFalse(stale(2))
        self.assertFalse(stale(3, "true"))

    def test_tag_linked(self):
        linked = lambda spools, uid="04B6B92BCE2A81": js("a.tagLinked(%s,'%s')" % (json.dumps(spools), uid))
        self.assertTrue(linked([{"extra": {"card_uids": '"04AA, 04b6b92bce2a81"'}}]))
        self.assertTrue(linked([{"id": 1}, {"tags": [{"uid": "04b6b92bce2a81"}]}]))
        self.assertFalse(linked([{"extra": {"card_uids": '"04B6B92BCE2A8"'}, "tags": []}, {"extra": None}]))
        self.assertFalse(linked([]))

    def test_write_command(self):
        cmd = js("a.writeCommand(1,%s,'04A1B2C3',false)" % json.dumps(SPOOL))
        self.assertEqual(cmd, 'RFID_WRITE_SPOOL CHANNEL=1 BRAND="Sunlu" TYPE=PLA SUBTYPE="Matte" '
                              'COLOR=1A1A1A TEMP=215 BED=60 WEIGHT=1000 UID=04A1B2C3')
        self.assertTrue(js("a.writeCommand(1,%s,'04A1B2C3',true)" % json.dumps(SPOOL)).endswith("OVERWRITE=1"))

    def test_write_command_is_clean_and_optional_fields_drop(self):
        s = {"id": 1, "filament": {"material": "PETG", "vendor": {"name": 'Bad "Brand"\n\\x'}}}
        cmd = js("a.writeCommand(0,%s,'',false)" % json.dumps(s))
        self.assertEqual(cmd, 'RFID_WRITE_SPOOL CHANNEL=0 BRAND="Bad Brand x" TYPE=PETG')
        self.assertNotIn('"', cmd.replace('BRAND="', "").replace('x"', "x"))
        self.assertIsNone(js("a.writeCommand(0,{id:1,filament:{}},'AA',false)"))

    def test_multicolor_uses_first_colour(self):
        s = {"id": 2, "filament": {"material": "PLA", "multi_color_hexes": "ff0000,00ff00", "color_hex": "000000"}}
        self.assertEqual(js("a.spoolColor(%s.filament)" % json.dumps(s)), "FF0000")

    def test_link_command(self):
        self.assertEqual(js("a.linkCommand(2,7)"), "SET_SPOOL_ID CHANNEL=2 SPOOL_ID=7")

    def test_filter_spools(self):
        spools = [SPOOL, {"id": 3, "filament": {"material": "PETG", "name": "Clear", "vendor": {"name": "Prusament"}}},
                  {"id": 9, "archived": True, "filament": {"material": "PLA", "name": "Old"}}]
        self.assertEqual([s["id"] for s in js("a.filterSpools(%s,'')" % json.dumps(spools))], [3, 7])   # archived hidden, by id
        self.assertEqual([s["id"] for s in js("a.filterSpools(%s,'sunlu pla')" % json.dumps(spools))], [7])
        self.assertEqual(js("a.filterSpools(%s,'zzz')" % json.dumps(spools)), [])

    def test_proxy_answer_is_read_in_both_shapes(self):
        # Moonraker returns the Spoolman JSON directly, or wrapped when use_v2_response is set.
        self.assertEqual(js("a.unwrap([{id:1}])"), [{"id": 1}])
        self.assertEqual(js("a.unwrap({response:[{id:1}],response_headers:{},error:null})"), [{"id": 1}])
        self.assertEqual(js("a.unwrap({id:5,filament:{}})"), {"id": 5, "filament": {}})   # a spool is not a wrapper
        self.assertEqual(js("(()=>{try{a.unwrap({response:null,response_headers:{},error:{message:'boom'}})}catch(e){return e.message}})()"), "boom")

    def test_new_spool_helpers(self):
        self.assertEqual(js("a.densityFor('PLA+')"), 1.24)
        self.assertEqual(js("a.densityFor('petg-cf')"), 1.27)
        self.assertEqual(js("a.densityFor('Mystery')"), 1.24)
        self.assertEqual(js("a.findVendor([{id:1,name:'Sunlu'}],' sunlu ')"), {"id": 1, "name": "Sunlu"})
        self.assertIsNone(js("a.findVendor([{id:1,name:'Sunlu'}],'Polymaker')"))
        fils = [{"id": 10, "name": "Matte Black", "material": "PLA", "vendor": {"id": 1}}]
        self.assertEqual(js("a.findFilament(%s,1,'matte black','pla')" % json.dumps(fils))["id"], 10)
        self.assertIsNone(js("a.findFilament(%s,2,'Matte Black','PLA')" % json.dumps(fils)))
        form = {"vendor": "Sunlu", "name": " Silk Gold ", "material": "PLA", "color": "#ffd700", "temp": "215", "bed": "", "weight": "1000"}
        self.assertEqual(js("a.filamentBody(%s,3)" % json.dumps(form)),
                         {"vendor_id": 3, "material": "PLA", "density": 1.24, "diameter": 1.75, "name": "Silk Gold",
                          "color_hex": "FFD700", "settings_extruder_temp": 215, "weight": 1000})
        self.assertEqual(js("a.formProblem({vendor:'',material:'PLA'})"), "Enter a vendor.")
        self.assertTrue(js("a.formProblem({vendor:'x',material:' '})"))
        self.assertEqual(js("a.formProblem({vendor:'x',material:'PLA'})"), "")

    def test_catalog_search_merges_own_filaments_and_spoolmandb(self):
        mine = [{"id": 10, "name": "Matte Black", "material": "PLA", "color_hex": "1A1A1A", "vendor": {"name": "Sunlu"}},
                {"id": 11, "name": "Charcoal", "material": "PLA", "external_id": "poly_charcoal", "vendor": {"name": "Polymaker"}}]
        db = [{"id": "sunlu_mb", "manufacturer": "Sunlu", "name": "Matte Black", "material": "PLA"},
              {"id": "poly_charcoal", "manufacturer": "Polymaker", "name": "Charcoal", "material": "PLA"},
              {"id": "poly_teal", "manufacturer": "Polymaker", "name": "Teal", "material": "PLA"}]
        r = js("a.catalogSearch(%s,%s,'pla',30)" % (json.dumps(mine), json.dumps(db)))
        self.assertEqual([f["id"] for f in r["mine"]], [10, 11])
        self.assertEqual([e["id"] for e in r["db"]], ["poly_teal"])     # owned entries are not offered twice
        self.assertEqual(js("a.catalogSearch([],[],' ',30)"), {"mine": [], "db": []})

    def test_filament_from_spoolmandb_entry(self):
        e = {"id": "poly_teal", "manufacturer": "Polymaker", "name": "Teal", "material": "PLA", "density": 1.31,
             "weights": [{"weight": 1000, "spool_weight": 140}], "diameters": [1.75], "color_hex": "#00ffaa",
             "extruder_temp": 210, "bed_temp": 60}
        self.assertEqual(js("a.filamentBodyFromExternal(%s,4)" % json.dumps(e)),
                         {"vendor_id": 4, "name": "Teal", "material": "PLA", "density": 1.31, "diameter": 1.75,
                          "external_id": "poly_teal", "weight": 1000, "spool_weight": 140, "color_hex": "00FFAA",
                          "settings_extruder_temp": 210, "settings_bed_temp": 60})
        multi = {"id": "x", "manufacturer": "eSun", "name": "Rainbow", "material": "PLA", "color_hexes": ["ff0000", "00ff00"],
                 "multi_color_direction": "longitudinal"}
        b = js("a.filamentBodyFromExternal(%s,1)" % json.dumps(multi))
        self.assertEqual((b["multi_color_hexes"], b["multi_color_direction"]), ("FF0000,00FF00", "longitudinal"))
        self.assertNotIn("color_hex", b)

    def test_rfid_scan_macro_renders_the_right_commands(self):
        try:
            import jinja2
        except ImportError:
            self.skipTest("jinja2 not installed")
        cfg = os.path.join(WRITER_MOD, "root", "usr", "local", "share", "firmware-config", "tweaks", "klipper", "spool_tags.cfg")
        text = open(cfg).read()
        body = text.split("[gcode_macro RFID_SCAN]")[1].split("\n[", 1)[0].split("gcode:\n", 1)[1]
        body = "\n".join(l[4:] if l.startswith("    ") else l for l in body.splitlines())
        env = jinja2.Environment("{%", "%}", "{", "}", extensions=["jinja2.ext.do"])   # Klipper's delimiters

        def render(slot=None, state="standby"):
            params = {} if slot is None else {"SLOT": slot}
            out = env.from_string(body).render(params=params, printer={"print_stats": {"state": state}})
            return [l.strip() for l in out.splitlines() if l.strip()]
        self.assertEqual(render("1")[0], "FILAMENT_DT_UPDATE CHANNEL=0")
        self.assertEqual(render("4")[0], "FILAMENT_DT_UPDATE CHANNEL=3")
        self.assertEqual([l for l in render() if l.startswith("FILAMENT")],
                         ["FILAMENT_DT_UPDATE CHANNEL=%d" % c for c in range(4)])
        self.assertEqual([l for l in render("ALL") if l.startswith("FILAMENT")], [l for l in render() if l.startswith("FILAMENT")])
        for bad in ("0", "5", "x"):
            r = render(bad)
            self.assertFalse([l for l in r if l.startswith("FILAMENT")], bad)
            self.assertIn("must be 1 to 4", r[0])
        for state in ("printing", "paused"):
            r = render("2", state)
            self.assertFalse([l for l in r if l.startswith("FILAMENT")])
            self.assertIn("not while printing", r[0])

    def test_rfid_rewrite_macro_raises_a_request(self):
        try:
            import jinja2
        except ImportError:
            self.skipTest("jinja2 not installed")
        cfg = os.path.join(WRITER_MOD, "root", "usr", "local", "share", "firmware-config", "tweaks", "klipper", "spool_tags.cfg")
        text = open(cfg).read()
        body = text.split("[gcode_macro RFID_REWRITE]")[1].split("gcode:\n", 1)[1]
        body = "\n".join(l[4:] if l.startswith("    ") else l for l in body.splitlines())
        env = jinja2.Environment("{%", "%}", "{", "}", extensions=["jinja2.ext.do"])

        def render(slot=None, state="standby", stamp=5):
            params = {} if slot is None else {"SLOT": slot}
            printer = {"print_stats": {"state": state}, "gcode_macro RFID_REWRITE": {"stamp": stamp, "slot": 0}}
            out = env.from_string(body).render(params=params, printer=printer)
            return [l.strip() for l in out.splitlines() if l.strip()]
        r = render("3")
        self.assertEqual(r[0], "FILAMENT_DT_UPDATE CHANNEL=2")
        self.assertIn("SET_GCODE_VARIABLE MACRO=RFID_REWRITE VARIABLE=slot VALUE=3", r)
        self.assertIn("SET_GCODE_VARIABLE MACRO=RFID_REWRITE VARIABLE=stamp VALUE=6", r)
        for bad in (None, "0", "5", "all"):
            r = render(bad)
            self.assertFalse([l for l in r if l.startswith(("FILAMENT", "SET_"))], bad)
            self.assertIn("SLOT must be 1 to 4", r[0])
        r = render("1", "printing")
        self.assertFalse([l for l in r if l.startswith(("FILAMENT", "SET_"))])
        self.assertIn("not while printing", r[0])

    def test_rewrite_request_only_on_a_new_stamp(self):
        self.assertEqual(js("a.rewriteRequest(null,{stamp:3,slot:2})"), -1)    # first look: never asks
        self.assertEqual(js("a.rewriteRequest(3,{stamp:3,slot:2})"), -1)       # nothing new
        self.assertEqual(js("a.rewriteRequest(3,{stamp:4,slot:2})"), 1)
        self.assertEqual(js("a.rewriteRequest(0,{stamp:1,slot:4})"), 3)
        self.assertEqual(js("a.rewriteRequest(3,{stamp:0,slot:0})"), -1)       # Klipper restarted
        self.assertEqual(js("a.rewriteRequest(3,{stamp:4,slot:9})"), -1)

    def test_ace_slots_to_offer(self):
        ace = {"spool_mode": "spoollink", "spool_binding": {"0_1": "5"}, "aces": [
            {"idx": 0, "connected": True, "community_fw": "ace2_open", "slots": [
                {"index": 0, "uid": "04A1B2C3D4E5F6", "tag_format": "openspool"},
                {"index": 1, "uid": "04A1B2C3D4E5F7", "tag_format": "openspool"},   # bound
                {"index": 2, "uid": "A1B2C3D4", "tag_format": "mifare"},              # MIFARE, 4-byte UID
                {"index": 3, "uid": ""}]},
            {"idx": 1, "connected": True, "community_fw": "", "slots": [
                {"index": 0, "uid": "04A1B2C3D4E5F8"}]}]}                              # stock firmware
        self.assertEqual(js("a.aceSlots(%s)" % json.dumps(ace)), [{"idx": 0, "slot": 0, "uid": "04A1B2C3D4E5F6"}])
        ace["spool_mode"] = "local"
        self.assertEqual(js("a.aceSlots(%s)" % json.dumps(ace)), [])
        self.assertEqual(js("a.aceSlots(null)"), [])

    def test_ace_write_command(self):
        cmd = js("a.aceWriteCommand(0,2,%s)" % json.dumps(SPOOL))
        self.assertEqual(cmd, 'RFID_WRITE_ACE ACE=0 SLOT=2 MATERIAL=PLA BRAND="Sunlu" COLOR=1A1A1A '
                              'SUBTYPE="Matte" MINTEMP=215 MAXTEMP=235 BED=60 WEIGHT=1000')
        self.assertIsNone(js("a.aceWriteCommand(0,0,{'filament':{}})".replace("'", '"')))
        self.assertEqual(js("a.aceLabel(0,2)"), "MMU 1, slot 3")

    def test_card_uids_patch(self):
        sp = {"id": 7, "extra": {"card_uids": "\"AA11,BB22\"", "other": "\"x\""}}
        body = js("a.cardUidsPatch(%s,'CC33')" % json.dumps(sp))
        self.assertEqual(json.loads(body["extra"]["card_uids"]), "AA11,BB22,CC33")
        self.assertEqual(body["extra"]["other"], "\"x\"")
        self.assertIsNone(js("a.cardUidsPatch(%s,'BB22')" % json.dumps(sp)))
        self.assertEqual(json.loads(js("a.cardUidsPatch({'id':1},'CC33')".replace("'", '"'))["extra"]["card_uids"]), "CC33")

    def test_ace_binding_and_bind_command(self):
        ace = {"spool_binding": {"0_0": "3", "0_1": "4"},
               "spools": {"3": {"spoolman_id": "7"}, "4": {"spoolman_id": "9"}, "6": {"spoolman_id": "11"}}}
        j = json.dumps(ace)
        self.assertEqual(js("a.aceBinding(%s,0,0,7)" % j), "bound")
        self.assertEqual(js("a.aceBinding(%s,0,1,7)" % j), "other")
        self.assertEqual(js("a.aceBinding(%s,0,2,7)" % j), "none")
        self.assertEqual(js("a.aceBindCommand(%s,0,2,{id:11,filament:{}})" % j), "ACE_SPOOL_ASSIGN ACE=0 SLOT=2 ID=6")
        fresh = dict(SPOOL, id=8)                # not in multiACE's table yet
        add = js("a.aceBindCommand(%s,0,2,%s)" % (j, json.dumps(fresh)))
        self.assertTrue(add.startswith('ACE_SPOOL_ADD MATERIAL=PLA VENDOR="Sunlu" SPOOLMAN_ID=8 ACE=0 SLOT=2'), add)

    def test_tag_has_data(self):
        self.assertTrue(js("a.tagHasData({MAIN_TYPE:'PLA'})"))
        self.assertFalse(js("a.tagHasData({MAIN_TYPE:'NONE'})"))
        self.assertFalse(js("a.tagHasData({})"))


class Packaging(unittest.TestCase):
    def test_loader_script_is_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            idx = os.path.join(root, "home", "lava", "fluidd")
            os.makedirs(idx)
            with open(os.path.join(idx, "index.html"), "w") as f:
                f.write("<html><body>\n</body></html>\n")
            for _ in range(2):
                subprocess.run(["bash", LOADER, root], check=True, capture_output=True)
            text = open(os.path.join(idx, "index.html")).read()
            self.assertEqual(text.count("/spool-tags-card.js"), 1)

    def test_cfg_loads_all_sections(self):
        cfg = open(os.path.join(WRITER_MOD, "root", "usr", "local", "share", "firmware-config",
                                "tweaks", "klipper", "spool_tags.cfg")).read()
        sections = [l.strip() for l in cfg.splitlines() if l.startswith("[")]
        self.assertEqual(sections, ["[paxx_ntag_hooks]", "[spool_tags_writer]", "[spool_tags_ace]", "[gcode_macro RFID_SCAN]", "[gcode_macro RFID_REWRITE]"])

    def test_toggle_yaml_parses_and_checks_detection_mode(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        path = os.path.join(WRITER_MOD, "root", "usr", "local", "share", "firmware-config", "functions",
                            "30_settings_snapmaker_components_spool_tags.yaml")
        data = yaml.safe_load(open(path))
        item = data["settings"]["snapmaker_components"]["items"]["spool_tags"]
        self.assertEqual(item["default"], "disabled")
        self.assertIn("snapmaker", json.dumps(item["options"]["enabled"]["cmd"]))

    def test_extras_present(self):
        for name in ("spool_tags_writer.py", "paxx_ntag_hooks.py"):
            self.assertTrue(os.path.isfile(os.path.join(WRITER_MOD, "root", "home", "lava", "klipper",
                                                        "klippy", "extras", name)), name)


if __name__ == "__main__":
    unittest.main()
