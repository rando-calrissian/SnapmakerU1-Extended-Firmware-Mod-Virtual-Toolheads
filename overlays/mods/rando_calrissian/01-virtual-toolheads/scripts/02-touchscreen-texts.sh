#!/bin/bash
# Texts of the calibration popups on the stock touchscreen (SCREEN_ASK and
# SCREEN_INFO in virtual_toolheads.py), and neutral wording for the fixed parts
# of its "nozzle clumping" popup, which the calibration uses too: the buttons,
# the question after Stop, no error code on our popups, and no support address.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)/root"
export ROOT PYTHONDONTWRITEBYTECODE=1

python3 - "$1/home/lava/resource" "$1/usr/bin/gui" <<'PY'
import glob
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.environ["ROOT"],
                                "home/lava/klipper/klippy/extras"))
import virtual_toolheads

# language: (button, question after tapping it); the stock texts without "print"
STOP = {
    "de-DE": ("Stoppen", "Möchten Sie wirklich stoppen?"),
    "en-GB": ("Stop", "Are you sure you want to stop?"),
    "es-ES": ("Detener", "¿Seguro que quieres detener?"),
    "fr-FR": ("Arrêter", "Voulez-vous vraiment arrêter ?"),
    "he-IL": ("עצור", "האם אתה בטוח שברצונך לעצור?"),
    "ja-JP": ("停止", "停止しますか？"),
    "ko-KR": ("중지", "중지하시겠습니까?"),
    "pt-BR": ("Parar", "Deseja realmente parar?"),
    "ru-RU": ("Остановить", "Вы уверены, что хотите остановить?"),
    "tr-TR": ("Durdur", "Durdurmak istediğinizden emin misiniz?"),
    "zh-CN": ("停止", "确定要停止吗?"),
    "zh-TW": ("停止", "確定要停止嗎?"),
}


def files(pattern):
    found = sorted(glob.glob(os.path.join(sys.argv[1], pattern)))
    if not found:
        sys.exit("!! No %s in %s" % (pattern, sys.argv[1]))
    for path in found:
        with open(path, encoding="utf-8") as f:
            yield path, f.read()


