# Print Autoload

When a print starts, loads the filament of every toolhead the print uses that is
**spooled into the feeder but not loaded**. Without it the print starts and
pauses with an error at the first use of that toolhead, often unnoticed for a
while.

Status: used several times on the author's U1 without problems. The logic is
also covered by unit tests with a fake Klipper.

## Use

1. Firmware Config > Snapmaker Components > Print Autoload > Enabled
   (Klipper restarts). It is off by default.
2. Start prints as usual. If a toolhead the print uses has filament in the
   feeder (preloaded) but not in the toolhead, the print waits at the start while
   it loads (the nozzle heats up for it), then goes on. The messages show in the
   console, prefixed `Print Autoload:`.

Only filament that is spooled in is loaded. A used toolhead with no filament at
all, with auto mode switched off for its channel, or whose feeder is busy is
reported in the console and left alone; the print then behaves as it did before.

Check without printing (the nozzle only heats if something is loaded):

    PRINT_AUTOLOAD EXTRUDERS=0,2 DRYRUN=1    ; what would be loaded
    PRINT_AUTOLOAD EXTRUDERS=0,2             ; load now

`EXTRUDERS` defaults to the toolheads the print task uses. The command is
refused while printing.

## How it works

`virtual_sdcard` calls `print_task_config.set_new_print_info()` on the print's
own thread right before the file starts running, after the used toolheads are
known. The module wraps that method: the original runs, then the loads, then the
print starts. A resume after a pause is not treated as a new print.

* Used toolheads come from the print task (`extruders_used`). If none were
  announced, the module reads the G-code file for `Tn` lines and maps them
  through the print's extruder map.
* "Spooled in, not loaded" is decided from the feeder channel's state, as the
  Virtual Toolheads mod does: loaded is `load_finish`; `preload_finish`,
  `unload_finish` or `wait_insert` with filament at the port is spooled in. When
  the state is not conclusive the toolhead's filament sensor decides.
* Loading is the stock `AUTO_FEEDING EXTRUDER=n LOAD=1`, the touch screen's Load
  button.
* An error while loading is logged and reported, never raised, so it cannot
  stop a print from starting.

## If it does not load anything

* Look for `print_autoload: hooked print start` in `klippy.log` after enabling.
* If the firmware refuses a load, the console says so.
* The hook wraps a firmware method that is not public API. If a firmware update
  renames it, Klipper logs "nothing hooked" and the printer behaves as stock.
