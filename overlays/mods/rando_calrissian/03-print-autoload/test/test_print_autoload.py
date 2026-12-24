#!/usr/bin/env python3
"""Tests for the Print Autoload Klipper module. Run: python3 test/test_print_autoload.py"""
import importlib.util
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.dirname(HERE)
SRC = os.path.join(MOD, "root", "home", "lava", "klipper", "klippy", "extras", "print_autoload.py")
CFG = os.path.join(MOD, "root", "usr", "local", "share", "firmware-config", "tweaks", "klipper", "print_autoload.cfg")
YAML = os.path.join(MOD, "root", "usr", "local", "share", "firmware-config", "functions",
                    "31_settings_snapmaker_components_print_autoload.yaml")

spec = importlib.util.spec_from_file_location("print_autoload", SRC)
pa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pa)


class Cfg:
    def __init__(self, printer, enabled=True):
        self.printer, self.enabled = printer, enabled
    def get_printer(self): return self.printer
    def getboolean(self, name, default=None): return self.enabled


class Gcode:
    def __init__(self, printer):
        self.printer = printer
        self.commands, self.run, self.said = {}, [], []
    def register_command(self, name, fn, desc=None): self.commands[name] = fn
    def run_script_from_command(self, script):
        self.run.append(script)
        if self.printer.on_run: self.printer.on_run(script)
    def respond_info(self, msg): self.said.append(msg)


class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)


class Printer:
    """Just enough of Klipper's printer for the module."""
    def __init__(self):
        self.gcode = Gcode(self)
        self.objects = {'gcode': self.gcode}
        self.handlers, self.on_run = {}, None
        self.feed = {}                       # 'extruderN' -> channel status
        self.sensors = {}
        self.ptc_calls = 0
        self.extruders_used = [False] * 4
        self.map_table = list(range(4))
        self.state = 'standby'
        ptc = Obj(set_new_print_info=self._orig,
                  get_status=lambda eventtime=None: {'extruders_used': self.extruders_used,
                                                    'extruder_map_table': self.map_table})
        self.objects['print_task_config'] = ptc
        self.objects['print_stats'] = Obj(state='standby')
        self.objects['filament_feed left'] = Obj(get_status=lambda t: dict(self.feed))
    def _orig(self): self.ptc_calls += 1
    def lookup_object(self, name, default=None): return self.objects.get(name, default)
    def lookup_objects(self, module=None):
        return [(k, v) for k, v in self.objects.items() if k == module or k.startswith(module + ' ')]
    def register_event_handler(self, ev, fn): self.handlers[ev] = fn
    def set_sensor(self, n, detected):
        self.objects['filament_motion_sensor e%d_filament' % n] = Obj(get_status=lambda t, d=detected: {'filament_detected': d})


def channel(state, port=True, auto=True):
    return {'module_exist': True, 'filament_detected': port, 'channel_state': state,
            'disable_auto': not auto, 'channel_error': 'ok'}


def make(enabled=True):
    printer = Printer()
    mod = pa.PrintAutoload(Cfg(printer, enabled))
    printer.handlers['klippy:ready']()
    return printer, mod


class Classify(unittest.TestCase):
    def test_states(self):
        self.assertEqual(pa.classify(channel('load_finish')), 'loaded')
        self.assertEqual(pa.classify(channel('preload_finish')), 'lane')
        self.assertEqual(pa.classify(channel('preload_finish', port=False)), 'none')
        self.assertEqual(pa.classify(channel('load_heating')), 'busy')
        self.assertEqual(pa.classify(channel('unload_doing')), 'unloading')
        self.assertEqual(pa.classify(None), 'unknown')

    def test_inconclusive_state_asks_the_sensor(self):
        self.assertEqual(pa.classify(channel('load_fail'), True), 'loaded')
        self.assertEqual(pa.classify(channel('load_fail'), False), 'lane')
        self.assertEqual(pa.classify(channel('load_fail', port=False), False), 'none')


class Plan(unittest.TestCase):
    def test_only_spooled_in_filament_is_loaded(self):
        chans = {0: channel('load_finish'), 1: channel('preload_finish'), 2: channel('preload_finish', port=False),
                 3: channel('preload_finish', auto=False)}
        to_load, notes = pa.plan([0, 1, 2, 3], chans)
        self.assertEqual(to_load, [1])
        self.assertEqual([n for n, _ in notes], [2, 3])
        self.assertIn("auto mode is off", notes[1][1])

    def test_busy_and_unknown_are_reported_not_loaded(self):
        to_load, notes = pa.plan([0, 1], {0: channel('load_feeding')})
        self.assertEqual(to_load, [])
        self.assertEqual(len(notes), 2)


class Files(unittest.TestCase):
    def test_tools_in_file(self):
        with tempfile.NamedTemporaryFile('wb', suffix='.gcode', delete=False) as f:
            f.write(b"; header\nT0\nG1 X1\nT2 A0\n  T3\nT12x\nT1\nM104 T1\n")
            path = f.name
        try:
            self.assertEqual(pa.tools_in_file(path), [0, 1, 2, 12])
        finally:
            os.unlink(path)
        self.assertEqual(pa.tools_in_file('/nonexistent'), [])

    def test_parse_list(self):
        self.assertEqual(pa.parse_list("0, 2,3"), [0, 2, 3])
        self.assertEqual(pa.parse_list(""), [])


