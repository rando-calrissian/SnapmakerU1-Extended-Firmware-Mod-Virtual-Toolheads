#!/usr/bin/env python3
"""Tests for the AP2 Purifier Klipper module, against a small HTTP server that stands
in for the bridge. Run: python3 test/test_ap2_purifier.py"""
import importlib.util
import json
import os
import re
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl, urlparse

MOD = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARE = os.path.join(MOD, "root", "usr", "local", "share", "firmware-config")
SRC = os.path.join(MOD, "root", "home", "lava", "klipper", "klippy", "extras", "ap2_purifier.py")
spec = importlib.util.spec_from_file_location("ap2_purifier", SRC)
ap2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ap2)
ap2.POLL_TIME = 0.03


class FakeBridge:
    def __init__(self):
        self.calls, self.level, self.fault, self.connected = [], 0, 0, True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlparse(self.path)
                q = dict(parse_qsl(url.query))
                if url.path != '/status':
                    outer.calls.append((url.path, q))
                if url.path == '/fan':
                    outer.level = 0 if q['level'] == 'auto' else int(q['level'])
                elif url.path == '/off' and 'delay' not in q:
                    outer.level = 0
                body = json.dumps({'connected': outer.connected, 'pending': False, 'mode': 'manual',
                                   'level': outer.level, 'fault': outer.fault, 'fault_text': 'door',
                                   'requests': []}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args): pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)


class Gcmd:
    error = ValueError
    def __init__(self, **p): self.p, self.said = p, []
    def get(self, name, default=None): return self.p.get(name, default)
    def get_float(self, name, default=None): return float(self.p.get(name, default))
    def get_int(self, name, default=None, minval=None, maxval=None):
        return int(self.p[name]) if name in self.p else default
    def respond_info(self, text): self.said.append(text)


class Printer:
    """Just enough of Klipper for the module."""
    def __init__(self):
        self.said, self.commands, self.mux, self.handlers = [], {}, {}, {}
        self.objects = {'gcode': self}
        self.types, self.used = ['PLA', 'ABS', 'PETG', 'NONE'], [True, False, False, False]
        self.objects['print_task_config'] = Obj(get_status=lambda eventtime=None: {
            'filament_type': self.types, 'extruders_used': self.used})
        self.heaters = [Obj(target_temp=0.) for _ in range(4)]
        self.objects['extruder_list'] = [Obj(get_heater=lambda h=h: h) for h in self.heaters]
        self.now, self.check = 1000., None
        self.reactor = Obj(NOW=0., NEVER=9e99, monotonic=lambda: self.now,
                           register_async_callback=lambda cb: cb(0.),
                           register_timer=self.set_timer, update_timer=self.update_timer)
    def set_timer(self, fn, when): self.check = fn; return fn
    def update_timer(self, timer, when): self.check = None
    def heat(self, tool, temp):
        """Set a nozzle's target and let the heater check run."""
        self.heaters[tool].target_temp = temp
        if self.check: self.check(self.now)
    def get_reactor(self): return self.reactor
    def lookup_object(self, name, default=None): return self.objects.get(name, default)
    def add_object(self, name, obj): self.objects[name] = obj
    def register_event_handler(self, event, fn): self.handlers.setdefault(event, []).append(fn)
    def register_command(self, name, fn, desc=None): self.commands[name] = fn
    def register_mux_command(self, cmd, key, value, fn, desc=None): self.mux[cmd, key, value] = fn
    def respond_info(self, text): self.said.append(text)
    def fire(self, event):
        for fn in self.handlers.get(event, []): fn()


class Config:
    error = ValueError
    def __init__(self, printer, **o): self.printer, self.o = printer, o
    def get_printer(self): return self.printer
    def get(self, name, default=None): return self.o.get(name, default)
    def getint(self, name, default=None, minval=None, maxval=None): return int(self.o.get(name, default))
    def getfloat(self, name, default=None, above=None): return float(self.o.get(name, default))


def wait(test, seconds=3.):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if test(): return True
        time.sleep(0.005)
    return False


