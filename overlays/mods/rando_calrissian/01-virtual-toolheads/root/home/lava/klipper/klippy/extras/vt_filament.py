# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-PackageHomePage: https://github.com/paxx12-snapmaker-u1/SnapmakerU1-Extended-Firmware
# SPDX-FileCopyrightText: Copyright (c) 2026 @YOUR-GITHUB-USERNAME
#
# What the virtual toolheads mod reads from and writes to a filament in
# Spoolman: its "orca_settings" extra field, a JSON object of OrcaSlicer
# filament settings in the format of the Spooler plugin for OrcaSlicer
# (https://github.com/bloodf/spooler). It is flat (every printer) or has
# sections, "*" for every printer plus one per printer, named by a part of the
# printer preset's name:
#
#   {"*": {"filament_flow_ratio": "0.98"},
#    "Snapmaker U1 (0.4 nozzle)": {"nozzle_temperature": ["235", "245"]}}
#
# A value is one number for every nozzle, or a list with one number per nozzle
# flow type, in the order of OrcaSlicer's U1 profiles: standard, high flow.
#
# No Klipper imports: used by virtual_toolheads.py, testable on its own.

import json
import math
import re

SETTINGS_FIELD = "orca_settings"
SETTINGS_FIELD_DEF = {"name": "Orca settings", "field_type": "text"}
VARIANTS = ("standard", "high_flow")
FILAMENT_AREA = 2.4053           # mm^2 of 1.75 mm filament, as stock has it
# Spooler's own number fields in Spoolman's filament form; orca_settings wins.
NUMBER_FIELDS = {"pressure_advance": "orca_pressure_advance",
                 "filament_max_volumetric_speed": "orca_max_volumetric_speed"}
# From this version a filament PATCH merges the extra fields; before, it
# replaces all of them.
MERGES_EXTRA = (0, 26)


class SettingsError(Exception):
    pass


def printer_name(diameter):
    """The OrcaSlicer printer preset of a U1 with this nozzle."""
    return "Snapmaker U1 (%g nozzle)" % float(diameter)


def variant_index(volume_type):
    return VARIANTS.index(volume_type) if volume_type in VARIANTS else 0


def _number(value):
    """A positive finite number from a number or its text, else None."""
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) and out > 0. else None


def _truth(value):
    return str(value).strip().lower() in ("1", "true")


def parse_settings(extra):
    """orca_settings of a filament's "extra" map as {section: settings}; {}
    when it is empty. Raises SettingsError when it cannot be read, so it is
    never overwritten."""
    raw = (extra or {}).get(SETTINGS_FIELD)
    try:
        # Spoolman stores a text field as JSON, so this is JSON in JSON
        for _ in range(2):
            if isinstance(raw, str) and raw.strip():
                raw = json.loads(raw)
    except ValueError:
        raise SettingsError("its orca_settings field is not valid JSON")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if not isinstance(raw, dict):
        raise SettingsError("its orca_settings field is not a JSON object")
    if raw and not any(isinstance(v, dict) for v in raw.values()):
        return {"*": raw}
    return raw


def _sections(data, printer):
    """The sections that apply to a printer, the strongest last."""
    low = printer.lower()
    names = ["*"] + [n for n in data
                     if n != "*" and n.strip() and n.lower() in low]
    return [data[n] for n in names if isinstance(data.get(n), dict)]


def setting(data, key, printer, variant):
    """The raw value of a setting for a printer and nozzle flow type."""
    out = None
    for section in _sections(data, printer):
        value = section.get(key)
        if isinstance(value, list):
            if not value:
                continue
            value = value[variant] if variant < len(value) else value[0]
        if value is not None:
            out = value
    return out


def _field(extra, key):
    raw = (extra or {}).get(NUMBER_FIELDS.get(key))
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None


def number_setting(extra, data, key, printer, variant):
    value = _number(setting(data, key, printer, variant))
    return value if value is not None else _number(_field(extra, key))


def pa_enabled(extra, data, printer, variant):
    """Whether Spoolman turns pressure advance on for this nozzle, so that
    OrcaSlicer sends its own value and the printer's K is not used."""
    value = setting(data, "enable_pressure_advance", printer, variant)
    if value is not None:
        return _truth(value)
    return _number(_field(extra, "pressure_advance")) is not None


