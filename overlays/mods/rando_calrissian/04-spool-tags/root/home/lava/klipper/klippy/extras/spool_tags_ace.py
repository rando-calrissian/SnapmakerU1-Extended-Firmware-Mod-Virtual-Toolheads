# Spool Tags ACE (rando_calrissian). GPL-3.0.
#
# Writes spool tags for an ACE 2 Pro through multiACE, with the same OpenSpool
# fields the U1's own writer puts on a tag. multiACE's tag writer only knows
# type, colour, brand and nozzle temperatures; this adds subtype, bed
# temperatures, weight, alpha and cost, and leaves the lowest-value fields off
# when the tag is too small (NTAG213 has 144 bytes).
#
#   RFID_WRITE_ACE ACE=0..3 SLOT=0..3 [MATERIAL= COLOR=RRGGBB BRAND= MINTEMP= MAXTEMP=]
#                  [SUBTYPE= BED= WEIGHT= ALPHA=hh COST=]
#
# It records the extra fields, then runs multiACE's ACE_TAG_WRITE (FORMAT=openspool),
# which finds the tag, writes it and reads it back. Nothing of multiACE is
# patched on disk: two of its tag-reader methods are wrapped in memory when
# Klipper is ready, and only while a RFID_WRITE_ACE write is running. If
# multiACE is missing or its code is not what this expects, the command says so
# and nothing is touched.
import inspect
import logging

try:
    from .spool_tags_writer import ndef_bytes
except ImportError:                      # tests
    from spool_tags_writer import ndef_bytes

_log = logging.getLogger('spool_tags_ace')

NTAG213_PAGES = 36            # user pages 4..39, used when the tag's own size can't be read
PENDING_S = 300.0             # a recorded request is forgotten after this long
# Lowest value first: what gets left off a small tag, in this order.
DROP_ORDER = ("cost", "alpha", "weight", "bed_max_temp", "bed_min_temp", "subtype")


def _num(v):
    s = str(v if v is not None else '').strip()
    return int(s) if s.isdigit() else s


def openspool_object(material, color_hex, brand, min_temp, max_temp, extras):
    """The OpenSpool fields, in the same shape spool_tags_writer.spool_json uses."""
    d = {"protocol": "openspool", "version": "1.0", "type": material or '',
         "color_hex": (color_hex or '').lstrip('#').upper()[:6], "brand": brand or ''}
    if str(min_temp or ''):
        d["min_temp"] = _num(min_temp)
    if str(max_temp or ''):
        d["max_temp"] = _num(max_temp)
    x = extras or {}
    sub = str(x.get('subtype') or '').strip()
    if sub and sub.lower() != 'basic':
        d["subtype"] = sub
    if x.get('bed'):
        d["bed_min_temp"] = d["bed_max_temp"] = int(x['bed'])
    if x.get('alpha'):
        d["alpha"] = str(x['alpha']).upper()
    if x.get('weight'):
        d["weight"] = int(x['weight'])
    if x.get('cost'):
        c = round(float(x['cost']), 2)
        d["cost"] = int(c) if c == int(c) else c
    return d


def encode_fitting(obj, max_pages):
    """NDEF bytes for obj, leaving fields off (DROP_ORDER) until they fit in
    max_pages 4-byte pages. Returns (bytes or None, [fields left off]); None when
    even the base fields do not fit."""
    obj = dict(obj)
    dropped = []
    while True:
        data = ndef_bytes(obj)
        if max_pages is None or len(data) // 4 <= max_pages:
            return data, dropped
        for k in DROP_ORDER:
            if k in obj:
                del obj[k]
                dropped.append(k)
                break
        else:
            return None, dropped


