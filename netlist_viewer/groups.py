"""Layer groups of the statistics and the colours of the page.

  layer_merge   merged layer = [member layers]   (a1, a2, a3 -> a)
  cap_groups    group = ['SIDE <-> SIDE', ...]   (layer pairs of capacitors)
  layer_colors  name = '#rrggbb'                 (layers, merged layers,
                                                  cap groups)
  net_colors    net = '#rrggbb'

Every name pattern is a regular expression matched against the whole
name, case-insensitive; a plain name matches just that name.  A layer
belongs to the first merged layer that matches it, a layer pair to the
first cap group that matches it.  A side of a cap group matches a layer by
its own name or by its merged name; GND is the side of ground capacitors.
A layer with the name of a merged layer belongs to it even when none of
its patterns matches.

The page applies the same rules (viewer_app_js.txt: grpResolve) and can
change them; the scale command takes them from the What-if export or from
the settings.

Layer pairs of capacitor sides are coded as own * (L + 2) + other with L
the number of layers: own = the side's layer (L: unknown), other = the
layer at the other end (L: unknown, L + 1: ground).
"""

import re
from collections import OrderedDict

GND = "GND"
UNKNOWN = "?"
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


class GroupError(Exception):
    pass


def as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [str(v)]


def name_rx(pattern):
    """Compiled pattern for whole names, case-insensitive ((?i) at the
    start is accepted and dropped, the page does the same)."""
    p = str(pattern).strip()
    if p.lower().startswith("(?i)"):
        p = p[4:]
    try:
        return re.compile(p, re.I)
    except re.error as e:
        raise GroupError("bad regular expression %r: %s" % (pattern, e))


def name_match(rx, name):
    return rx.fullmatch(str(name)) is not None


def pair_sides(entry):
    """'A <-> B' -> ('A', 'B')."""
    text = str(entry)
    if "<->" not in text:
        raise GroupError("%r: a cap group entry is 'SIDE <-> SIDE', e.g. "
                         "'a_poly|b_poly <-> nsd|psd'" % text)
    a, b = text.split("<->", 1)
    a, b = a.strip(), b.strip()
    if not a or not b:
        raise GroupError("%r: both sides of <-> need a layer pattern" % text)
    return a, b


def colour_for(table, name):
    """Colour of a name from a name -> '#rrggbb' table: a key equal to the
    name (case-insensitive) first, else the first key whose pattern
    matches the whole name."""
    low = str(name).lower()
    for k, v in table.items():
        if str(k).lower() == low:
            return v
    for k, v in table.items():
        try:
            if name_match(name_rx(k), name):
                return v
        except GroupError:
            continue
    return None


def check(cfg):
    """Errors of the four tables (empty list when fine)."""
    errs = []
    for key in ("layer_merge", "cap_groups"):
        for name, val in cfg[key].items():
            ents = as_list(val)
            if not ents:
                errs.append("%s %s: an empty list" % (key, name))
            for e in ents:
                try:
                    if key == "cap_groups":
                        for side in pair_sides(e):
                            name_rx(side)
                    else:
                        name_rx(e)
                except GroupError as ex:
                    errs.append("%s %s: %s" % (key, name, ex))
            if not isinstance(val, (list, tuple, str)):
                errs.append("%s %s must be a list of text, got %r" % (
                    key, name, val))
    for key in ("layer_colors", "net_colors"):
        for name, val in cfg[key].items():
            if not (isinstance(val, str) and _HEX.match(val.strip())):
                errs.append("%s %s: a colour is '#rrggbb', got %r" % (
                    key, name, val))
            try:
                name_rx(name)
            except GroupError as ex:
                errs.append("%s: %s" % (key, ex))
    return errs


def swap_pair(label):
    """'A <-> B' -> 'B <-> A' (other text unchanged)."""
    a, sep, b = label.partition(" <-> ")
    return b + sep + a if sep else label


def cc_factor(cc, label):
    """Ccoupling factor of a coupling group from the table cc (lower
    case keys); a pair 'A <-> B' also as 'B <-> A'."""
    k = label.lower()
    if k in cc:
        return cc[k]
    return cc.get(swap_pair(k), 1.0)