class Hook(unittest.TestCase):
    def setUp(self):
        self.p, self.m = make()
        self.p.feed = {'extruder0': channel('load_finish'), 'extruder1': channel('preload_finish'),
                       'extruder2': channel('preload_finish', port=False), 'extruder3': channel('preload_finish')}
        self.p.extruders_used = [True, True, False, False]

    def test_print_start_loads_what_is_spooled_in(self):
        def load(script):
            self.p.feed['extruder1'] = channel('load_finish')
        self.p.on_run = load
        self.p.objects['print_task_config'].set_new_print_info()
        self.assertEqual(self.p.ptc_calls, 1)                          # the original still runs, first
        self.assertEqual(self.p.gcode.run, ["AUTO_FEEDING EXTRUDER=1 LOAD=1"])
        self.assertTrue(any("T1 loaded" in s for s in self.p.gcode.said))

    def test_unused_toolheads_are_left_alone(self):
        self.p.objects['print_task_config'].set_new_print_info()
        self.assertNotIn("AUTO_FEEDING EXTRUDER=3 LOAD=1", self.p.gcode.run)

    def test_nothing_to_do_when_all_loaded(self):
        self.p.extruders_used = [True, False, False, False]
        self.p.objects['print_task_config'].set_new_print_info()
        self.assertEqual(self.p.gcode.run, [])

    def test_a_failed_load_is_reported_and_the_print_still_starts(self):
        self.p.objects['print_task_config'].set_new_print_info()      # feed state never changes
        self.assertEqual(self.p.gcode.run, ["AUTO_FEEDING EXTRUDER=1 LOAD=1"])
        self.assertTrue(any("T1 did not finish loading" in s for s in self.p.gcode.said))

    def test_an_exception_does_not_break_print_start(self):
        def boom(script): raise RuntimeError("heater error")
        self.p.on_run = boom
        self.p.objects['print_task_config'].set_new_print_info()      # must not raise
        self.assertTrue(any("loading T1 failed" in s for s in self.p.gcode.said))

    def test_resume_is_not_a_new_print(self):
        self.p.objects['print_stats'].state = 'paused'
        self.p.objects['print_task_config'].set_new_print_info()
        self.assertEqual(self.p.gcode.run, [])

    def test_disabled(self):
        p, m = make(enabled=False)
        p.feed = {'extruder1': channel('preload_finish')}
        p.extruders_used = [False, True, False, False]
        p.objects['print_task_config'].set_new_print_info()
        self.assertEqual(p.gcode.run, [])

    def test_falls_back_to_the_files_tool_changes(self):
        self.p.extruders_used = [False] * 4
        self.p.map_table = [0, 1, 2, 3]
        with tempfile.NamedTemporaryFile('wb', suffix='.gcode', delete=False) as f:
            f.write(b"T1\nG1 X1\n")
            path = f.name
        self.p.objects['virtual_sdcard'] = Obj(current_file=Obj(name=path))
        try:
            self.p.objects['print_task_config'].set_new_print_info()
        finally:
            os.unlink(path)
        self.assertEqual(self.p.gcode.run, ["AUTO_FEEDING EXTRUDER=1 LOAD=1"])

    def test_hook_is_installed_once(self):
        self.p.handlers['klippy:ready']()
        self.p.objects['print_task_config'].set_new_print_info()
        self.assertEqual(self.p.ptc_calls, 1)
        self.assertEqual(self.p.gcode.run.count("AUTO_FEEDING EXTRUDER=1 LOAD=1"), 1)


class Command(unittest.TestCase):
    class G:
        def __init__(self, params): self.params, self.said = params, []
        def get(self, k, d=None): return self.params.get(k, d)
        def get_int(self, k, d=None): return int(self.params[k]) if k in self.params else d
        def respond_info(self, m): self.said.append(m)
        def error(self, m): return RuntimeError(m)

    def test_dry_run_reports_without_loading(self):
        p, m = make()
        p.feed = {'extruder1': channel('preload_finish')}
        g = self.G({'EXTRUDERS': '1', 'DRYRUN': '1'})
        m.cmd_PRINT_AUTOLOAD(g)
        self.assertEqual(p.gcode.run, [])
        self.assertTrue(any("would load" in s for s in g.said))

    def test_refused_while_printing(self):
        p, m = make()
        p.objects['print_stats'].state = 'printing'
        with self.assertRaises(RuntimeError):
            m.cmd_PRINT_AUTOLOAD(self.G({}))

    def test_bad_list(self):
        p, m = make()
        with self.assertRaises(RuntimeError):
            m.cmd_PRINT_AUTOLOAD(self.G({'EXTRUDERS': 'a,b'}))


class Packaging(unittest.TestCase):
    def test_cfg_section(self):
        self.assertIn("[print_autoload]", open(CFG).read())

    def test_toggle_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        item = yaml.safe_load(open(YAML))["settings"]["snapmaker_components"]["items"]["print_autoload"]
        self.assertEqual(item["default"], "disabled")
        self.assertEqual(set(item["options"]), {"enabled", "disabled"})


if __name__ == "__main__":
    unittest.main()