def save(path, text, expected):
    data = json.loads(text)
    if any(data.get(k) != v for k, v in expected.items()):
        sys.exit("!! Could not change %s" % path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def add(pattern, entries):
    for path, text in files(pattern):
        have = json.loads(text)
        new = {k: v for k, v in entries.items() if have.get(k) != v}
        if any(k in have for k in new):
            sys.exit("!! %s already uses one of our popup codes" % path)
        lines = "".join(",\n%s: %s" % (json.dumps(k), json.dumps(v))
                        for k, v in new.items())
        save(path, re.sub(r"\s*\}\s*$", lambda m: lines + "\n}\n", text),
             entries)


# Popup texts: English in every language
texts = virtual_toolheads.screen_texts()
add("text/exception_*.json", texts)

# Five things in the screen program that are wrong for our popups.  Code goes
# into unused padding between functions, and existing branches lead there.
# Only for the exact program this was written for; any other is left alone.
GUI_SHA256 = "219d268074105446f62aa57b52ecff5de31b784ac1f92514c002838ca921eff8"
GUI_PATCHES = (         # address, old and new instruction
    # "Error Code: 0001-0530-0090-0091" on every popup: lv_obj_add_flag(label,
    # CLICKABLE) also adds HIDDEN if the index in that text has an 8 or 9 as
    # its tens digit, which no real error has.  (In Hebrew the code is printed
    # in reverse, so there it stays.)
    (0xfcf84, 0xd503201f, 0x39403322),  # ldrb w2, [x25, #0xc]
    (0xfcf88, 0xd503201f, 0x33030c41),  # bfxil w1, w2, #3, #1
    (0xfcf8c, 0xd503201f, 0x17fd9425),  # b #0x62020
    (0xfd3ac, 0x97fd931d, 0x97fffef6),  # bl #0xfcf84
    (0xfcb94, 0xd503201f, 0x39403382),  # ldrb w2, [x28, #0xc]
    (0xfcb98, 0xd503201f, 0x33030c41),  # bfxil w1, w2, #3, #1
    (0xfcb9c, 0xd503201f, 0x17fd9521),  # b #0x62020
    (0xfc1c8, 0x97fd9796, 0x94000273),  # bl #0xfcb94
    (0xfc998, 0x97fd95a2, 0x9400007f),  # bl #0xfcb94
    # The clipboard icon next to that line, on popups with OK: hidden instead
    # of sized to its content if the index of the popup is 80 to 99.
    (0xfbc04, 0xd503201f, 0xd0012cc3),  # adrp x3, #0x2695000
    (0xfbc08, 0xd503201f, 0xb94e5863),  # ldr w3, [x3, #0xe58]
    (0xfbc0c, 0xd503201f, 0x17fffe3a),  # b #0xfb4f4
    (0xfb4f4, 0xd503201f, 0x51014063),  # sub w3, w3, #0x50
    (0xfb4f8, 0xd503201f, 0x7100507f),  # cmp w3, #0x14
    (0xfb4fc, 0xd503201f, 0x140009b6),  # b #0xfdbd4
    (0xfdbd4, 0xd503201f, 0x54008802),  # b.hs #0xfecd4
    (0xfdbd8, 0xd503201f, 0x52800021),  # mov w1, #1
    (0xfdbdc, 0xd503201f, 0x17fd9111),  # b #0x62020
    (0xfecd4, 0xd503201f, 0x17fd74bf),  # b #0x5bfd0
    (0xfd3e8, 0x97fd7afa, 0x97fffa07),  # bl #0xfbc04
    # The square on the popup with two buttons is a QR code with a link from
    # text/qr_url_*.json, captioned "Fix Guide".  If that text starts with "A"
    # (a file, "A:/home/...", not "https://..."), show it as a picture with
    # lv_image_set_src() instead of lv_qrcode_update(), which works because a
    # QR code is an image widget, and hide the caption.
    (0xfada4, 0xd503201f, 0x39400023),  # ldrb w3, [x1]
    (0xfada8, 0xd503201f, 0x3629f983),  # tbz w3, #5, #0xfecd8
    (0xfadac, 0xd503201f, 0x17fd0bbd),  # b #0x3dca0
    (0xfecd8, 0xd503201f, 0x17fe97de),  # b #0xa4c50
    (0xfc7f0, 0x97fd052c, 0x97fff96d),  # bl #0xfada4
    (0xfa8b4, 0xd503201f, 0xb402215a),  # cbz x26, #0xfecdc
    (0xfa8b8, 0xd503201f, 0x39400342),  # ldrb w2, [x26]
    (0xfa8bc, 0xd503201f, 0x17fffd5e),  # b #0xf9e34
    (0xf9e34, 0xd503201f, 0x372a7542),  # tbnz w2, #5, #0xfecdc
    (0xf9e38, 0xd503201f, 0x52800021),  # mov w1, #1
    (0xf9e3c, 0xd503201f, 0x17fda079),  # b #0x62020
    (0xfecdc, 0xd503201f, 0x17fee82d),  # b #0xb8d90
    (0xfc484, 0x97fef243, 0x97fff90c),  # bl #0xfa8b4
    # The left button of the popup with two buttons opens the print page after
    # it has sent "resume": not if the index of the popup is 64 or more (stock
    # ones have 0 to 3).
    (0x14c834, 0xd503201f, 0xb0012a41),  # adrp x1, #0x2695000
    (0x14c838, 0xd503201f, 0xb94e5821),  # ldr w1, [x1, #0xe58]
    (0x14c83c, 0xd503201f, 0x17fffeae),  # b #0x14c2f4
    (0x14c2f4, 0xd503201f, 0x37300041),  # tbnz w1, #6, #0x14c2fc
    (0x14c2f8, 0xd503201f, 0x17fee89e),  # b #0x106570
    (0x14c2fc, 0xd503201f, 0xd65f03c0),  # ret
    (0x14caa8, 0x17fee6b2, 0x17ffff63),  # b #0x14c834
    # The two kinds of popup (OK, and two buttons) only replace their own kind.
    # When one of ours opens, close an open popup of either kind: a step
    # answered in Fluidd, or a stock error that ours is about.
    (0x14c0b4, 0xd503201f, 0xa9bf7bfd),  # stp x29, x30, [sp, #-0x10]!
    (0x14c0b8, 0xd503201f, 0xb0012a40),  # adrp x0, #0x2695000
    (0x14c0bc, 0xd503201f, 0x1400001e),  # b #0x14c134
    (0x14c134, 0xd503201f, 0xb94e5800),  # ldr w0, [x0, #0xe58]
    (0x14c138, 0xd503201f, 0x51014000),  # sub w0, w0, #0x50
    (0x14c13c, 0xd503201f, 0x1400000a),  # b #0x14c164
    (0x14c164, 0xd503201f, 0x7100501f),  # cmp w0, #0x14
    (0x14c168, 0xd503201f, 0x54000562),  # b.hs #0x14c214
    (0x14c16c, 0xd503201f, 0x14000026),  # b #0x14c204
    (0x14c204, 0xd503201f, 0x97febf17),  # bl #0xfbe60
    (0x14c208, 0xd503201f, 0x97fec362),  # bl #0xfcf90
    (0x14c20c, 0xd503201f, 0x14000002),  # b #0x14c214
    (0x14c214, 0xd503201f, 0xa8c17bfd),  # ldp x29, x30, [sp], #0x10
    (0x14c218, 0xd503201f, 0x17fe030e),  # b #0xcce50
    (0x14cc28, 0x97fe008a, 0x97fffd23),  # bl #0x14c0b4
    (0x14cd60, 0x97fe003c, 0x97fffcd5),  # bl #0x14c0b4
)


def patch_gui(path):
    with open(path, "rb") as f:
        data = bytearray(f.read())
    if hashlib.sha256(data).hexdigest() != GUI_SHA256:
        return False
    for addr, old, new in GUI_PATCHES:
        if data[addr:addr + 4] != old.to_bytes(4, "little"):
            sys.exit("!! Unexpected instruction at %#x in %s" % (addr, path))
        data[addr:addr + 4] = new.to_bytes(4, "little")
    with open(path, "r+b") as f:
        f.write(data)
    return True


patched = patch_gui(sys.argv[2])
if not patched:
    print("touchscreen: unknown program, not patched: popups keep their code "
          "number and have no icons, and Continue opens the print page")
else:
    icons = virtual_toolheads.screen_icons()
    for icon in set(icons.values()):
        if not os.path.exists(os.path.join(os.environ["ROOT"],
                                           icon[len("A:/"):])):
            sys.exit("!! No icon %s" % icon)
    add("text/qr_url_*.json", icons)

# "Continue" and "Code" are the screen's own translations
for path, text in files("locales/*.json"):
    have = json.loads(text)
    lang = os.path.basename(path)[:-len(".json")]
    stop, question = STOP.get(lang, STOP["en-GB"])
    labels = {"resolve_continue_print": have["continue"],
              "abort_print": stop,
              "tip_stop_print": question,
              "support_tip": ""}
    if not patched or lang == "he-IL":
        labels["error_code"] = have["msg_code"]
    for key, label in labels.items():
        text = re.sub(r'("%s"\s*:\s*)"(?:[^"\\]|\\.)*"' % key,
                      lambda m: m.group(1) + json.dumps(label, ensure_ascii=False),
                      text)
    save(path, text, labels)
print("touchscreen: %d popup texts" % len(texts))
PY
