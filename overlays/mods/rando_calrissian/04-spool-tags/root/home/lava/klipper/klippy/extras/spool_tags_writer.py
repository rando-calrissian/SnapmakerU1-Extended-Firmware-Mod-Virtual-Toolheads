# Spool Tags Writer for the Snapmaker U1 (LayerLab). GPL-3.0. (Was rfid_rw_test before 1.0.0.)
#
# Proves the U1's FM175xx reader can write NTAG tags, not just read them.
#   RFID_DUMP CHANNEL=0               read the whole tag on head 1 and print its UID, type and pages
#   RFID_WRITE_TEST CHANNEL=0 UID=04A1B2C3D4E5F6 [PAGE=39]
#                                     write a test pattern to one user page, read it back,
#                                     put the original 4 bytes back and read that back too
#   RFID_ARM_SPOOL CHANNEL=0 [BRAND= TYPE= SUBTYPE= COLOR= TEMP= BED= WEIGHT= COST= OVERWRITE=1 SECONDS=180]
#                                     write a spool tag as it turns past the reader (during preload)
#   RFID_DISARM CHANNEL=0             stop waiting
#   RFID_PEEK CHANNEL=0               look at the tag on a head without telling anything: the result
#                                     (tag and what's on it, or no tag) is only shown in this add-on's
#                                     status - the printer, Spoolman and SimplyPrint never see it
#
# Safety: writes only touch user pages 4-39 (inside the user area on NTAG213/215/216), never the
# UID, lock, capability or config pages; the tag's UID must match the one you name; the page's
# own bytes are always put back. The reader's own NTAG handler still runs after each job, so the
# spool keeps being read as normal.
import logging
import threading

try:
    from . import fm175xx_reader as fm_mod
except ImportError:          # tests
    fm_mod = None

_log = logging.getLogger('spool_tags_writer')

NTAG_SAK = 0x04
CHANNELS = 4
FIRST_USER_PAGE = 4
LAST_WRITABLE_PAGE = 39       # NTAG213's user area ends at 39; 215/216 go further
MAX_PAGES = 232               # NTAG216 has 231 pages
TAG_SIZES = {0x12: ("NTAG213", 45), 0x3E: ("NTAG215", 135), 0x6D: ("NTAG216", 231)}  # CC size byte
TIMEOUT_S = 8.0
ARM_SECONDS = 180     # how long an armed write waits for the tag
SCAN_EVERY_S = 0.4    # how often the reader is asked to look while a write is armed
PEEK_WAIT_S = 15.0    # a look the reader hasn't got to by then is dropped
CARD_INFO_READ = 0    # fm175xx_reader.FM175XX_CARD_INFO_READ


def _ok():
    return getattr(fm_mod, 'FM175XX_OK', 0)


def read_page(reader, page):
    """4 bytes of one page, or None. A failed read (e.g. after a NAK) gets one re-select."""
    for attempt in range(2):
        err, data = reader.read_nfc_type2_pages(page, 4)
        if err == _ok() and data and len(data) >= 4:
            return list(data[0:4])
        if attempt == 0:
            reader.reactivate_card()
    return None


def write_page(reader, page, four):
    # NTAG WRITE: A2 page d0 d1 d2 d3 (+CRC). The tag answers with a 4-bit ACK the reader may
    # report as an error, so the answer is ignored and the page is read back instead.
    reader.transceive([0xA2, page] + list(four), 1, send_crc=True, recv_crc=False)


def dump(reader):
    uid = clean_uid(reader.selected_card_uid())
    pages = []
    p = 0
    while p < MAX_PAGES:
        err, data = reader.read_nfc_type2_pages(p, 4)
        if err != _ok() or not data:
            break
        for i in range(4):
            pages.append(list(data[i * 4:i * 4 + 4]))
        p += 4
    if len(pages) < MAX_PAGES:
        reader.reactivate_card()          # reading past the end NAKs and halts the tag
    kind = "unknown"
    if len(pages) > 3 and pages[3][0] == 0xE1:
        kind, total = TAG_SIZES.get(pages[3][2], ("Type 2 tag, %d bytes" % (pages[3][2] * 8), None))
        if total:
            pages = pages[:total]          # reads past the end wrap round to page 0
    return {"uid": uid, "kind": kind, "pages": pages}