class SpoolTagsAce:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.reactor = self.printer.get_reactor()
        self.pending = {}                # (ace, slot) -> (extras, monotonic time)
        self.ctx = None                  # the write running right now
        self.installed = False
        self.reason = 'not checked yet'
        self.gcode.register_command('RFID_WRITE_ACE', self.cmd_write,
                                    desc=self.cmd_write_help)
        self.printer.register_event_handler('klippy:ready', self._ready)

    cmd_write_help = ("Write a spool tag on an ACE 2 Pro slot through multiACE: "
                      "ACE= SLOT= [MATERIAL= COLOR= BRAND= MINTEMP= MAXTEMP= SUBTYPE= BED= WEIGHT= ALPHA= COST=]")

    def get_status(self, eventtime):
        return {'installed': self.installed, 'reason': self.reason}

    # --- hooking multiACE ---------------------------------------------------------
    def _ready(self):
        try:
            if self.printer.lookup_object('ace', None) is None:
                self.reason = 'multiACE is not loaded'
                return
            try:
                from . import ace_rc522 as rc
            except ImportError as e:
                self.reason = 'multiACE tag reader not found (%s)' % e
                return
            self.installed, self.reason = self.install(rc)
        except Exception as e:           # never break Klipper start
            self.installed, self.reason = False, 'hook failed: %s' % e
            _log.exception('spool tags ace hook failed')

    def install(self, rc):
        cls = getattr(rc, 'AceTagReader', None)
        need = ('write_slot', '_openspool_encode', '_rc_user_page_limit')
        if cls is None or any(not hasattr(cls, n) for n in need):
            return False, 'this multiACE version has no tag writer this add-on knows'
        if getattr(cls, '_spool_tags_ace', False):
            return True, 'hooked'
        orig_write = cls.write_slot
        raw = inspect.getattr_static(cls, '_openspool_encode')
        orig_enc = raw.__func__ if isinstance(raw, staticmethod) else raw
        me = self

        def write_slot(reader, idx, slot, ident, respond, *a, **kw):
            extras = me.take(idx, slot)
            me.ctx = {'reader': reader, 'idx': idx, 'slot': slot, 'extras': extras, 'respond': respond}
            try:
                return orig_write(reader, idx, slot, ident, respond, *a, **kw)
            finally:
                me.ctx = None

        def encode(material, color_hex, brand='', min_temp='', max_temp='', version='1.0'):
            c = me.ctx
            if not c or c['extras'] is None:
                return orig_enc(material, color_hex, brand, min_temp, max_temp, version)
            try:
                try:
                    last = c['reader']._rc_user_page_limit(c['idx'], c['slot'])
                except Exception:
                    last = None
                pages = NTAG213_PAGES if last is None else last - 4 + 1
                obj = openspool_object(material, color_hex, brand, min_temp, max_temp, c['extras'])
                data, dropped = encode_fitting(obj, pages)
                if data is None:
                    return orig_enc(material, color_hex, brand, min_temp, max_temp, version)
                if dropped:
                    c['respond']('Spool Tags: this tag is small, so these fields were left off: %s'
                                 % ', '.join(dropped))
                return data
            except Exception:
                _log.exception('spool tags ace encode')
                return orig_enc(material, color_hex, brand, min_temp, max_temp, version)

        cls.write_slot = write_slot
        cls._openspool_encode = staticmethod(encode)
        cls._spool_tags_ace = True
        return True, 'hooked'

    # --- requests -----------------------------------------------------------------
    def record(self, idx, slot, extras):
        self.pending[(idx, slot)] = (extras, self.reactor.monotonic())

    def take(self, idx, slot):
        now = self.reactor.monotonic()
        for k in [k for k, v in self.pending.items() if now - v[1] > PENDING_S]:
            del self.pending[k]
        v = self.pending.pop((idx, slot), None)
        return v[0] if v else None

    @staticmethod
    def _q(s):
        return ' '.join(str(s).replace('"', ' ').replace('\\', ' ').split())

    def cmd_write(self, gcmd):
        if not self.installed:
            raise gcmd.error('RFID_WRITE_ACE: multiACE is not usable here (%s)' % self.reason)
        state = self.printer.lookup_object('print_stats').get_status(self.reactor.monotonic()).get('state')
        if state in ('printing', 'paused'):
            raise gcmd.error('RFID_WRITE_ACE: not while printing')
        ace = gcmd.get_int('ACE', minval=0, maxval=3)
        slot = gcmd.get_int('SLOT', minval=0, maxval=3)
        extras = {
            'subtype': (gcmd.get('SUBTYPE', '') or '').strip(),
            'bed': gcmd.get_int('BED', 0, minval=0, maxval=120),
            'weight': gcmd.get_int('WEIGHT', 0, minval=0, maxval=10000),
            'alpha': (gcmd.get('ALPHA', '') or '').strip(),
            'cost': gcmd.get_float('COST', 0., minval=0., maxval=99999.),
        }
        if extras['alpha'] and (len(extras['alpha']) != 2 or any(c not in '0123456789abcdefABCDEF' for c in extras['alpha'])):
            raise gcmd.error('RFID_WRITE_ACE: ALPHA= must be two hex digits')
        parts = ['ACE_TAG_WRITE', 'ACE=%d' % ace, 'SLOT=%d' % slot, 'FORMAT=openspool']
        for key in ('MATERIAL', 'COLOR', 'MINTEMP', 'MAXTEMP', 'MAX_MM'):
            v = gcmd.get(key, None)
            if v is not None:
                parts.append('%s=%s' % (key, self._q(v).replace(' ', '')))
        brand = gcmd.get('BRAND', None)
        if brand is not None:
            parts.append('BRAND="%s"' % self._q(brand))
        self.record(ace, slot, extras)
        try:
            self.gcode.run_script_from_command(' '.join(parts))
        except Exception:
            self.pending.pop((ace, slot), None)
            raise
        gcmd.respond_info('Spool Tags: writing the tag on MMU %d slot %d through multiACE...' % (ace, slot))


def load_config(config):
    return SpoolTagsAce(config)
