#!/usr/bin/env python3
"""Tests for skipping the purge's heating. Run: python3 test/test_print_start_no_purge.py"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "root", "home", "lava", "klipper", "klippy", "extras"))
import print_start_no_purge as psnp  # noqa: E402

# The nozzle lines of OrcaSlicer's U1 start G-code (20260128), in order
STOCK = """; thumbnail begin 300x300 99
PRINT_START
M140 S60
M104 T0 S140
G28 X Y
T0
DEFECT_DETECTION_DETECT_BED
SM_PRINT_AUTO_FEED EXTRUDER=0
M104 S0 T0 A0
M104 S0 T1 A0
M104 T0 S{T}
T0
M109 T0 S{T}
SM_PRINT_PREEXTRUDE_FILAMENT INDEX=0
M104 T0 S{C}
M109 T0 S{C}
G28 Z I140 J140
M109 S{H}
M104 S{C}
M109 S{C}
M190 S60
G28 Z
M109 S{T}
G1 X185 E15 F360
"""


class Printer:
    def __init__(self):
        self.handlers, self.sdcard = {}, SdCard()

    def register_event_handler(self, event, cb):
        self.handlers[event] = cb

    def lookup_object(self, name):
        return self.sdcard

    def get_printer(self):
        return self


class SdCard:
    file_position = 0
    current_file = None

    def process_gcode_line(self, line):
        return line


def run(text, eol="\n", start=0):
    """Feed a file through like virtual_sdcard's work_handler does."""
    printer = Printer()
    psnp.load_config(printer)
    printer.handlers["klippy:connect"]()
    sd = printer.sdcard
    with tempfile.NamedTemporaryFile("wb", suffix=".gcode") as f:
        f.write(text.replace("\n", eol).encode())
        f.flush()
        sd.current_file, out = f, []
        printer.handlers["print_stats:start"]()
        sd.file_position = 0
        for line in text.replace("\n", eol).split("\n"):
            if sd.file_position >= start:
                out.append(sd.process_gcode_line(line).rstrip("\r"))
            sd.file_position += len(line.encode()) + 1
    return out


def gcode(temp, text=STOCK):
    return text.replace("{T}", str(temp)).replace("{C}", str(temp - 90)).replace("{H}", str(temp - 50))


def changed(text, **kw):
    return [(a, b) for a, b in zip(text.split("\n"), run(text, **kw)) if a != b]


class Test(unittest.TestCase):
    def test_only_the_purge_heating_changes(self):
        for temp in (190, 220, 260, 300):
            with self.subTest(temp):
                self.assertEqual(changed(gcode(temp)), [("M104 T0 S%d" % temp, "M104 T0 S140"),
                                                        ("M109 T0 S%d" % temp, "M109 T0 S140")])

    def test_windows_line_ends_and_comments(self):
        text = "; größe\n" + gcode(220).replace("M109 T0 S220", "M109 T0 S220 ; wait S220", 1)
        self.assertIn(("M109 T0 S220 ; wait S220", "M109 T0 S140 ; wait S220"), changed(text, eol="\r\n"))

    def test_reordered_start(self):
        text = gcode(220).replace("M104 T0 S140\n", "M104 T0 S220\n").replace(
            "INDEX=0\n", "INDEX=0\nM109 T0 S170\n")
        self.assertEqual([b for _, b in changed(text)],
                         ["M104 T0 S140", "M104 T0 S140", "M109 T0 S140", "M109 T0 S140"])

    def test_file_that_extrudes_itself_is_left_alone(self):
        for move in ("G1 E20 F360", "G1 E-2 F1200", "G1E5"):
            self.assertEqual(changed(gcode(220).replace("INDEX=0\n", "INDEX=0\n%s\n" % move)), [])

    def test_no_purge_command_or_no_homing(self):
        self.assertEqual(changed(gcode(220).replace("SM_PRINT_PREEXTRUDE_FILAMENT INDEX=0\n", "")), [])
        self.assertEqual(changed(gcode(220).replace("G28 Z", "; G28 Z").replace("G1 X185 E15", "; G1")), [])

    def test_home_all(self):
        for home in ("G28", "G28 ; all", "g28 z", "G28 X Y Z"):
            self.assertEqual(len(changed(gcode(220).replace("G28 Z I140 J140", home))), 2, home)

    def test_stops_at_homing_whatever_the_position_says(self):
        printer = Printer()
        psnp.load_config(printer)
        printer.handlers["klippy:connect"]()
        with tempfile.NamedTemporaryFile("wb") as f:
            f.write(gcode(220).encode())
            f.flush()
            printer.sdcard.current_file = f
            printer.handlers["print_stats:start"]()
        out = [printer.sdcard.process_gcode_line(x) for x in ("M109S220", "G28 Z", "M109 S220")]
        self.assertEqual(out, ["M109S140", "G28 Z", "M109 S220"])

    def test_unreadable_file(self):
        printer = Printer()
        psnp.load_config(printer)
        printer.handlers["klippy:connect"]()
        with self.assertLogs(level="ERROR"):
            printer.handlers["print_stats:start"]()
        self.assertEqual(printer.sdcard.process_gcode_line("M109 S220"), "M109 S220")


if __name__ == "__main__":
    unittest.main()
