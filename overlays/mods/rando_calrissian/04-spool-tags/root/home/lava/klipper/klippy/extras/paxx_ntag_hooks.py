# Paxx NTAG hooks (paxx-spool-tags). GPL-3.0.
#
# Gives Paxx's fm175xx_reader the card hooks Bespok3d's u1-base-fm175xx-reader adds, so LayerLab's
# spool_tags_writer.py runs unchanged on Paxx extended firmware:
#   fm._card_type_handlers[0x04] = handler(reader) -> (card_type, card_data, result)
#   reader.read_nfc_type2_pages(page, n) -> (err, 16 bytes)     (an NTAG READ answers 4 pages)
#   reader.transceive(data, recv_len, send_crc=, recv_crc=) -> (err, bytes)
#   reader.reactivate_card(), reader.selected_card_uid()
#
# Paxx's NTAG patch reads a tag in FM175XXReader.__reader_a_ntag215_read_all_data, on the reader's
# own thread with the tag selected. That method is replaced on the instance by one that calls
# _card_type_handlers[0x04]. The default handler there is Paxx's own read, so a handler hooked in
# on top (spool_tags_writer's) finishes with it and normal reading carries on. Nothing on disk changes.
# Only works with Filament Detection = Snapmaker (External/OpenRFID turns this reader off).
import logging

try:
    from . import fm175xx_reader as fm_mod
except ImportError:          # tests
    fm_mod = None

NTAG_KEY = 0x04              # the key spool_tags_writer hooks into (Bespok3d's)
P = "_FM175XXReader__"       # name-mangled privates of fm175xx_reader.FM175XXReader
NEEDED = ("reader_a_ntag215_read_all_data", "reader_a_ntag_page_read", "command_exe",
          "reader_a_activate", "picc_a")


class Reader:
    """The reader as a card handler sees it: Bespok3d's API on Paxx's private methods."""

    def __init__(self, fm):
        self.fm = fm

    def _p(self, name):
        return getattr(self.fm, P + name)

    def read_nfc_type2_pages(self, page, count=4):
        r = self._p("reader_a_ntag_page_read")(page)
        return r.err_code, r.out_param

    def transceive(self, data, recv_len, send_crc=True, recv_crc=True, timeout=10):
        cmd = fm_mod.Fm175xxCmdMetaData()
        cmd.cmd = fm_mod.FM175XX_CMD_TRANSCEIVE
        cmd.send_crc_en = fm_mod.FM175XX_SET if send_crc else fm_mod.FM175XX_RESET
        cmd.recv_crc_en = fm_mod.FM175XX_SET if recv_crc else fm_mod.FM175XX_RESET
        cmd.send_buff = list(data)
        cmd.bytes_to_send, cmd.bits_to_send = len(data), 0
        cmd.recv_buff = [0] * max(recv_len, 1)
        cmd.bytes_to_recv, cmd.bits_to_recv = recv_len, 0
        cmd.timeout = timeout
        r = self._p("command_exe")(cmd)
        out = r.out_param
        ok = r.err_code == fm_mod.FM175XX_OK and out is not None
        return r.err_code, list(out.recv_buff[:out.bytes_recved]) if ok else None

    def reactivate_card(self):
        return self._p("reader_a_activate")()

    def selected_card_uid(self):
        return list(self._p("picc_a").UID)


def install(fm):
    """Give the reader _card_type_handlers and route Paxx's NTAG read through it. Idempotent."""
    missing = [n for n in NEEDED if not hasattr(fm, P + n)]
    if missing:
        raise RuntimeError("Paxx reader is missing %s - firmware changed?" % ", ".join(missing))
    if getattr(fm, "_card_type_handlers", None) is not None:
        return
    paxx_read = getattr(fm, P + "reader_a_ntag215_read_all_data")
    reader = Reader(fm)
    last = {}                    # this read's retry count and Paxx's own result (one reader thread)

    def paxx_ntag(_reader):
        r = last["ret"] = paxx_read(last.get("retry", 3))
        return fm_mod.FM175XX_MIFARE_CARD_TYPE_NTAG, r.out_param, r.err_code

    handlers = {NTAG_KEY: paxx_ntag}

    def read_all(retry_times=3):
        last.clear()
        last["retry"] = retry_times
        try:
            _, data, err = handlers[NTAG_KEY](reader)
        except Exception:
            logging.exception("[paxx_ntag_hooks] card handler failed - plain read")
            return paxx_read(retry_times)
        if "ret" in last:
            return last["ret"]
        # The handler kept the card to itself (spool_tags_writer's look). Paxx still wants bytes;
        # it gets a blank tag, and the writer's guard keeps that result from the printer.
        ret = fm_mod.Fm175xxReturnVal()
        ret.err_code = err
        ret.out_param = list(data) if data else [0] * fm_mod.FM175XX_NTAG215_TOTAL_SIZE
        return ret

    fm._card_type_handlers = handlers
    setattr(fm, P + "reader_a_ntag215_read_all_data", read_all)


class PaxxNtagHooks:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.note = "not hooked yet"
        self.printer.register_event_handler("klippy:connect", self._connect)

    def _connect(self):
        fm = self.printer.lookup_object("fm175xx_reader", None)
        try:
            if fm is None or not getattr(fm, "enabled", True):
                raise RuntimeError("fm175xx_reader is off (Filament Detection set to External?)")
            install(fm)
            self.note = "hooked"
        except Exception as e:
            self.note = str(e)
        logging.info("[paxx_ntag_hooks] %s", self.note)

    def get_status(self, eventtime=None):
        return {"hooked": self.note == "hooked", "note": self.note}


def load_config(config):
    return PaxxNtagHooks(config)
