# Camera columns (Fluidd)

Fluidd's dashboard camera card lays its cameras out 2 across for two cameras
and 3 across for three or more, so every view gets small. This adds a button
to the card heading to choose the **maximum number of columns** (1 to 4,
default 2). Extra cameras wrap onto the next row at the same size; with fewer
cameras than the limit they simply share the row. The choice is kept in the
browser (localStorage), so it is set per browser, not per printer. On phone
widths (under 600 px) Fluidd's single column is left alone. A card with one
camera gets no button.

Part of the `rando_calrissian` mod (`make build PROFILE=extended-rando_calrissian`),
and independent of its other overlays: it needs nothing from them.

What it adds:

- `/camera-columns.js`, loaded from Fluidd's `index.html` by
  `scripts/01-load-camera-columns.sh` (a `sed`, so it does not depend on what
  other overlays have changed in that file).

How it works: it finds the camera card's grid (a `.row` whose columns hold a
`.camera-container`), and sets each column's width to 1/N of the row, where N is
the smaller of the chosen maximum and the number of cameras. A `MutationObserver`
reapplies it when Fluidd re-renders the card. It relies on Fluidd's markup
(Vuetify `row`/`col-*` and `.camera-container`), so a Fluidd update that changes
those would need the selectors adjusted.

Tests: `python3 test/test_camera_columns.py` (needs Playwright + Chromium). They
run against a mock of the card's Vuetify markup, not the real Fluidd.
