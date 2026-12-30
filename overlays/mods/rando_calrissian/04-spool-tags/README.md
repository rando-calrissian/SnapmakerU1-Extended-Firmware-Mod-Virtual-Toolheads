# Spool Tags

Write NFC spool tags with the Snapmaker U1's own RFID reader, and tie them to
Spoolman spools from the Fluidd page. When a tag the printer cannot match to a
spool is on a head, a small prompt offers a Spoolman spool to write onto it.

Part of the `rando_calrissian` mod (`make build PROFILE=extended-rando_calrissian`).
Off until switched on in Firmware Config.

## What it adds

This overlay (`04-spool-tags`) holds everything:

- The reader side: Klipper extras `paxx_ntag_hooks.py` and `spool_tags_writer.py`
  (see Credits), a config file linked in by a switch in Firmware Config
  (**Snapmaker Components > Spool Tags**, off by default), and the console
  commands `RFID_DUMP`, `RFID_PEEK`, `RFID_WRITE_SPOOL`, `RFID_ARM_SPOOL`,
  `RFID_ARM_CLEAR`, `RFID_DISARM` and `RFID_WRITE_TEST`.
- The ACE 2 Pro side: `spool_tags_ace.py` (see below).
- The card: `/spool-tags-card.js`, loaded from Fluidd's `index.html` by
  `scripts/01-load-spool-tags-card.sh`. It opens its own Moonraker websocket and
  shows a prompt over the page. It shows nothing unless the writer is enabled and
  Spoolman is connected.

## Needs

- Filament Detection set to **Snapmaker** (Snapmaker Components). The switch
  refuses to enable otherwise. The External and OpenRFID modes do not use the
  printer's own reader, so there is nothing to write with.
- Spoolman set up in the firmware (it provides `SET_SPOOL_ID`, which links a tag
  to a spool, and the Spoolman proxy the card reads spools through).
- NTAG215 or NTAG216 tags (NTAG213 is too small). Locked tags cannot be written.

## Using it

1. Firmware Config > Snapmaker Components > Spool Tags > Enabled (Klipper restarts).
2. Put a spool with a blank or unknown tag on a head. After a few seconds a
   prompt appears: "The tag on head N is not linked to a Spoolman spool."
3. **Choose spool**, search, pick one, then **Write tag and link** (writes the
   spool's vendor, material, colour, temperatures and weight as an OpenSpool tag,
   reads it back, then links the tag to the spool in Spoolman) or **Link only**
   (keeps the tag as it is and just links it).