def filament_profile(filament, diameter, volume_type):
    """What a calibration needs from a Spoolman filament:
    {"temp": nozzle temperature or None, "max_flow": mm^3/s or None}."""
    extra = filament.get("extra") or {}
    try:
        data = parse_settings(extra)
    except SettingsError:
        data = {}
    printer, variant = printer_name(diameter), variant_index(volume_type)
    temp = _number(setting(data, "nozzle_temperature", printer, variant))
    if temp is None:
        temp = _number(filament.get("settings_extruder_temp"))
    return {"temp": int(round(temp)) if temp else None,
            "max_flow": number_setting(extra, data,
                                       "filament_max_volumetric_speed",
                                       printer, variant)}


def fast_speed(max_flow, diameter, limit=None):
    """Filament speed (mm/s) of the fast phase of FLOW_CALIBRATE for a max
    volumetric speed, or None to leave it to stock. It has to stay clear of
    the slow phase (stock: 20 mm/s on a line half a nozzle high)."""
    if not max_flow:
        return None
    height, width = diameter / 2., diameter + 0.02
    line = height * (width - height * (1. - math.pi / 4.))
    fast = max_flow / FILAMENT_AREA
    if limit:
        fast = min(fast, limit)
    return fast if fast > 1.5 * 20. * line / FILAMENT_AREA else None


def _k_text(k):
    return ("%.5f" % k).rstrip("0").rstrip(".")


def with_k(extra, diameter, volume_type, k, other_k):
    """orca_settings with this K as the pressure advance of a nozzle size and
    flow type. The other flow type keeps the value it has (other_k when it
    has none). Pressure advance is not switched on: the printer applies the
    K of each toolhead, OrcaSlicer only has one per filament.
    Returns the new object, or None when nothing has to change."""
    data = parse_settings(extra)
    printer, variant = printer_name(diameter), variant_index(volume_type)
    values = []
    for i in range(len(VARIANTS)):
        if i == variant:
            values.append(_k_text(k))
        else:
            old = number_setting(extra, data, "pressure_advance", printer, i)
            values.append(_k_text(old if old is not None else other_k))
    now = [_number(setting(data, "pressure_advance", printer, i))
           for i in range(len(VARIANTS))]
    if now == [float(v) for v in values]:
        return None
    out = {n: v for n, v in data.items() if n != printer}
    section = dict(data.get(printer) or {})
    section["pressure_advance"] = values
    out[printer] = section       # last, so it wins over any other section
    return out


def _version(text):
    m = re.match(r"v?(\d+)\.(\d+)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def save_k(call, filament_id, diameter, volume_type, k, other_k):
    """Write a K into a filament's orca_settings. call(method, path, body)
    does one Spoolman request. Returns {"changed": bool, "enabled": bool};
    raises on any failure."""
    fields = call("GET", "/v1/field/filament", None) or []
    if SETTINGS_FIELD not in [f.get("key") for f in fields]:
        call("POST", "/v1/field/filament/" + SETTINGS_FIELD,
             dict(SETTINGS_FIELD_DEF))
    version = _version((call("GET", "/v1/info", None) or {}).get("version"))
    path = "/v1/filament/%d" % filament_id
    # read as late as possible: Spoolman cannot refuse a write that is based
    # on something older
    old = (call("GET", path, None) or {}).get("extra") or {}
    enabled = pa_enabled(old, parse_settings(old), printer_name(diameter),
                         variant_index(volume_type))
    data = with_k(old, diameter, volume_type, k, other_k)
    if data is None:
        return {"changed": False, "enabled": enabled}
    text = json.dumps(json.dumps(data))
    extra = {} if version is not None and version >= MERGES_EXTRA \
        else dict(old)
    extra[SETTINGS_FIELD] = text
    new = (call("PATCH", path, {"extra": extra}) or {}).get("extra") or {}
    if parse_settings(new) != data:
        raise SettingsError("Spoolman did not keep the new value")
    if set(old) - set(new):
        raise SettingsError("Spoolman dropped other extra fields: %s"
                            % ", ".join(sorted(set(old) - set(new))))
    return {"changed": True, "enabled": enabled}
