# Print Start

The U1 has three steps for the start of a print: pick up each toolhead once as a
check, load filament that is in the feeder but not in the toolhead, and purge a
toolhead the first time it is used. OrcaSlicer's U1 profiles call them, but in a
print started from OrcaSlicer, Fluidd or Mainsail they did nothing. This overlay
makes them work and adds a setting for each.

Replaces the earlier Print Autoload overlay. Its setting is gone.

## Settings

Firmware Config > Print Preferences. All are on by default. Changing one restarts
Klipper.

| Setting | Slicer command | When it is on |
|---|---|---|
| Toolhead Check at Print Start | `SM_PRINT_CHECK_SWITCH_EXTRUDER` | Picks up each used toolhead once, about 5 s each |
| Load Filament at Print Start | `SM_PRINT_AUTO_FEED` | Loads used toolheads whose filament is only in the feeder |
| Purge at First Use | `SM_PRINT_PREEXTRUDE_FILAMENT` | Purges 20 mm and wipes, about 15 s per toolhead |

They apply however the print was started, also from the touchscreen and
Snapmaker Orca.

The start G-code has to contain the commands. OrcaSlicer's profiles for the 0.2,
0.4, 0.6 and 0.8 mm nozzles do, the mixed `0.4+0.6 nozzle` profile does not: copy
the machine start G-code and the change filament G-code from the 0.4 mm profile.

## How it works

The three commands skip a toolhead that is not in `print_task_config`'s
`extruders_used`. The touchscreen and Snapmaker Orca fill that list, a plain
`/printer/print/start` leaves it empty. `patches/01-extruders-used-from-file.patch`
fills it at print start from the `; filament used [mm] =` line that the slicer
writes near the end of the file. A list that is already there is kept.

What else follows from the list being filled:

- Resuming after a runout loads the new spool from the feeder.
- Resuming pauses with "not edit filament" if the printer does not know the
  toolhead's filament type.
- If a load fails, the print pauses with the stock error.
- Dynamic flow calibration runs at print start if the print has it turned on.

A setting that is off replaces its command with one that does nothing, by a file
in `extended/klipper/`.

`patches/02-purge-at-first-use.patch` changes two things about the purge:

- A toolhead that this print has loaded is not purged again at its first use.
  Loading already purges 80 mm.
- The purge also works when the first use comes inside a part that you skipped. The
  stock firmware drops all moves there, and marked the toolhead as purged anyway.

With the purge off, the nozzle is also not heated for it. OrcaSlicer's start
G-code (2.5 and later) goes to print temperature for the purge and cools down again
before it homes Z, about a minute at 220 °C. `print_start_no_purge.py` lowers those
`M104` and `M109` lines to 140 °C. It only changes lines of the file before the
first `G28 Z`, never raises a temperature, and leaves a file alone that has its own
extrusion moves there.

To keep the purge and still start sooner, there is an
[accelerated start G-code](https://github.com/rando-calrissian/SnapmakerU1-OrcaSlicer-Accelerated-Start)
for OrcaSlicer. It works without this overlay.

## Tests

`python3 test/test_print_start_no_purge.py`