def write_test(reader, want_uid, page):
    out = {"steps": [], "ok": False}
    say = out["steps"].append
    uid = clean_uid(reader.selected_card_uid())
    if uid != want_uid:
        say("tag on this head is %s, not the one named - nothing written" % hexs(uid))
        return out
    before = read_page(reader, page)
    if before is None:
        say("could not read page %d - nothing written" % page)
        return out
    test = [0x4C, 0x4C, 0x41, 0x42]                         # "LLAB"
    if before == test:
        test = [0x42, 0x41, 0x4C, 0x4C]
    say("page %d was %s" % (page, hexs(before)))
    write_page(reader, page, test)
    got = read_page(reader, page)
    say("wrote %s, read back %s" % (hexs(test), hexs(got) if got else "nothing"))
    wrote = got == test
    write_page(reader, page, before)
    back = read_page(reader, page)
    restored = back == before
    say("put back %s, read back %s" % (hexs(before), hexs(back) if back else "nothing"))
    if not restored:
        say("WARNING: page %d was not restored - it should read %s" % (page, hexs(before)))
    out["ok"] = wrote and restored
    out["wrote"], out["restored"] = wrote, restored
    return out


def clean_uid(raw):
    """The reader keeps the UID as its cascade buffer: 88 (cascade tag) + 7 bytes + zero padding.
    Return the tag's real 4/7/10-byte UID, as printed on the tag and stored by SimplyPrint."""
    b = [x & 0xFF for x in raw]
    out = []
    while b:
        if b[0] == 0x88 and len(b) >= 4:
            out += b[1:4]
            b = b[4:]
        else:
            out += b[0:4]
            b = b[4:]
            break
    while len(out) > 4 and len(out) not in (4, 7, 10):
        out.pop()
    return out


# --- writing a spool -------------------------------------------------------------------------
# OpenSpool, as the RFID Spool Reader reads it: one NDEF MIME record "application/json" holding
# {"protocol": "openspool", ...}. The reader uses min_temp as the print temperature, so it must
# be the temperature to print at, and bed_min_temp is the bed.
MATERIAL_TEMPS = {           # nozzle to print at, nozzle max, bed
    "PLA": (210, 230, 60), "PETG": (240, 260, 70), "ABS": (250, 270, 90), "ASA": (250, 270, 90),
    "TPU": (220, 240, 40), "PA": (260, 280, 80), "PC": (270, 290, 100), "PVA": (200, 220, 60),
    "HIPS": (240, 260, 90), "PET": (240, 260, 70),
}
MIME = b"application/json"


def material_temps(material):
    m = material.upper().split("-")[0].split(" ")[0]
    for name in sorted(MATERIAL_TEMPS, key=len, reverse=True):
        if m == name or m.startswith(name + "+") or m.startswith(name + "-") or m == name + "CF":
            return MATERIAL_TEMPS[name]
    return MATERIAL_TEMPS.get(m)


def spool_json(brand, material, subtype, rgba, temp=None, bed=None, weight=None, cost=None):
    """The OpenSpool fields for one spool. Raises ValueError for anything that can't be written."""
    brand = "" if (brand or "").strip().upper() == "NONE" else brand
    subtype = "" if (subtype or "").strip().upper() == "NONE" else subtype
    material = (material or "").strip().upper()
    if not material or material == "NONE":
        raise ValueError("no material set for this head")
    t = material_temps(material)
    if t is None and not (temp and bed):
        raise ValueError("don't know temperatures for %s - give TEMP= and BED=" % material)
    nozzle, nozzle_max, bed_t = t if t else (temp, temp + 20, bed)
    if temp:
        nozzle, nozzle_max = temp, max(nozzle_max, temp)
    if bed:
        bed_t = bed
    rgba = (rgba or "FFFFFFFF").strip().lstrip("#").upper()
    if len(rgba) == 6:
        rgba += "FF"
    if len(rgba) != 8 or any(c not in "0123456789ABCDEF" for c in rgba):
        raise ValueError("colour %r isn't RRGGBB" % rgba)
    d = {"protocol": "openspool", "version": "1.0", "type": material, "color_hex": rgba[:6],
         "brand": (brand or "").strip() or "Generic", "min_temp": nozzle, "max_temp": nozzle_max,
         "bed_min_temp": bed_t, "bed_max_temp": bed_t}
    if subtype and subtype.strip() and subtype.strip().lower() != "basic":
        d["subtype"] = subtype.strip()
    if rgba[6:] != "FF":
        d["alpha"] = rgba[6:]
    if weight:
        weight = int(weight)
        if not 1 <= weight <= 10000:
            raise ValueError("weight %d g isn't a spool weight" % weight)
        d["weight"] = weight          # the filament on a full spool, in grams
    if cost:
        cost = round(float(cost), 2)
        if not 0 < cost < 100000:
            raise ValueError("cost %s isn't a spool price" % cost)
        d["cost"] = int(cost) if cost == int(cost) else cost   # what the spool cost, your currency
    return d