class Module(unittest.TestCase):
    def setUp(self):
        self.bridge, self.printer = FakeBridge(), Printer()
        self.mod = self.make(self.bridge.port)

    def make(self, port, **options):
        mod = ap2.load_config(Config(self.printer, host='127.0.0.1', port=port, **options))
        self.printer.fire('klippy:ready')
        self.addCleanup(mod.bridge.stop)
        return mod

    def tearDown(self): self.bridge.close()
    def speed(self): return self.printer.objects['fan_generic AP2_Purifier'].get_status(0)['speed']
    def slider(self, speed): self.printer.mux['SET_FAN_SPEED', 'FAN', 'AP2_Purifier'](Gcmd(SPEED=speed))
    def expect(self, path, **q):
        self.assertTrue(wait(lambda: any(p == path and all(c.get(k) == v for k, v in q.items())
                                         for p, c in self.bridge.calls)), self.bridge.calls)

    def test_print_runs_fan_then_run_on(self):
        self.printer.fire('print_stats:new_task_start')
        self.expect('/fan', level='2', source='u1', ttl='600')
        self.assertEqual(self.speed(), 0.5)
        self.printer.fire('print_stats:stop')
        self.expect('/off', delay='600', source='u1')

    def test_abs_in_a_used_toolhead_only(self):
        self.assertEqual(self.mod._print_level()[0], 2)     # ABS is loaded but not used
        self.printer.used = [True, True, False, False]
        self.printer.fire('print_stats:new_task_start')
        self.expect('/fan', level='4')

    def test_material_names(self):
        for name, level in (('ASA', 4), ('ABS-GF', 4), ('asa-cf', 4), ('PC-ABS', 4),
                            ('PLA', 2), ('PETG', 2), ('NONE', 2), ('', 2), (None, 2)):
            self.printer.types = [name] * 4
            self.assertEqual(self.mod._print_level()[0], level, name)
        self.printer.types, self.printer.used = ['PLA', 'ABS', 'NONE', 'NONE'], [False] * 4
        self.assertEqual(self.mod._print_level()[0], 4)     # unknown which are used

    def test_switched_off_by_hand_stays_off(self):
        self.printer.fire('print_stats:new_task_start')
        self.expect('/fan', level='2')
        self.slider(0)
        self.expect('/off')
        self.printer.fire('print_stats:stop')
        time.sleep(0.15)
        self.assertFalse([q for p, q in self.bridge.calls if 'delay' in q])

    def test_stop_without_a_print_does_nothing(self):
        self.slider(0.5)
        self.expect('/fan', level='2')
        self.printer.fire('print_stats:stop')
        self.printer.fire('klippy:shutdown')
        time.sleep(0.15)
        self.assertEqual(len(self.bridge.calls), 1)

    def test_shutdown_during_a_print(self):
        self.printer.fire('print_stats:new_task_start')
        self.expect('/fan', level='2')
        self.printer.fire('klippy:shutdown')
        self.expect('/off', delay='600')

    def test_slider(self):
        self.assertEqual([ap2.level_from_speed(s) for s in (0, .01, .25, .26, .5, .75, .76, 1, 2)],
                         [0, 1, 1, 2, 2, 3, 4, 4, 4])
        self.slider(0.75)
        self.assertEqual(self.speed(), 0.75)                # at once, before the bridge answers
        self.expect('/fan', level='3')

    def test_shows_changes_made_elsewhere(self):
        self.bridge.level = 4
        self.assertTrue(wait(lambda: self.speed() == 1.))
        self.bridge.connected = False
        self.assertTrue(wait(lambda: self.speed() == 0.))

    def test_renews_its_request(self):
        self.addCleanup(setattr, ap2, 'RENEW_TIME', ap2.RENEW_TIME)
        ap2.RENEW_TIME = 0.05
        self.slider(1)
        self.expect('/fan', level='4', refresh='1', ttl='600')

    def test_fault_is_reported_once(self):
        self.assertTrue(wait(lambda: self.mod.bridge.state['online']))
        self.bridge.fault = 1
        self.assertTrue(wait(lambda: self.printer.said))
        time.sleep(0.15)
        self.assertEqual(self.printer.said, ['AP2 purifier: purifier fault 1: door.'])

    # ----- heating outside a print. Orders are checked at the bridge object, since
    # one replaced before it is sent never reaches the network.
    def order(self): return self.mod.bridge.hold

    def spy(self):
        orders, bridge = [], self.mod.bridge
        for name in ('want', 'let_go_later'):
            def call(*args, _fn=getattr(bridge, name), _name=name):
                orders.append((_name,) + args)
                _fn(*args)
            setattr(bridge, name, call)
        return orders

    def test_heating_runs_fan_then_short_run_on(self):
        self.printer.heat(0, 220)
        self.expect('/fan', level='2', ttl='600')
        self.printer.heat(0, 150)               # load drops to a standby temperature
        self.expect('/off', delay='120')

    def test_heating_level_follows_that_toolhead(self):
        orders = self.spy()
        self.printer.heat(1, 260)               # ABS, though the other one is PLA
        self.assertEqual(orders, [('want', 4, 0)])
        self.printer.heat(1, 0)
        self.printer.heat(0, 220)
        self.assertEqual(orders[1:], [('let_go_later', 120), ('want', 4, 0)])   # run-on not slowed

    def test_second_toolhead_only_raises(self):
        orders = self.spy()
        self.printer.heat(0, 220); self.printer.heat(2, 240)
        self.assertEqual(orders, [('want', 2, 0)])
        self.printer.heat(1, 260); self.printer.heat(1, 0); self.printer.heat(2, 0)
        self.assertEqual(orders, [('want', 2, 0), ('want', 4, 0)])
        self.printer.heat(0, 0)
        self.assertEqual(orders[2:], [('let_go_later', 120)])

    def test_low_temperatures_do_not_count(self):
        self.printer.heat(0, 159)
        self.assertIsNone(self.order())

    def test_heating_leaves_the_slider_alone(self):
        orders = self.spy()
        self.slider(0.75)
        self.printer.heat(1, 260); self.printer.heat(1, 0)
        self.assertEqual(orders, [('want', 3, 0)])
        self.slider(0)
        self.printer.heat(0, 220); self.slider(0)       # off by hand while heating
        self.printer.heat(2, 240); self.printer.heat(2, 0); self.printer.heat(0, 0)
        self.assertEqual(orders[1:], [('want', 0, 0), ('want', 2, 0), ('want', 0, 0)])
        self.printer.heat(0, 220)                       # the next time it runs again
        self.assertEqual(self.order(), 2)

    def test_print_takes_over_and_keeps_its_run_on(self):
        orders = self.spy()
        self.printer.heat(0, 220)
        self.printer.fire('print_stats:new_task_start')
        self.printer.heat(0, 0); self.printer.heat(0, 220)      # toolchanges, pauses
        self.printer.fire('print_stats:stop')
        self.printer.heat(0, 0)
        self.assertEqual(orders, [('want', 2, 0), ('want', 2, 0), ('let_go_later', 600)])
        self.printer.now += 60
        self.printer.heat(0, 220); self.printer.heat(0, 0)      # unload in the run-on
        self.assertEqual(orders[3:], [('want', 2, 0), ('let_go_later', 540)])
        self.printer.now += 1000
        self.printer.heat(0, 220); self.printer.heat(0, 0)
        self.assertEqual(orders[-1], ('let_go_later', 120))

    def test_shutdown_while_heating(self):
        orders = self.spy()
        self.printer.heat(0, 220)
        self.printer.fire('klippy:shutdown')
        self.assertEqual(orders[1:], [('let_go_later', 120)])
        self.assertIsNone(self.printer.check)

    def test_shutdown_before_ready(self):
        printer = Printer()
        ap2.load_config(Config(printer, host='127.0.0.1', port=self.bridge.port))
        printer.fire('klippy:shutdown')

    def test_heating_can_be_switched_off(self):
        self.mod.heat_level = 0
        self.printer.heat(0, 220)
        self.assertIsNone(self.order())

    def test_klipper_can_read_the_command_names(self):
        for name in list(self.printer.commands) + [key[0] for key in self.printer.mux]:
            parts = re.split('([A-Z_]+|[A-Z*/])', name + ' LEVEL=2')    # as gcode.py does
            self.assertEqual(parts[1] + parts[2].strip(), name)

    def test_command(self):
        cmd = self.printer.commands['XTOOL_FAN']
        cmd(Gcmd(LEVEL='auto'))
        self.expect('/fan', level='auto')
        cmd(Gcmd(LEVEL='3', OFF_DELAY='60'))
        self.expect('/fan', level='3', off_after='60')
        cmd(Gcmd(OFF_DELAY='90'))
        self.expect('/off', delay='90')
        self.assertRaises(ValueError, cmd, Gcmd(LEVEL='9'))
        report = Gcmd()
        cmd(report)
        self.assertIn('AP2 purifier: manual', report.said[0])


