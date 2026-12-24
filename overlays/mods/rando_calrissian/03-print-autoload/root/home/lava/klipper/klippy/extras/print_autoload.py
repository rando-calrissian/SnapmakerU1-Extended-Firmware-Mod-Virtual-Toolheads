# Print Autoload: at the start of a print, load the filament of every toolhead
# the print uses that is spooled into the feeder but not loaded into the
# toolhead. Without it the print starts and pauses with an error at the first
# use of that toolhead.
#
# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: Copyright (c) 2026 @rando-calrissian
#
# How it hooks in: virtual_sdcard calls print_task_config.set_new_print_info()
# on the print's own thread, right before it starts running the file and after
# the used toolheads are known. This module wraps that method, so the loads
# happen first and the print starts afterwards. Loading uses the stock
# `AUTO_FEEDING EXTRUDER=n LOAD=1` (what the touch screen's Load button runs).
import logging
import mmap
import re

FEED_LOADED = 'load_finish'
FEED_NOT_LOADED = ('unload_finish', 'preload_finish', 'wait_insert')
FEED_UNLOADING = ('unload_prepare', 'unload_homing', 'unload_picking',
                  'unload_heating', 'unload_heat_finish', 'unload_doing')
FEED_BUSY = ('preload_prepare', 'preload_feeding', 'load_prepare',
             'load_homing', 'load_picking', 'load_heating', 'load_feeding',
             'load_extruding', 'load_flushing', 'manual_sta_prepare',
             'manual_sta_homing', 'manual_sta_picking',
             'manual_sta_prepare_finish', 'manual_sta_heating',
             'manual_sta_extruding', 'manual_sta_extrude_finish',
             'manual_sta_flushing')
TOOL_LINE = re.compile(rb'^T(\d{1,2})(?![0-9])', re.M)


def classify(channel, sensor_detected=None):
    """Where a toolhead's filament is, from the feeder channel's status (the
    `extruderN` entry of `filament_feed`'s status) and, when the channel state
    is not conclusive, the toolhead's filament sensor:
      'loaded'  loaded in the toolhead
      'lane'    spooled into the feeder, not loaded
      'none'    no filament
      'unloading', 'busy'  the feeder is working on it
      'unknown' the printer does not say"""
    if not channel:
        return 'unknown'
    state = channel.get('channel_state')
    detected = channel.get('filament_detected')
    if state in FEED_UNLOADING:
        return 'unloading'
    if state in FEED_BUSY:
        return 'busy'
    if state == FEED_LOADED:
        return 'loaded'
    if state in FEED_NOT_LOADED:
        return 'lane' if detected else 'none'
    if sensor_detected is not None:
        if sensor_detected:
            return 'loaded'
        return 'lane' if detected else 'none'
    if detected is not None:
        return 'lane' if detected else 'none'
    return 'unknown'


def plan(used, channels, sensors=None):
    """Decide what to do for the toolheads in `used` (a list of toolhead
    numbers). `channels` maps a toolhead number to its feeder status or None,
    `sensors` to its filament sensor reading. Returns (to_load, notes): the
    toolheads to load, and (toolhead, text) for those that need attention."""
    sensors = sensors or {}
    to_load, notes = [], []
    for n in sorted(used):
        ch = channels.get(n)
        where = classify(ch, sensors.get(n))
        if where == 'loaded':
            continue
        if where == 'lane':
            if ch and ch.get('disable_auto'):
                notes.append((n, "T%d has filament in the feeder, but auto mode "
                                 "is off for it, so it is not loaded" % n))
            else:
                to_load.append(n)
        elif where == 'none':
            if ch is None or ch.get('module_exist', True):
                notes.append((n, "T%d has no filament" % n))
        elif where in ('busy', 'unloading'):
            notes.append((n, "T%d is busy (%s)" % (n, where)))
        else:
            notes.append((n, "T%d: the feeder does not say where its filament is" % n))
    return to_load, notes


def tools_in_file(path, limit=64):
    """Toolhead numbers a G-code file switches to (lines that start with Tn)."""
    try:
        with open(path, 'rb') as f:
            try:
                data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            except ValueError:          # empty file
                return []
            try:
                found = {int(m.group(1)) for m in TOOL_LINE.finditer(data)}
            finally:
                data.close()
    except (OSError, ValueError):
        return []
    return sorted(t for t in found if t < limit)


def parse_list(text):
    out = []
    for part in str(text or '').replace(' ', '').split(','):
        if part:
            out.append(int(part))
    return out