def ndef_bytes(data):
    """The bytes to write from page 4: NDEF TLV holding one MIME record, then a terminator."""
    import json
    payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
    if len(payload) < 256:
        rec = bytes([0xD2, len(MIME), len(payload)]) + MIME + payload          # MB ME SR, TNF=MIME
    else:
        rec = bytes([0xC2, len(MIME)]) + len(payload).to_bytes(4, "big") + MIME + payload
    if len(rec) < 0xFF:
        tlv = bytes([0x03, len(rec)]) + rec
    else:
        tlv = bytes([0x03, 0xFF]) + len(rec).to_bytes(2, "big") + rec
    out = tlv + b"\xFE"
    return out + b"\x00" * (-len(out) % 4)


def user_pages(cc):
    """Number of writable user pages after page 3 from the capability container, or None."""
    if len(cc) < 4 or cc[0] != 0xE1 or (cc[3] & 0x0F) != 0x00:     # not NDEF, or write access denied
        return None
    return cc[2] * 8 // 4


def has_spool_data(page4):
    """Page 4 starts an NDEF TLV with a record in it (a blank tag is 03 00 FE)."""
    return len(page4) >= 2 and page4[0] == 0x03 and page4[1] != 0x00


def write_spool(reader, blob, overwrite=False, want_uid=None):
    out = {"steps": [], "ok": False}
    say = out["steps"].append
    uid = clean_uid(reader.selected_card_uid())
    out["uid"] = uid
    if want_uid is not None and uid != want_uid:
        say("tag on this head is %s, not the one named - nothing written" % hexs(uid))
        return out
    cc = read_page(reader, 3)
    first = read_page(reader, 4)
    if cc is None or first is None:
        say("could not read the tag - nothing written")
        return out
    n = user_pages(cc)
    if n is None:
        say("not a writable NTAG (CC %s) - nothing written" % hexs(cc))
        return out
    if len(blob) > n * 4:
        say("spool data is %d bytes, the tag holds %d - nothing written" % (len(blob), n * 4))
        return out
    if has_spool_data(first) and not overwrite:
        say("this tag already holds spool data - add OVERWRITE=1 to replace it. Nothing written")
        return out
    pages = [list(blob[i:i + 4]) for i in range(0, len(blob), 4)]
    for i, four in enumerate(pages):
        write_page(reader, 4 + i, four)
    bad = [4 + i for i, four in enumerate(pages) if read_page(reader, 4 + i) != four]
    if bad:
        say("pages %s did not read back right - write failed" % bad)
        return out
    say("wrote and checked %d pages (%d bytes) on tag %s" % (len(pages), len(blob), hexs(uid)))
    out["ok"] = True
    return out


# --- writing while the spool turns (RFID_ARM_SPOOL) ------------------------------------------
# The tag is only in range for a moment each turn, e.g. while the U1 preloads a new spool. So the
# write is a job that waits for the tag and does as much as it can on each pass. Page 4 (the start
# of the NDEF data) is blanked first and written last: until the very last page is in, the tag
# reads as blank, never as half a spool.
BLANK4 = [0x03, 0x00, 0xFE, 0x00]


def new_arm(blob, data, overwrite=False, want_uid=None):
    return {"pages": [list(blob[i:i + 4]) for i in range(0, len(blob), 4)], "data": data,
            "overwrite": overwrite, "uid": want_uid, "checked": False, "blanked": False,
            "done": set(), "state": "waiting", "message": "Waiting for the tag to come past the reader",
            "passes": 0}


def new_clear(want_uid=None):
    """A job that wipes a spool tag back to blank as it comes past (RFID_ARM_CLEAR). How many pages
    to wipe is only known once the tag is read (its NDEF length), so pages is filled in then."""
    job = new_arm(b"", None, True, want_uid)
    job.update(pages=None, clear=True)
    return job