class NoBridge(unittest.TestCase):
    def test_print_is_not_held_up_and_order_arrives_later(self):
        bridge = FakeBridge()
        port = bridge.port
        bridge.close()
        printer = Printer()
        mod = ap2.load_config(Config(printer, host='127.0.0.1', port=port))
        self.addCleanup(mod.bridge.stop)
        printer.fire('klippy:ready')
        began = time.monotonic()
        printer.fire('print_stats:new_task_start')
        self.assertLess(time.monotonic() - began, 0.1)
        self.assertIn('does not answer', printer.said[0])
        self.assertTrue(wait(lambda: mod.shown_level == 0))
        mod.bridge.base = 'http://127.0.0.1:%d' % port
        back = FakeBridge()
        self.addCleanup(back.close)
        mod.bridge.base = 'http://127.0.0.1:%d' % back.port
        self.assertTrue(wait(lambda: any(q.get('level') == '2' for _, q in back.calls)))


class Files(unittest.TestCase):
    def test_config_only_has_known_settings(self):
        with open(os.path.join(SHARE, "tweaks", "klipper", "ap2_purifier.cfg")) as f:
            keys = re.findall(r'^(\w+):', f.read(), re.M)
        with open(SRC) as f:
            known = re.findall(r"config\.get\w*\('(\w+)'", f.read())
        self.assertEqual(set(keys) - set(known), set())


if __name__ == '__main__':
    unittest.main()
