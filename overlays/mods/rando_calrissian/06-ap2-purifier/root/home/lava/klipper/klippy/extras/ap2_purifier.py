# AP2 purifier: runs an xTool SafetyPro AP2 air purifier with the print, through
# the ESP32 bridge on the network, and shows it as a fan in Fluidd.
#
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: Copyright (c) 2026 @rando-calrissian
#
# Outside a print it follows the nozzle heaters. Loading, unloading, flow and PID
# calibration and heating by hand all set a nozzle temperature, so none of them needs
# a hook of its own.
#
# All network traffic is on a thread of its own. Klipper never waits for the
# bridge, and a missing bridge or purifier never stops or delays a print.
#
# The bridge keeps one request per machine. This one is renewed while it stands,
# so if the printer dies in the middle of a print the bridge drops it by itself.
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

LEVELS = 4
POLL_TIME = 5.          # seconds between status reads
RENEW_TIME = 60.        # seconds between renewals of our request
LEASE = 600             # the bridge drops our request after this long without one
TIMEOUT = 4.
HEAT_CHECK_TIME = 1.    # seconds between looks at the nozzle heaters


def level_from_speed(speed):
    """Fan slider position (0..1) to a level: anything above 0 is at least 1."""
    speed = max(0., min(1., speed))
    return min(LEVELS, int(speed * LEVELS + 0.999))


def words(text):
    return [w for w in re.split(r'[^A-Z0-9]+', str(text or '').upper()) if w]


def used_materials(status):
    """Filament types of the toolheads a print uses, from print_task_config. If it
    does not say which are used, those of every toolhead."""
    types = list(status.get('filament_type') or [])
    used = list(status.get('extruders_used') or [])
    picked = [t for i, t in enumerate(types) if i < len(used) and used[i]]
    return [t for t in (picked or types) if t and str(t).upper() != 'NONE']


class Bridge:
    """Talks to the bridge from its own thread. The newest order replaces one that
    has not been delivered yet, and is repeated until the bridge takes it."""

    def __init__(self, host, port, source, on_change):
        self.base = 'http://%s:%d' % (host, port)
        self.source = source
        self.on_change = on_change      # called on the thread: (old, new)
        # No proxy: the bridge is on the local network
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.wake = threading.Condition()
        self.order = None               # (path, parameters) not delivered yet
        self.hold = None                # the level we are asking for, None for nothing
        self.stopping = False
        self.state = {'online': False}
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._run, name='ap2_purifier', daemon=True)
        self.thread.start()

    def stop(self):
        with self.wake:
            self.stopping = True
            self.wake.notify()

    def want(self, level, seconds=0):
        """level: 'auto', 1-4, or 0 to let go now. seconds: let go after that long."""
        with self.wake:
            if level == 0:
                self.hold = None
                self.order = ('/off', {})
            elif seconds:
                self.hold = None        # the bridge ends it, nothing to renew
                self.order = ('/fan', {'level': level, 'off_after': seconds})
            else:
                self.hold = level
                self.order = ('/fan', {'level': level, 'ttl': LEASE})
            self.wake.notify()

    def let_go_later(self, seconds):
        with self.wake:
            self.hold = None
            self.order = ('/off', {'delay': seconds})
            self.wake.notify()

    def _get(self, path, params=None):
        url = self.base + path
        if params is not None:
            url += '?' + urllib.parse.urlencode(dict(params, source=self.source))
        with self.opener.open(url, timeout=TIMEOUT) as reply:
            return json.loads(reply.read(8192).decode('utf-8'))

    def _step(self, renew):
        """One exchange with the bridge."""
        with self.wake:
            order, hold = self.order, self.hold
        if order is not None:
            try:
                data = self._get(*order)
            except urllib.error.HTTPError as e:
                logging.warning("ap2_purifier: the bridge refused %s %s (%s)",
                                order[0], order[1], e)
                data = self._get('/status')
            with self.wake:
                if self.order is order:
                    self.order = None
        elif renew and hold is not None:
            data = self._get('/fan', {'level': hold, 'ttl': LEASE, 'refresh': 1})
        else:
            data = self._get('/status')
        if not isinstance(data, dict):
            raise ValueError("unexpected answer")
        return data

    def _run(self):
        renew_at = 0.
        while True:
            now = time.monotonic()
            renew = now >= renew_at
            try:
                new = self._step(renew)
                new['online'] = True
                if renew:
                    renew_at = now + RENEW_TIME
            except Exception as e:
                # Whatever goes wrong here must not end the thread
                new = {'online': False, 'why': str(e)}
            old, self.state = self.state, new
            try:
                self.on_change(old, new)
            except Exception:
                logging.exception("ap2_purifier: status")
            with self.wake:
                if self.stopping:
                    return
                if self.order is None or not new['online']:
                    self.wake.wait(POLL_TIME)
                if self.stopping:
                    return


