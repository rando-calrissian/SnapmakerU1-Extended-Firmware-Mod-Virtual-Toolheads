# AP2 Purifier

Runs an xTool SafetyPro AP2 air purifier with your prints and shows it as a fan in
Fluidd. Needs the [ESP32 bridge](https://github.com/rando-calrissian/xtool-ap2-bridge),
which holds the Bluetooth connection to the AP2. Unofficial, not made or supported by
xTool.

Status: new. On a real printer it has followed a PLA print, with the run-on after it was
cancelled, and the Fluidd slider works. The ABS and ASA level and heating outside a print
have only been checked by the tests below.

**Firmware Config > Integrations > AP2 Purifier**, off by default. It asks for the
bridge's address and restarts Klipper. Give the bridge a fixed address on your router.

## What it does

- **Print start:** level 2, or level 4 if a toolhead the print uses holds ABS or ASA.
  Blends count too, such as ABS-GF and PC-ABS. If the printer does not know which
  toolheads are used, it goes by every loaded filament.
- **Print finished, cancelled or failed:** runs on for 10 minutes. The bridge does the
  timing, so you can switch the printer off.
- **Heating a nozzle outside a print** (loading, unloading, flow or PID calibration, or
  by hand): level 2, or level 4 if that toolhead holds ABS or ASA, until 2 minutes after
  the heater is switched off. Targets under 160 C don't count.
- **Switched off by hand:** stays off until the next print, or until the nozzles have
  been off and one is heated again. A level you set by hand outside a print is left alone.
- **Bridge or purifier missing:** says so in the console. Prints are never held up.
- **Printer lost during a print:** the bridge drops its request after 10 minutes.

Levels, materials and run-on times are in `extended/klipper/ap2_purifier.cfg`.
Restart Klipper after a change.

## Fluidd

The AP2 has a slider with the other fans: 1-25% is level 1, up to 76-100% for level 4.
It shows what the purifier is really doing, including its own buttons and other
machines.

The bridge gives the AP2 the highest level anyone asks for. If the slider goes back up
after you move it down, something else still wants the fan. `XTOOL_FAN` shows what.

## Commands

    XTOOL_FAN                         ; state, and who wants what
    XTOOL_FAN LEVEL=3                 ; 0-4, OFF or AUTO
    XTOOL_FAN LEVEL=3 OFF_DELAY=900   ; for 15 minutes
    XTOOL_FAN OFF_DELAY=300           ; let go in 5 minutes

## Tests

    python3 test/test_ap2_purifier.py