class Grouping(object):
    """The merged layers and the cap groups for a list of layer names."""

    def __init__(self, names, merge=None, cap_groups=None):
        self.names = [str(n) for n in names]
        self.L = len(self.names)
        self.disp = list(self.names)
        self.members = OrderedDict()
        self.unused = []                 # (table, name, pattern)
        rules = []
        for m, pats in (merge or {}).items():
            rules.append((str(m), [(p, name_rx(p)) for p in as_list(pats)]))
        hit = set()
        taken = [False] * self.L
        for i, nm in enumerate(self.names):
            for m, pl in rules:
                found = None
                for p, rx in pl:
                    if name_match(rx, nm):
                        found = p
                        break
                if found is not None:
                    hit.add((m, found))
                    self.disp[i] = m
                    taken[i] = True
                    break
        # a layer with the name of a merged layer belongs to it, also when
        # no pattern takes it (else two different things share one name)
        rname = OrderedDict()
        for m, _ in rules:
            rname.setdefault(m.lower(), m)
        for i, nm in enumerate(self.names):
            if not taken[i] and nm.lower() in rname:
                self.disp[i] = rname[nm.lower()]
                taken[i] = True
        for i, nm in enumerate(self.names):
            if taken[i]:
                self.members.setdefault(self.disp[i], []).append(nm)
        # a merged layer named like a layer of another merged layer: one
        # name for two things (the What-if factor of that name would apply
        # to both)
        for i, nm in enumerate(self.names):
            if nm.lower() in rname and self.disp[i].lower() != nm.lower():
                raise GroupError(
                    "merged layer %s has the name of the layer %s, which "
                    "belongs to the merged layer %s: rename the merged "
                    "layer" % (rname[nm.lower()], nm, self.disp[i]))
        for m, pl in rules:
            for p, _ in pl:
                if (m, p) not in hit:
                    self.unused.append(("layer_merge", m, p))
        self.groups = []
        for g, ents in (cap_groups or {}).items():
            sides = []
            for e in as_list(ents):
                a, b = pair_sides(e)
                sides.append((e, name_rx(a), name_rx(b)))
            self.groups.append((str(g), sides))

    @classmethod
    def from_cfg(cls, names, cfg):
        return cls(names, cfg.get("layer_merge"), cfg.get("cap_groups"))

    # ---- names ----------------------------------------------------------
    def disp_name(self, li):
        return self.disp[li] if 0 <= li < self.L else UNKNOWN

    def code(self, own, oth):
        """Pair code; own / oth: layer index, -1 unknown, oth -2 ground."""
        o = own if own >= 0 else self.L
        t = oth if oth >= 0 else (self.L + 1 if oth == -2 else self.L)
        return o * (self.L + 2) + t

    def decode(self, code):
        """Pair code -> (own, oth) with -1 unknown, -2 ground."""
        o, t = divmod(int(code), self.L + 2)
        own = o if o < self.L else -1
        oth = t if t < self.L else (-2 if t == self.L + 1 else -1)
        return own, oth

    def pair_name(self, code):
        own, oth = self.decode(code)
        b = GND if oth == -2 else self.disp_name(oth)
        return "%s <-> %s" % (self.disp_name(own), b)

    def _side(self, rx, li):
        if li == -2:
            return name_match(rx, GND)
        if li < 0:
            return name_match(rx, UNKNOWN)
        return name_match(rx, self.names[li]) or \
            name_match(rx, self.disp[li])

    def pair_groups(self, own, oth):
        """Names of every cap group matching the pair (first one wins)."""
        out = []
        for g, sides in self.groups:
            for _, ra, rb in sides:
                if (self._side(ra, own) and self._side(rb, oth)) or \
                        (self._side(rb, own) and self._side(ra, oth)):
                    out.append(g)
                    break
        return out

    # ---- keys of the statistics (the page: dispOf, pairKey, pairLabel,
    # splitPair) ---------------------------------------------------------
    def disp_of(self, name):
        """Merged name of a layer or resistor class name (else itself)."""
        i = self._index(name)
        return name if i is None else self.disp[i]

    def _dpos(self):
        if not hasattr(self, "_dp"):
            dp = {}
            for k in self.disp + [UNKNOWN]:
                if k not in dp:
                    dp[k] = len(dp)
            self._dp = dp
        return self._dp

    def pair_key(self, code):
        """'A <-> B' with merged names, the lower layer first, GND last."""
        own, oth = self.decode(code)
        a = self.disp_name(own)
        b = GND if oth == -2 else self.disp_name(oth)
        dp = self._dpos()
        pa = 1e9 if a == GND else dp[a]
        pb = 1e9 if b == GND else dp[b]
        return "%s <-> %s" % ((a, b) if pa <= pb else (b, a))

    def pair_group(self, code):
        """First cap group of a pair code, or None (cached)."""
        if not hasattr(self, "_pg"):
            self._pg = {}
        code = int(code)
        if code not in self._pg:
            own, oth = self.decode(code)
            g = self.pair_groups(own, oth)
            self._pg[code] = g[0] if g else None
        return self._pg[code]

    def pair_label(self, code):
        """The cap group of a pair code, else its pair key."""
        return self.pair_group(code) or self.pair_key(code)

    def split_pair(self, code, v, acc):
        """v of a pair code onto merged layers: ground, unknown and
        same-layer pairs whole to the own layer, else half to each."""
        own, oth = self.decode(code)
        a = self.disp_name(own)
        if oth < 0:
            acc[a] = acc.get(a, 0.0) + v
            return
        b = self.disp_name(oth)
        if a == b:
            acc[a] = acc.get(a, 0.0) + v
            return
        acc[a] = acc.get(a, 0.0) + 0.5 * v
        acc[b] = acc.get(b, 0.0) + 0.5 * v

    # ---- What-if factors -------------------------------------------------
    def r_factor(self, name, sc):
        """Resistance factor of a resistor class (a layer name)."""
        f = sc["r"].get(name.lower(), 1.0)
        i = self._index(name)
        if i is not None and self.disp[i].lower() != self.names[i].lower():
            f *= sc["r"].get(self.disp[i].lower(), 1.0)
        return f * sc["all_r"]

    def _index(self, name):
        if not hasattr(self, "_idx"):
            self._idx = dict((n.lower(), i) for i, n in enumerate(self.names))
        return self._idx.get(name.lower())

    def _lc(self, li, sc, key="c"):
        t = sc.get(key) or {}
        if li < 0:
            return t.get(UNKNOWN, 1.0)
        f = t.get(self.names[li].lower(), 1.0)
        if self.disp[li].lower() != self.names[li].lower():
            f *= t.get(self.disp[li].lower(), 1.0)
        return f

    def c_factor(self, own, oth, sc):
        """Capacitance factor of a layer pair (the What-if rules):

          Ctotal of the layers (c): own layer for ground and unknown
            other ends, else the mean of both layers
          x the cap group of the pair (g)
          x ground: Cground of the own layer (cg) x all_cg
            else:   Ccoupling of the coupling group (cc, by pair_label:
                    the cap group, else 'A <-> B') x all_cc
          x all_c"""
        if oth == -2 or oth == -1:
            f = self._lc(own, sc)
        else:
            f = 0.5 * (self._lc(own, sc) + self._lc(oth, sc))
        g = self.pair_groups(own, oth)
        if g:
            f *= sc.get("g", {}).get(g[0].lower(), 1.0)
        if oth == -2:
            f *= self._lc(own, sc, "cg") * sc.get("all_cg", 1.0)
        else:
            cc = sc.get("cc")
            if cc:
                f *= cc_factor(cc, self.pair_label(self.code(own, oth)))
            f *= sc.get("all_cc", 1.0)
        return f * sc["all_c"]

    def code_factors(self, codes, sc):
        """c_factor for an array of pair codes."""
        cache = {}
        out = []
        for c in codes:
            c = int(c)
            if c not in cache:
                own, oth = self.decode(c)
                cache[c] = self.c_factor(own, oth, sc)
            out.append(cache[c])
        return out

    # ---- debug ------------------------------------------------------------
    def debug_lines(self, present_codes=None, colours=None):
        """Lines for layers_debug.txt."""
        out = ["LAYER GROUPS (statistics, What-if, Sensitivity; the page can "
               "change them)", "-" * 70]
        if not self.members and not self.groups:
            out.append("no layer_merge and no cap_groups in the settings")
        for m, mem in self.members.items():
            out.append("merged layer %-12s = %s" % (m, ", ".join(mem)))
        for t, m, p in self.unused:
            out.append("CHECK: %s %s: pattern %r matches no layer" % (t, m, p))
        if self.groups:
            seen = {}
            overlap = []
            for code in sorted(present_codes or []):
                own, oth = self.decode(code)
                gs = self.pair_groups(own, oth)
                key = tuple(sorted((self.disp_name(own), GND if oth == -2
                                    else self.disp_name(oth))))
                if gs and key not in seen:
                    seen[key] = gs[0]
                    if len(gs) > 1:
                        overlap.append("%s <-> %s: %s" % (key[0], key[1],
                                                         ", ".join(gs)))
            for g, sides in self.groups:
                pairs = sorted("%s <-> %s" % k for k, v in seen.items()
                               if v == g)
                out.append("cap group %-12s %s" % (
                    g, "; ".join(e for e, _, _ in sides)))
                out.append("    layer pairs: %s" % (
                    ", ".join(pairs) if pairs else
                    "none in this netlist" if present_codes is not None
                    else "-"))
            for o in overlap:
                out.append("CHECK: layer pair in more than one cap group, the "
                           "first wins: %s" % o)
        if colours:
            out.append("colours: " + ", ".join(
                "%s %s" % kv for kv in colours.items()))
        return out