4. If the tag already holds data, the button asks once more before overwriting.
5. Spool not in Spoolman yet? **New spool...** searches your own filaments and
   SpoolmanDB (Spoolman's catalog, when your Spoolman has it) in one box. Pick a
   filament of yours to add a spool of it, or a SpoolmanDB entry to create the
   vendor and filament from it (as Spoolman's own import does) and then the
   spool. If it is in neither, enter it by hand. The new spool is selected for
   writing.

**After a spool swap.** The printer keeps the old spool on a head when it reads a tag
it does not know. The prompt appears then too and names the spool that is still on
the head: when a head has a spool, the card asks Spoolman after each read whether any
spool lists the tag.

**With multiACE.** In `spoollink` mode multiACE 2.00 puts the old spool back on a
feeder head right after an unload.

**Scan a tag again.** The firmware reads a tag once, when the filament is
inserted. `RFID_SCAN SLOT=1` (1 to 4; leave `SLOT` out for all four) reads it
again, at any time except during a print. It is a macro, so it also shows in
Fluidd's macro list. Use it after fixing or writing a tag, or when the first read
missed. `FILAMENT_DT_QUERY CHANNEL=0` (0 to 3) prints what was read; an unlinked
tag brings up the prompt above.

**Write a tag that already has data.** The prompt only appears for tags it does
not know. `RFID_REWRITE SLOT=2` (1 to 4, required, not during a print) reads the
tag on that feeder again and opens the spool picker for it as if it were unknown,
even if it was written before or is already linked. It asks before overwriting.
Official Snapmaker tags cannot be rewritten. It needs the Spool Tags card open in
Fluidd, since the picker is part of the card.

**Tags in an ACE 2 Pro (through multiACE).** With multiACE installed and enabled,
an ACE unit running ACE2-Open firmware, and multiACE's spool mode set to
`spoollink` (or `spoolman`), the card also offers a spool for an unlinked NTAG
tag it sees in an ACE slot ("MMU 1, slot 3"). Writing runs
`RFID_WRITE_ACE ACE= SLOT= MATERIAL= COLOR= BRAND= MINTEMP= MAXTEMP= SUBTYPE= BED=
WEIGHT=` (from `spool_tags_ace.py`), which records the extra fields and runs
multiACE's own `ACE_TAG_WRITE FORMAT=openspool`: multiACE turns the lane to find
the tag, writes it, reads it back and restores the lane. The tag is OpenSpool, like
the built-in reader's. multiACE only knows type, colour, brand and nozzle
temperatures; this add-on wraps two of its tag-reader methods in memory (no
multiACE file is edited) to add subtype, bed temperature, weight, alpha and cost.
On a small tag (NTAG213 holds 144 bytes) fields are left off until it fits, lowest
value first: cost, alpha, weight, bed temperature, subtype; the console says which.
Afterwards the card adds the tag's UID to the spool's `card_uids` in Spoolman (the
field SpoolLink uses) so multiACE and SpoolLink recognise it, waits up to 75
seconds for the slot to link, and if that has not happened asks multiACE to bind
the slot itself (`ACE_SPOOL_ASSIGN` or `ACE_SPOOL_ADD`). MIFARE tags (Bambu,
Snapmaker official) are skipped. `RFID_WRITE_ACE` also works by hand from the
console, and refuses while printing.

"Not now" hides the prompt for that tag until the page reloads in a new browser
session; "Stop asking" turns the prompts off in this browser. It never prompts
while printing, and the writer never writes while printing.

## How it works

`paxx_ntag_hooks.py` replaces the firmware reader's NTAG read, in memory at
Klipper start, with one that lets the writer take the card first and then hands
it back, so normal reading carries on. Nothing in the firmware is edited. The
writer checks the tag's UID, writes only user pages, and reads every page back.

The card sends `RFID_WRITE_SPOOL CHANNEL= BRAND= TYPE= SUBTYPE= COLOR= TEMP= BED=
WEIGHT= UID=` (and `OVERWRITE=1` when you confirmed), waits for the printer to
report the same tag again, then sends the firmware's own
`SET_SPOOL_ID CHANNEL= SPOOL_ID=`. SpoolLink does the Spoolman side (the
`card_uids` field or native tags, whichever the firmware is set to), so for the
built-in reader this mod never writes to Spoolman itself and needs no changes to
SpoolLink. (The ACE flow above is the exception: it adds the tag's UID to
`card_uids`.)

## Status

Writing from the pop-up works on the author's U1, both on the built-in readers and
in an ACE 2 Pro through multiACE 2.00. For your first write, use a spare tag, and
`RFID_DUMP CHANNEL=0` first to see what the reader sees. `RFID_WRITE_TEST` writes
one page and puts the original bytes back. The reader hook and writer come from
[paxx-spool-tags](https://github.com/bmelton/paxx-spool-tags).

A write on a head is immediate. In an ACE slot it takes a minute or so: multiACE
turns the spool 20 mm at a time until the tag is in front of the reader, for up to
600 mm, then writes it, reads it back and winds the spool back again.

The ACE writing assumes multiACE reports a
slot's tag UID and tag format in its status and binds by `card_uids`. If multiACE
changes the three methods it wraps, the hook turns itself off and
`RFID_WRITE_ACE` says why. Not done yet: an OrcaSlicer plugin.

## Tests

`python3 test/test_spool_tags_ace.py` covers the ACE hook
against a fake multiACE tag reader. `python3 test/test_spool_tags_card.py` (needs node) covers
the helpers that decide when to prompt and build the G-code, the loader script,
and the config files. The card's page was also run once against a fake Moonraker
in a browser; there is no browser test in the repo.

## Credits and license

GPL-3.0. `spool_tags_writer.py` is LayerLab's Spool Tags Writer
(https://layerlab.store/pages/spool-tags), and `paxx_ntag_hooks.py` adapts it to
the Extended Firmware's reader. Both files come unchanged from
[paxx-spool-tags](https://github.com/bmelton/paxx-spool-tags) by
[bmelton](https://github.com/bmelton), who brought LayerLab's work to the Extended
Firmware, with LayerLab's permission. Ask both before sending this
upstream. The reader and SpoolLink are @paxx12's. Unofficial:
not made by LayerLab, Paxx, Bespok3d or Snapmaker.