def ndef_pages(page4, n):
    """How many pages (from page 4 on) the NDEF data starting at page 4 takes, at most n."""
    if len(page4) < 2 or page4[0] != 0x03:
        return 1
    if page4[1] == 0xFF:
        size = 4 + ((page4[2] << 8) | page4[3]) + 1 if len(page4) >= 4 else 4
    else:
        size = 2 + page4[1] + 1                          # TLV header, data, FE terminator
    return max(1, min(n, -(-size // 4)))


def arm_progress(job):
    if job["pages"] is None:
        return 0
    n = len(job["pages"])
    return n if job["state"] == "done" else min(len(job["done"]) + (1 if job["blanked"] else 0), n - 1)


def arm_step(reader, job):
    """One pass of the tag past the reader: write what fits in it, check each page, stop anywhere."""
    job["passes"] += 1
    uid = clean_uid(reader.selected_card_uid())
    if job["uid"] is not None and uid != job["uid"]:
        job["message"] = "A different tag (%s) came past - left alone" % hexs(uid)
        return
    pages = job["pages"]
    if not job["checked"]:
        cc = read_page(reader, 3)
        first = read_page(reader, 4)
        if cc is None or first is None:
            job["message"] = "Saw the tag but couldn't read it - waiting for the next pass"
            return
        n = user_pages(cc)
        if n is None:
            job["state"], job["message"] = "failed", "Not a writable NTAG tag (CC %s) - nothing written" % hexs(cc)
            return
        if pages is not None and len(pages) > n:
            job["state"], job["message"] = "failed", ("Tag too small: spool data is %d bytes, the tag holds %d "
                                                      "(use an NTAG215 or 216) - nothing written" % (len(pages) * 4, n * 4))
            return
        if job.get("clear"):
            if not has_spool_data(first) and first[:3] == BLANK4[:3]:
                job["uid"], job["checked"] = uid, True
                job["pages"], job["state"] = [BLANK4], "done"
                job["message"] = "Tag %s was already blank - nothing to clear" % hexs(uid)
                return
            # page 4 blank, the old data's pages zeroed, page 4 checked last
            job["pages"] = [BLANK4] + [[0, 0, 0, 0]] * (ndef_pages(first, n) - 1)
            pages = job["pages"]
        elif has_spool_data(first) and not job["overwrite"]:
            job["state"], job["message"] = "failed", "This tag already holds a spool - tick Overwrite to replace it"
            return
        job["uid"], job["checked"] = uid, True
    job["state"] = "writing"
    if not job["blanked"]:
        write_page(reader, 4, BLANK4)
        if read_page(reader, 4) != BLANK4:
            job["message"] = "Tag moved away - carrying on next pass"
            return
        job["blanked"] = True
    for i in range(1, len(pages)):
        if i in job["done"]:
            continue
        write_page(reader, 4 + i, pages[i])
        if read_page(reader, 4 + i) != pages[i]:
            job["message"] = "Tag moved away at page %d of %d - carrying on next pass" % (i + 1, len(pages))
            return
        job["done"].add(i)
    write_page(reader, 4, pages[0])
    if read_page(reader, 4) != pages[0]:
        job["message"] = "Tag moved away on the last page - carrying on next pass"
        return
    job["state"] = "done"
    job["message"] = ("%s and checked: %d pages on tag %s in %d pass%s" % (
        "Cleared - tag is blank" if job.get("clear") else "Written", len(pages), hexs(uid), job["passes"],
        "" if job["passes"] == 1 else "es"))


def spool_from_ndef(raw):
    """The OpenSpool JSON in NDEF bytes starting at page 4, or None. A blank or other tag is None."""
    import json
    b = bytes(raw)
    if len(b) < 2 or b[0] != 0x03 or b[1] == 0x00:
        return None
    if b[1] == 0xFF:
        if len(b) < 4:
            return None
        size, body = (b[2] << 8) | b[3], b[4:]
    else:
        size, body = b[1], b[2:]
    rec = body[:size]
    if len(rec) < 3:
        return None
    flags, tlen = rec[0], rec[1]
    if flags & 0x07 != 0x02:                      # TNF must be MIME
        return None
    if flags & 0x10:                              # short record
        plen, at = rec[2], 3
    else:
        if len(rec) < 6:
            return None
        plen, at = int.from_bytes(rec[2:6], "big"), 6
    idlen = 0
    if flags & 0x08:                              # an ID length byte, and the ID after the type
        idlen, at = rec[at], at + 1
    mime = rec[at:at + tlen]
    payload = rec[at + tlen + idlen:at + tlen + idlen + plen]
    if mime != MIME:
        return None
    try:
        d = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) else None


def look(reader):
    """What a tag holds, read without writing anything: its UID, blank or not, and the spool on it."""
    uid = clean_uid(reader.selected_card_uid())
    out = {"uid": hexs(uid), "blank": False, "spool": None, "readable": True}
    cc, first = read_page(reader, 3), read_page(reader, 4)
    if cc is None or first is None:
        out["readable"] = False
        return out
    if not has_spool_data(first):
        out["blank"] = True
        return out
    n = ndef_pages(first, user_pages(cc) or (LAST_WRITABLE_PAGE - 3))
    raw = list(first)
    for p in range(5, 4 + n):
        pg = read_page(reader, p)
        if pg is None:
            out["readable"] = False
            return out
        raw += pg
    out["spool"] = spool_from_ndef(raw)
    return out


def single_channel(flag):
    """The head the reader is scanning, if it's scanning exactly one, else None."""
    if not flag or flag & (flag - 1):
        return None
    return flag.bit_length() - 1


def hexs(bs):
    return "".join("%02X" % (b & 0xFF) for b in bs)


def parse_uid(s):
    s = s.replace(":", "").replace(" ", "").strip()
    if len(s) not in (8, 14, 20) or any(c not in "0123456789abcdefABCDEF" for c in s):
        return None
    return [int(s[i:i + 2], 16) for i in range(0, len(s), 2)]


class RfidRwTest:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.lock = threading.Lock()
        self.job = None
        self.armed = {}                     # channel -> arm job (see new_arm)
        self.last = [None] * CHANNELS       # channel -> the last arm job's outcome, for the status
        self.seen = [None] * CHANNELS       # channel -> UID of the last NTAG tag read there
        self.peek = {}                      # channel -> {"at": time asked, "answered": bool}
        self.looked = [None] * CHANNELS     # channel -> what the last look found (see _looked)
        self._real_request = None           # the reader's own request_read_card_info
        self.timer = None
        self.turn = 0
        self.printer.register_event_handler('klippy:ready', self._ready)
        gcode = self.printer.lookup_object('gcode')
        gcode.register_command('RFID_DUMP', self.cmd_dump, desc="Read a whole NTAG tag on one head")
        gcode.register_command('RFID_WRITE_TEST', self.cmd_write_test,
                               desc="Write a test pattern to one NTAG page and put it back")
        gcode.register_command('RFID_WRITE_SPOOL', self.cmd_write_spool,
                               desc="Write the filament set on the screen for a head to its NTAG tag")
        gcode.register_command('RFID_ARM_SPOOL', self.cmd_arm_spool,
                               desc="Write a spool tag on one head as it turns past the reader (e.g. while preloading)")
        gcode.register_command('RFID_ARM_CLEAR', self.cmd_arm_clear,
                               desc="Wipe a spool tag on one head back to blank as it turns past the reader")
        gcode.register_command('RFID_DISARM', self.cmd_disarm, desc="Stop waiting to write a spool tag")
        gcode.register_command('RFID_PEEK', self.cmd_peek,
                               desc="Look at the tag on one head without the printer, Spoolman or SimplyPrint seeing it")

    def _ready(self):
        try:
            self._hook()          # from the start, so the status can show each head's tag
        except Exception:
            _log.info("spool_tags_writer: reader not hooked yet")

    def get_status(self, eventtime=None):
        with self.lock:
            jobs = []
            for ch in range(CHANNELS):
                job = self.armed.get(ch) or self.last[ch]
                if job is None:
                    jobs.append(None)
                    continue
                jobs.append({"state": job["state"], "message": job["message"], "armed": ch in self.armed,
                             "pages_done": arm_progress(job), "pages": len(job["pages"] or [0]),
                             "uid": hexs(job["uid"]) if job["uid"] else "", "clear": bool(job.get("clear")),
                             "spool": dict(job["data"] or {}), "seconds_left": max(0, int(job.get("until", 0) - (
                                 eventtime or 0))) if ch in self.armed and eventtime else 0})
            now = eventtime or 0
            looked = [dict(lk, age=max(0, int(now - lk["at"]))) if lk else None for lk in self.looked]
            for lk in looked:
                if lk:
                    lk.pop("at", None)
            return {"jobs": jobs, "tags": [hexs(u) if u else "" for u in self.seen], "peek": True,
                    "looked": looked, "looking": sorted(self.peek)}

    # The reader calls one handler per card type. Ours runs a pending job, then hands the card to
    # whatever handler was there before (the RFID Spool Reader's), so normal reading carries on.
    def _hook(self):
        fm = self.printer.lookup_object('fm175xx_reader', None)
        handlers = getattr(fm, '_card_type_handlers', None)
        if handlers is None:
            raise self.printer.command_error("The U1 reader patch isn't there (u1-base-fm175xx-reader)")
        cur = handlers.get(NTAG_SAK)
        if getattr(cur, '_rfid_rw_test', False):
            return fm
        orig = cur

        def handler(reader):
            ch = single_channel(self._scanning(fm))
            if ch is not None and ch in self.peek and ch not in self.armed:
                try:
                    found = look(reader)
                except Exception as e:
                    _log.exception("spool_tags_writer look")
                    found = {"uid": "", "blank": False, "spool": None, "readable": False, "error": str(e)}
                with self.lock:
                    if ch in self.peek:
                        self.peek[ch]["answered"] = True
                        self.looked[ch] = dict(found, state="tag", at=self.printer.get_reactor().monotonic())
                return getattr(fm_mod, 'FM175XX_MIFARE_CARD_TYPE_NTAG', 0), None, _ok()   # nobody else told
            if ch is not None:
                self.seen[ch] = clean_uid(reader.selected_card_uid())
                with self.lock:
                    arm = self.armed.get(ch)
                if arm is not None:
                    try:
                        arm_step(reader, arm)
                    except Exception as e:
                        _log.exception("spool_tags_writer arm")
                        arm["message"] = "Reader error: %s - carrying on next pass" % e
                    if arm["state"] in ("done", "failed"):
                        with self.lock:
                            if self.armed.get(ch) is arm:
                                del self.armed[ch]
                            self.last[ch] = arm
                        if arm["state"] == "done" and not arm.get("clear"):
                            self._take_screen(ch)     # blanks the head on screen, then reads the tag again
            with self.lock:
                job = self.job
                # Only take the job when the reader is scanning that job's head and no other, so a
                # write can't land on a tag on a different head.
                if job is not None and self._scanning(fm) not in (None, 1 << job["ch"]):
                    job = None
                elif job is not None:
                    self.job = None
            if job is not None:
                try:
                    job["result"] = job["fn"](reader)
                except Exception as e:
                    _log.exception("spool_tags_writer job")
                    job["result"] = {"error": str(e)}
                job["done"].set()
            if orig is not None:
                return orig(reader)
            return getattr(fm_mod, 'FM175XX_MIFARE_CARD_TYPE_NTAG', 0), None, _ok()
        handler._rfid_rw_test = True
        handlers[NTAG_SAK] = handler
        return fm

    # A look must never reach the printer: when a read finds no tag, the printer blanks that head's
    # filament, and when it finds one, the Spoolman/SimplyPrint plugins act on it. So the reader's
    # "read finished" call is caught for heads being looked at, and a real read asked for meanwhile
    # (filament going in) cancels the look so it goes through as normal.
    def _guard(self, fm):
        name = next((n for n in dir(fm) if n.endswith("__card_info_deal_cb")), None)
        cb = getattr(fm, name, None) if name else None
        if not callable(cb):
            return False
        if not getattr(cb, "_rfid_rw_test", False):
            def deal(ch, op, result, card_type, data, orig=cb):
                with self.lock:
                    p = self.peek.pop(ch, None) if op == CARD_INFO_READ else None
                    if p is not None and not p["answered"]:
                        self.looked[ch] = {"state": "none" if data is None else "other",
                                           "at": self.printer.get_reactor().monotonic()}
                if p is not None:
                    return None
                return orig(ch, op, result, card_type, data)
            deal._rfid_rw_test = True
            setattr(fm, name, deal)
        req = fm.request_read_card_info
        if not getattr(req, "_rfid_rw_test", False):
            def request(channel, real=req):
                with self.lock:
                    self.peek.pop(channel, None)          # someone really wants this head read
                return real(channel)
            request._rfid_rw_test = True
            fm.request_read_card_info = request
            self._real_request = req
        return True

    def _printing(self):
        ps = self.printer.lookup_object('print_stats', None)
        try:
            return (ps.get_status(self.printer.get_reactor().monotonic()) or {}).get("state") in ("printing", "paused")
        except Exception:
            return False

    def cmd_peek(self, gcmd):
        self._look(gcmd.get_int('CHANNEL', minval=0, maxval=CHANNELS - 1))

    def _look(self, ch):
        fm = self._hook()
        # A look that can't happen says nothing. An error here would put a "System Anomaly" box on
        # the printer's screen, and Spool Tags asks every few seconds, so a print starting between
        # its check and this one would pop one up. It simply looks again later.
        if self._printing():
            return
        if not self._guard(fm):
            _log.info("spool_tags_writer: reader can't be looked at safely - look skipped")
            return
        now = self.printer.get_reactor().monotonic()
        with self.lock:
            for c, p in list(self.peek.items()):
                if now - p["at"] > PEEK_WAIT_S:
                    del self.peek[c]
            if self.armed or self.peek or self._scanning(fm) not in (0, None):
                return       # busy: Spool Tags simply looks again later (silent - it asks every few seconds)
            self.peek[ch] = {"at": now, "answered": False}
        if hasattr(fm, "_first_scan_fail_fast"):
            fm._first_scan_fail_fast = True          # no tag: give up after ~0.5 s, not ~7 s
        self._real_request(ch)
        # silent: Spool Tags reads the answer from this add-on's status; a line per look flooded the console

    @staticmethod
    def _scanning(fm):
        """The reader's set of heads waiting to be scanned, or None if it can't be seen."""
        for name in dir(fm):
            if name.endswith("__card_info_read_flag"):
                return getattr(fm, name)
        return None

    def _run(self, gcmd, fn):
        ch = gcmd.get_int('CHANNEL', minval=0, maxval=CHANNELS - 1)
        fm = self._hook()
        job = {"fn": fn, "done": threading.Event(), "result": None, "ch": ch}
        with self.lock:
            self.job = job
        fm.request_read_card_info(ch)
        reactor = self.printer.get_reactor()
        end = reactor.monotonic() + TIMEOUT_S
        while not job["done"].is_set() and reactor.monotonic() < end:
            reactor.pause(reactor.monotonic() + 0.1)
        with self.lock:
            if self.job is job:
                self.job = None
        if not job["done"].is_set():
            raise gcmd.error("No NTAG tag answered on head %d within %ds" % (ch + 1, TIMEOUT_S))
        r = job["result"]
        if "error" in r:
            raise gcmd.error("Reader error: %s" % r["error"])
        return ch, r

    def cmd_dump(self, gcmd):
        ch, r = self._run(gcmd, dump)
        lines = ["Head %d: %s, UID %s, %d pages read" % (ch + 1, r["kind"], hexs(r["uid"]), len(r["pages"]))]
        for i in range(0, len(r["pages"]), 4):
            row = r["pages"][i:i + 4]
            text = "".join(chr(b) if 32 <= b < 127 else "." for pg in row for b in pg)
            lines.append("%3d: %s  %s" % (i, " ".join(hexs(pg) for pg in row), text))
        gcmd.respond_info("\n".join(lines))

    def cmd_write_test(self, gcmd):
        want = parse_uid(gcmd.get('UID'))
        if want is None:
            raise gcmd.error("UID= must be the tag's UID in hex, as RFID_DUMP shows it")
        page = gcmd.get_int('PAGE', LAST_WRITABLE_PAGE, minval=FIRST_USER_PAGE, maxval=LAST_WRITABLE_PAGE)
        ch, r = self._run(gcmd, lambda reader: write_test(reader, want, page))
        head = "WRITE WORKS" if r["ok"] else "WRITE TEST FAILED"
        gcmd.respond_info("Head %d page %d: %s\n%s" % (ch + 1, page, head, "\n".join(r["steps"])))


    def _take_screen(self, ch):
        """Blank this head on the printer's screen so the tag just written shows there.

        The U1 only takes a tag that isn't a Snapmaker one onto its screen when that head shows
        nothing (print_task_config._rfid_filament_info_update_cb) - and it only blanks a head when
        filament leaves the sensor. So a tag written onto a spool already in never showed: the
        screen kept the old filament (PETG on Marty's silver spool, 2026-12-15). Done on Klipper's
        own thread, queued before the read that follows, so that read fills the head in."""
        ptc = self.printer.lookup_object('print_task_config', None)
        if ptc is None or not hasattr(ptc, "reset_filament_info"):
            return
        reactor = self.printer.get_reactor()
        def run(et=None):
            ptc.reset_filament_info(ch)
            # Bespok3d's reader hands NTAG tags over as OFFICIAL with SKU 0, and the U1 also skips an
            # official tag whose SKU matches the head's - true of every such tag. Not official any
            # more = the read that follows is taken.
            cfg = getattr(ptc, "print_task_config", None)
            try:
                cfg["filament_official"][ch] = False
            except Exception:
                pass
            # Then read the tag again. The reader's own read-back on the pass that finished the
            # write can reach the screen before this blanking does, and is then skipped. And the
            # fresh read is only asked for once that pass is over: the reader clears a head's
            # request when it finishes a pass, so one asked for during it was wiped (the screen
            # stayed blank on Marty's filming take, 2026-12-15).
            fm = self.printer.lookup_object('fm175xx_reader', None)
            if fm is not None:
                tries = [0]
                def reread(eventtime):
                    flag = self._scanning(fm)
                    tries[0] += 1
                    if flag is not None and flag & (1 << ch) and tries[0] < 40:
                        return eventtime + 0.25            # that head's pass is still going
                    fm.request_read_card_info(ch)
                    return reactor.NEVER
                reactor.register_timer(reread, reactor.monotonic() + 0.25)
        if hasattr(reactor, "register_async_callback"):
            reactor.register_async_callback(run)
        else:
            run()

    def _screen(self, ch):
        ptc = self.printer.lookup_object('print_task_config', None)
        if ptc is None:
            return {}
        st = ptc.get_status(self.printer.get_reactor().monotonic())

        def at(key):
            v = st.get(key) or []
            return str(v[ch]) if ch < len(v) and v[ch] is not None else ""
        return {"brand": at("filament_vendor"), "material": at("filament_type"),
                "subtype": at("filament_sub_type"), "rgba": at("filament_color_rgba")}

    def cmd_write_spool(self, gcmd):
        ch = gcmd.get_int('CHANNEL', minval=0, maxval=CHANNELS - 1)
        data = self._spool_from(gcmd, ch)
        blob = ndef_bytes(data)
        uid = gcmd.get('UID', None)
        want = parse_uid(uid) if uid else None
        if uid and want is None:
            raise gcmd.error("UID= must be the tag's UID in hex, as RFID_DUMP shows it")
        overwrite = gcmd.get_int('OVERWRITE', 0, minval=0, maxval=1) == 1
        ch, r = self._run(gcmd, lambda reader: write_spool(reader, blob, overwrite, want))
        what = "%s %s %s #%s" % (data["brand"], data["type"], data.get("subtype", ""), data["color_hex"])
        head = "SPOOL TAG WRITTEN: " + " ".join(what.split()) if r["ok"] else "NOT WRITTEN"
        gcmd.respond_info("Head %d: %s\n%s" % (ch + 1, head, "\n".join(r["steps"])))
        if r["ok"]:
            self._take_screen(ch)              # blanks the head, then reads the tag back so it shows


    def _spool_from(self, gcmd, ch):
        f = self._screen(ch)
        for key, param in (("brand", "BRAND"), ("material", "TYPE"), ("subtype", "SUBTYPE"), ("rgba", "COLOR")):
            v = gcmd.get(param, None)
            if v is not None:
                f[key] = v
        try:
            return spool_json(f.get("brand"), f.get("material"), f.get("subtype"), f.get("rgba"),
                              gcmd.get_int('TEMP', 0, minval=0, maxval=350) or None,
                              gcmd.get_int('BED', 0, minval=0, maxval=120) or None,
                              gcmd.get_int('WEIGHT', 0, minval=0, maxval=10000) or None,
                              self._cost(gcmd))
        except ValueError as e:
            raise gcmd.error("Head %d: %s" % (ch + 1, e))

    @staticmethod
    def _cost(gcmd):
        v = gcmd.get('COST', None)
        if not v:
            return None
        try:
            return float(v)
        except ValueError:
            raise gcmd.error("COST= must be a number, like 24.99")

    def cmd_arm_spool(self, gcmd):
        ch = gcmd.get_int('CHANNEL', minval=0, maxval=CHANNELS - 1)
        data = self._spool_from(gcmd, ch)
        uid = gcmd.get('UID', None)
        want = parse_uid(uid) if uid else None
        if uid and want is None:
            raise gcmd.error("UID= must be the tag's UID in hex, as RFID_DUMP shows it")
        seconds = gcmd.get_int('SECONDS', ARM_SECONDS, minval=5, maxval=600)
        self._hook()
        job = new_arm(ndef_bytes(data), data, gcmd.get_int('OVERWRITE', 0, minval=0, maxval=1) == 1, want)
        self._start(ch, job, seconds)
        what = " ".join(("%s %s %s #%s" % (data["brand"], data["type"], data.get("subtype", ""), data["color_hex"])).split())
        gcmd.respond_info("Head %d: writing %s to the tag" % (ch + 1, what))

    def _start(self, ch, job, seconds):
        reactor = self.printer.get_reactor()
        job["until"] = reactor.monotonic() + seconds
        with self.lock:
            self.armed[ch] = job
            self.last[ch] = None
        if self.timer is None:
            self.timer = reactor.register_timer(self._tick, reactor.NOW)
        else:
            reactor.update_timer(self.timer, reactor.NOW)

    def cmd_arm_clear(self, gcmd):
        ch = gcmd.get_int('CHANNEL', minval=0, maxval=CHANNELS - 1)
        uid = gcmd.get('UID', None)
        want = parse_uid(uid) if uid else None
        if uid and want is None:
            raise gcmd.error("UID= must be the tag's UID in hex, as RFID_DUMP shows it")
        seconds = gcmd.get_int('SECONDS', ARM_SECONDS, minval=5, maxval=600)
        self._hook()
        self._start(ch, new_clear(want), seconds)
        gcmd.respond_info("Head %d: clearing the tag" % (ch + 1))

    def cmd_disarm(self, gcmd):
        ch = gcmd.get_int('CHANNEL', minval=0, maxval=CHANNELS - 1)
        with self.lock:
            job = self.armed.pop(ch, None)
            if job is not None:
                job["state"], job["message"] = "stopped", "Stopped - %s" % (
                    "nothing written" if not job["blanked"] else "the tag was left blank")
                self.last[ch] = job
        gcmd.respond_info("Head %d: %s" % (ch + 1, job["message"] if job else "nothing was waiting"))

    def _tick(self, eventtime):
        """While a write waits, keep the reader looking at that head (one head per tick)."""
        fm = self.printer.lookup_object('fm175xx_reader', None)
        with self.lock:
            for ch, job in list(self.armed.items()):
                if eventtime >= job["until"]:
                    job["state"] = "expired"
                    job["message"] = ("Timed out - the reader never saw the tag. Check the spool has a tag "
                                      "and it sits near the hub" if not job["passes"] else
                                      "Timed out part way - the tag was left blank. Arm it again")
                    del self.armed[ch]
                    self.last[ch] = job
            chans = sorted(self.armed)
        if not chans:
            return self.printer.get_reactor().NEVER
        if fm is not None and self._scanning(fm) in (0, None):
            self.turn = (self.turn + 1) % len(chans)
            fm.request_read_card_info(chans[self.turn])
        return eventtime + SCAN_EVERY_S


def load_config(config):
    return RfidRwTest(config)