class FanView:
    """What Fluidd and Mainsail see: a [fan_generic] by name and status."""

    def __init__(self, owner):
        self.owner = owner

    def get_status(self, eventtime=None):
        return {'speed': self.owner.shown_level / float(LEVELS), 'rpm': None}


class AP2Purifier:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.level = config.getint('level', 2, minval=0, maxval=LEVELS)
        self.high_level = config.getint('high_level', 4, minval=0, maxval=LEVELS)
        self.high_materials = set(words(config.get('high_level_materials', 'ABS, ASA')))
        self.run_on = config.getint('run_on', 600, minval=0, maxval=86400)
        self.heat_level = config.getint('heat_level', self.level, minval=0, maxval=LEVELS)
        self.heat_run_on = config.getint('heat_run_on', 120, minval=0, maxval=86400)
        self.heat_min_temp = config.getfloat('heat_min_temp', 160., above=0.)
        source = config.get('source', 'u1')
        if not re.match(r'^[A-Za-z0-9_-]{1,20}$', source):
            raise config.error("ap2_purifier: source must be 1-20 letters, digits, - or _")
        self.shown_level = 0
        self.printing = False
        self.hot = set()                # toolheads whose nozzle is being heated
        self.heat_timer = None
        self.for_heat = False           # our request is for the heaters
        self.tail = (0., 0)             # when a run-on ends, and its level
        self.bridge = Bridge(config.get('host'), config.getint('port', 80, minval=1, maxval=65535),
                             source, self._bridge_changed)

        # Fluidd shows any object with this kind of name as a fan with a slider,
        # and moves it with SET_FAN_SPEED.
        name = config.get('fan_name', 'AP2_Purifier')
        self.printer.add_object('fan_generic ' + name, FanView(self))
        self.gcode.register_mux_command('SET_FAN_SPEED', 'FAN', name, self.cmd_SET_FAN_SPEED,
                                        desc="Sets the speed of a fan")
        # No digits in the name: Klipper would read AP2_... as the command "AP2"
        self.gcode.register_command('XTOOL_FAN', self.cmd_XTOOL_FAN, desc=self.cmd_XTOOL_FAN_help)

        for event, handler in (('klippy:ready', self._ready),
                               ('klippy:disconnect', self.bridge.stop),
                               ('klippy:shutdown', self._shutdown),
                               ('print_stats:new_task_start', self._print_started),
                               ('print_stats:stop', self._print_ended)):
            self.printer.register_event_handler(event, handler)

    def _ready(self):
        self.bridge.start()
        self.heat_timer = self.reactor.register_timer(self._check_heat, self.reactor.NOW)

    def _shutdown(self):
        if self.heat_timer is not None:
            self.reactor.update_timer(self.heat_timer, self.reactor.NEVER)
        self._print_ended()
        if self.for_heat:
            self._heat_ended()

    def _level_for(self, materials, level):
        if any(self.high_materials.intersection(words(m)) for m in materials):
            return max(level, self.high_level)
        return level

    # ----- the print --------------------------------------------------------
    def _print_level(self):
        ptc = self.printer.lookup_object('print_task_config', None)
        materials = used_materials(ptc.get_status()) if ptc is not None else []
        return self._level_for(materials, self.level), materials

    def _print_started(self):
        # Also reached from the print's own thread of work, so never raise
        try:
            level, materials = self._print_level()
            self.printing = True
            if level == 0:
                if self.for_heat:
                    self._want(0)
                return
            logging.info("ap2_purifier: print started with %s, level %d",
                         ', '.join(map(str, materials)) or 'unknown filament', level)
            self._want(level)
            if not self.bridge.state['online']:
                self._say("the bridge does not answer, so the fan may not be running.")
        except Exception:
            logging.exception("ap2_purifier: print start")

    def _print_ended(self):
        if not self.printing:
            return
        self.printing = False
        if self.bridge.hold is None:
            return          # switched off by hand during the print
        logging.info("ap2_purifier: print ended, off in %d s", self.run_on)
        self._let_go_later(self.run_on)

    # ----- heating outside a print ------------------------------------------
    def _hot_toolheads(self):
        hot = set()
        for i, extruder in enumerate(self.printer.lookup_object('extruder_list', None) or []):
            if extruder.get_heater().target_temp >= self.heat_min_temp:
                hot.add(i)
        return hot

    def _heat_level(self, hot):
        ptc = self.printer.lookup_object('print_task_config', None)
        types = (ptc.get_status().get('filament_type') or []) if ptc is not None else []
        return self._level_for([types[i] for i in hot if i < len(types)], self.heat_level)

    def _check_heat(self, eventtime):
        try:
            hot, before = self._hot_toolheads(), self.hot
            self.hot = hot
            if self.printing:
                pass                    # the print has its own request
            elif hot - before:
                self._heat_started(hot, not before)
            elif before and not hot and self.for_heat:
                self._heat_ended()
        except Exception:
            logging.exception("ap2_purifier: heaters")
        return eventtime + HEAT_CHECK_TIME

    def _heat_started(self, hot, first):
        level, held = self._heat_level(hot), self.bridge.hold
        if self.for_heat:
            if level <= held:
                return
        elif held is not None or not first or level == 0:
            return      # set by hand, or switched off by hand since heating began
        elif self.reactor.monotonic() < self.tail[0]:
            level = max(level, self.tail[1])    # don't slow down a run-on
        logging.info("ap2_purifier: heating %s, level %d",
                     ', '.join('T%d' % i for i in sorted(hot)), level)
        self._want(level, for_heat=True)

    def _heat_ended(self):
        # A print's run-on that was still going is not cut short
        left = int(self.tail[0] - self.reactor.monotonic() + 0.999)
        self._let_go_later(max(self.heat_run_on, left))

    # ----- the bridge -------------------------------------------------------
    def _let_go_later(self, seconds):
        level = self.bridge.hold
        if not seconds:
            self._want(0)
            return
        self.for_heat = False
        self.tail = (self.reactor.monotonic() + seconds,
                     level if isinstance(level, int) else self.shown_level)
        self.bridge.let_go_later(seconds)

    def _want(self, level, seconds=0, for_heat=False):
        self.for_heat = for_heat
        if seconds and level != 'auto':
            self.tail = (self.reactor.monotonic() + seconds, level)
        elif not for_heat:
            self.tail = (0., 0)
        self.bridge.want(level, seconds)
        if level != 'auto':
            self.shown_level = level        # until the bridge reports back

    def _bridge_changed(self, old, new):        # on the bridge's thread
        if not new['online']:
            self.shown_level = 0
            if old['online']:
                logging.warning("ap2_purifier: lost the bridge (%s)", new.get('why'))
            return
        if not old['online']:
            logging.info("ap2_purifier: connected to %s", self.bridge.base)
        if not new.get('connected'):
            self.shown_level = 0
        elif not new.get('pending') and self.bridge.order is None:
            self.shown_level = max(0, min(LEVELS, int(new.get('level') or 0)))
        fault = new.get('fault') or 0
        if fault and fault != old.get('fault'):
            text = "purifier fault %s: %s." % (fault, new.get('fault_text') or 'unknown')
            self.reactor.register_async_callback(lambda e: self._say(text))

    def _say(self, text):
        self.gcode.respond_info("AP2 purifier: " + text)

    def get_status(self, eventtime=None):
        s = self.bridge.state
        return {'online': bool(s['online']), 'connected': bool(s.get('connected')),
                'mode': s.get('mode'), 'level': self.shown_level,
                'fault': s.get('fault') or 0, 'fault_text': s.get('fault_text') or '',
                'requested': self.bridge.hold}

    # ----- commands ---------------------------------------------------------
    def cmd_SET_FAN_SPEED(self, gcmd):
        self._want(level_from_speed(gcmd.get_float('SPEED', 0.)))

    cmd_XTOOL_FAN_help = ("AP2 purifier: LEVEL=0-4 or AUTO, OFF_DELAY=<seconds> to switch "
                        "off later, neither to report its state")

    def cmd_XTOOL_FAN(self, gcmd):
        level = gcmd.get('LEVEL', None)
        delay = gcmd.get_int('OFF_DELAY', 0, minval=0, maxval=86400)
        if level is not None:
            text = level.strip().lower()
            if text == 'auto':
                self._want('auto', delay)
            elif text in ('off', '0', '1', '2', '3', '4'):
                self._want(0 if text == 'off' else int(text), delay)
            else:
                raise gcmd.error("LEVEL must be 0-4, OFF or AUTO")
        elif delay:
            self._let_go_later(delay)
        else:
            gcmd.respond_info("AP2 purifier: " + self._describe())

    def _describe(self):
        s = self.bridge.state
        if not s['online']:
            return "no answer from %s (%s)" % (self.bridge.base, s.get('why', 'not tried yet'))
        if not s.get('connected'):
            return "the bridge answers, but it is not connected to the purifier"
        level = s.get('level') or 0
        text = "%s, %s" % (s.get('mode'), "level %d" % level if level else "off")
        wants = ["%s wants %s" % (r.get('source'), r.get('level')) for r in s.get('requests') or []]
        if wants:
            text += " (" + ", ".join(wants) + ")"
        if s.get('fault'):
            text += ", fault %s: %s" % (s['fault'], s.get('fault_text'))
        return text


def load_config(config):
    return AP2Purifier(config)