class PrintAutoload:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.enabled = config.getboolean('enabled', True)
        self._hooked = False
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.gcode.register_command(
            'PRINT_AUTOLOAD', self.cmd_PRINT_AUTOLOAD,
            desc="Load filament that is spooled in but not loaded. "
                 "EXTRUDERS=0,2 limits it (default: the toolheads the print "
                 "uses), DRYRUN=1 only reports.")

    # ----- printer state ----------------------------------------------------
    def _feed_status(self):
        out = {}
        for name, obj in self.printer.lookup_objects('filament_feed'):
            try:
                out.update(obj.get_status(0))
            except Exception:
                logging.exception("print_autoload: feeder status")
        return out

    def _states(self, used):
        feed = self._feed_status()
        channels = {n: feed.get('extruder%d' % n) for n in used}
        sensors = {}
        for n in used:
            sensor = self.printer.lookup_object(
                'filament_motion_sensor e%d_filament' % n, None)
            try:
                sensors[n] = bool(sensor.get_status(0)['filament_detected']) \
                    if sensor is not None else None
            except Exception:
                sensors[n] = None
        return channels, sensors

    def _used_toolheads(self):
        """Physical toolheads the print about to start uses."""
        ptc = self.printer.lookup_object('print_task_config', None)
        if ptc is None:
            return []
        status = ptc.get_status()
        used = [i for i, u in enumerate(status.get('extruders_used') or []) if u]
        if used:
            return used
        # Nothing was announced: look at the file's own tool changes.
        sd = self.printer.lookup_object('virtual_sdcard', None)
        path = getattr(getattr(sd, 'current_file', None), 'name', None)
        if not path:
            return []
        table = status.get('extruder_map_table') or []
        out = set()
        for t in tools_in_file(path):
            out.add(table[t] if t < len(table) else t)
        return sorted(out)

    def _printing(self):
        stats = self.printer.lookup_object('print_stats', None)
        return stats is not None and getattr(stats, 'state', None) in ('printing', 'paused')

    # ----- the work ---------------------------------------------------------
    def run(self, used, dryrun=False, say=None):
        say = say or self.gcode.respond_info
        if not used:
            say("Print Autoload: no toolhead to check.")
            return []
        channels, sensors = self._states(used)
        to_load, notes = plan(used, channels, sensors)
        for _, text in notes:
            say("Print Autoload: " + text + ".")
        if not to_load:
            if not notes:
                say("Print Autoload: all filament is loaded.")
            return []
        say("Print Autoload: %s spooled in but not loaded, %s."
            % (", ".join("T%d" % n for n in to_load),
               "would load" if dryrun else "loading before the print starts"))
        if dryrun:
            return to_load
        failed = []
        for n in to_load:
            try:
                self.gcode.run_script_from_command(
                    "AUTO_FEEDING EXTRUDER=%d LOAD=1" % n)
            except Exception as e:
                logging.exception("print_autoload: loading T%d", n)
                say("Print Autoload: loading T%d failed: %s" % (n, e))
                failed.append(n)
                continue
            channels, sensors = self._states([n])
            if classify(channels.get(n), sensors.get(n)) != 'loaded':
                say("Print Autoload: T%d did not finish loading." % n)
                failed.append(n)
            else:
                say("Print Autoload: T%d loaded." % n)
        return [n for n in to_load if n not in failed]

    def _on_print_start(self):
        if not self.enabled or self._printing():
            return          # off, or a resume rather than a new print
        self.run(self._used_toolheads())

    def _ready(self):
        if self._hooked:
            return
        ptc = self.printer.lookup_object('print_task_config', None)
        if ptc is None or not hasattr(ptc, 'set_new_print_info'):
            logging.warning("print_autoload: print_task_config not found, "
                            "nothing hooked")
            return
        original = ptc.set_new_print_info
        me = self

        def set_new_print_info(*args, **kwargs):
            result = original(*args, **kwargs)
            try:
                me._on_print_start()
            except Exception:
                logging.exception("print_autoload: print start check")
            return result
        ptc.set_new_print_info = set_new_print_info
        self._hooked = True
        logging.info("print_autoload: hooked print start (enabled=%s)", self.enabled)

    def cmd_PRINT_AUTOLOAD(self, gcmd):
        if self._printing():
            raise gcmd.error("PRINT_AUTOLOAD is not available while printing.")
        text = gcmd.get('EXTRUDERS', None)
        try:
            used = parse_list(text) if text is not None else self._used_toolheads()
        except ValueError:
            raise gcmd.error("EXTRUDERS must be a list of numbers, e.g. 0,2")
        self.run(used, dryrun=bool(gcmd.get_int('DRYRUN', 0)), say=gcmd.respond_info)


def load_config(config):
    return PrintAutoload(config)
