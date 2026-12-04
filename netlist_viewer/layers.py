"""Canonical layers: names, z ranges (from the structure stack or a
fallback order) and resistor classes."""

import re

import numpy as np

from .config import LayerMap

_LEVEL_RE = re.compile(r"(\d+)")


def _fallback_level(name):
    """Rough vertical order of a layer from its name when there is no
    stack: diffusion/poly < contact < M0 < V0 < M1 < V1 ..."""
    n = name.lower()
    m = _LEVEL_RE.search(n)
    k = int(m.group(1)) if m else 0
    if re.match(r"^(od|diff|active|nsub|psub|nwell|pwell|rx|aa)", n):
        return -6.0
    if re.match(r"^(po|poly|gate|pc|gt)", n):
        return -5.0
    if re.match(r"^(co|cont|ct|vd|vg|md|mg|mp)", n):
        return -3.0
    if re.match(r"^(v|via)", n):
        return 2.0 * k + 1.0
    if re.match(r"^(m|metal)", n):
        return 2.0 * k
    if n.startswith("lvl"):
        return float(k)
    return 2.0 * k + 0.5


def _layer_neighbours(netlists, lmap, wanted):
    """Canonical layers next to each wanted layer: the layers of the
    other end of its resistors (node layers) and, for a resistor with a
    layer attribute, the layers of its two nodes."""
    near = dict((c, set()) for c in wanted)
    for nl in netlists:
        if not len(nl.r_a):
            continue
        canon = [lmap(r) for r in nl.layers]
        la = nl.node_layer[nl.r_a]
        lb = nl.node_layer[nl.r_b]
        rl = nl.r_layer
        pairs = []
        for u, v in ((la, lb), (rl, la), (rl, lb)):
            m = (u >= 0) & (v >= 0) & (u != v)
            if m.any():
                pairs.append(np.stack([u[m], v[m]], axis=1))
        if not pairs:
            continue
        for u, v in np.unique(np.concatenate(pairs), axis=0):
            cu, cv = canon[u], canon[v]
            if cu == cv:
                continue
            if cu in near:
                near[cu].add(cv)
            if cv in near:
                near[cv].add(cu)
    return near


def _place_between(unknown, near, zinfo, step, src, is_via):
    """z of layers without a stack entry from the layers they connect to.
    Between the lowest and the highest of them: a via layer fills the gap
    from the top of the lower one to the bottom of the upper one, a wire
    layer gets the usual thickness in the middle of the gap.  Layers with
    known layers on both sides are placed first, round by round (a chain
    of unknown layers); a layer with a single known neighbour goes next to
    it, above or below as the name order says, only when no layer with
    two sides is left.  Returns the layers left over."""
    pending = list(unknown)
    while pending:
        snap = dict(zinfo)
        cand = {}
        for c in pending:
            zs = sorted((0.5 * (snap[m][0] + snap[m][1]), m)
                        for m in near.get(c, ()) if snap.get(m) is not None)
            if zs:
                cand[c] = zs
        two = [c for c in pending if c in cand and
               cand[c][-1][0] - cand[c][0][0] > 1e-9]
        todo = two or [c for c in pending if c in cand]
        if not todo:
            break
        for c in todo:
            zs = cand[c]
            (z0, lo), (z1, hi) = zs[0], zs[-1]
            if z1 - z0 > 1e-9:
                g0, g1 = snap[lo][1], snap[hi][0]
                if g1 - g0 < 0.1 * step:
                    mid, gap = 0.5 * (z0 + z1), 0.5 * min(step, z1 - z0)
                else:
                    mid, gap = 0.5 * (g0 + g1), g1 - g0
                h = 0.5 * (gap if is_via(c) else min(step, gap))
                zb, zt = mid - h, mid + h
                src[c] = "between %s and %s" % (lo, hi)
            else:
                zb0, zt0 = snap[lo]
                if _fallback_level(c) >= _fallback_level(lo):
                    zb, zt = zt0, zt0 + step
                    src[c] = "above %s (only connection)" % lo
                else:
                    zb, zt = zb0 - step, zb0
                    src[c] = "below %s (only connection)" % lo
            zinfo[c] = (zb, zt)
        pending = [c for c in pending if c not in todo]
    return pending


class Layers(object):
    """Canonical layer table shared by all netlists of a run.

    names[i], zb[i], zt[i] (um), is_via[i], known_z[i]
    raw_to_canon(nl) -> array: raw layer id of nl -> canonical index
    """

    def __init__(self, netlists, cfg, structure=None):
        self.lmap = LayerMap(cfg["layer_map"])
        via_re = re.compile(cfg["via_layers"])
        names = []
        seen = set()
        for nl in netlists:
            for raw in nl.layers:
                c = self.lmap(raw)
                if c not in seen:
                    seen.add(c)
                    names.append(c)
        zinfo = {}
        for c in names:
            z = structure.layer_z(c) if structure is not None else None
            zinfo[c] = z
        # layers without a stack entry: between the known layers they
        # connect to (through resistors), else a fallback order by name
        unknown = [c for c in names if zinfo[c] is None]
        self.z_src = dict((c, "structure") for c in names
                          if zinfo[c] is not None)
        known = [zinfo[c] for c in names if zinfo[c] is not None]
        if known:
            base = max(z[1] for z in known)
            step = max(0.05, np.median([z[1] - z[0] for z in known]))
        else:
            base, step = 0.0, 0.1
        if unknown and known:
            near = _layer_neighbours(netlists, self.lmap, set(unknown))
            rest = _place_between(unknown, near, zinfo, step, self.z_src,
                                  lambda c: bool(via_re.match(c)))
        else:
            rest = list(unknown)
        if rest:
            levels = sorted(set(_fallback_level(c) for c in rest))
            lpos = dict((lv, k) for k, lv in enumerate(levels))
            for c in rest:
                k = lpos[_fallback_level(c)]
                zb = base + (2 * k + (1 if known else 0)) * step
                zinfo[c] = (zb, zb + step)
                self.z_src[c] = "name order (no connection to a " \
                    "stack layer)" if known else "name order"
        order = sorted(names, key=lambda c: (zinfo[c][0], zinfo[c][1], c))
        self.names = order
        self.index = dict((c, i) for i, c in enumerate(order))
        self.zb = np.array([zinfo[c][0] for c in order], dtype=float)
        self.zt = np.array([zinfo[c][1] for c in order], dtype=float)
        self.known_z = np.array([c not in unknown for c in order], dtype=bool)
        self.is_via = np.array([bool(via_re.match(c)) for c in order],
                               dtype=bool)
        self.unknown_z = sorted(unknown)
        # via / contact layers of the structure stack, to name resistors
        # between two layers after the via layer between them
        self.stack_vias = []
        if structure is not None:
            for nm in structure.stack:
                if via_re.match(nm):
                    z = structure.layer_z(nm)
                    self.stack_vias.append((nm, z[0], z[1]))

    def via_between(self, a, b):
        """Name of the only via layer of the stack between canonical
        layers a and b (both with known z), else None."""
        if not self.stack_vias or not (self.known_z[a] and self.known_z[b]):
            return None
        lo, hi = (a, b) if self.zb[a] <= self.zb[b] else (b, a)
        z0, z1 = self.zt[lo], self.zb[hi]
        eps = 1e-6 * max(1.0, abs(z1))
        found = [nm for nm, zb, zt in self.stack_vias
                 if zb >= z0 - eps and zt <= z1 + eps]
        return found[0] if len(found) == 1 else None

    def zmid(self, i):
        return 0.5 * (self.zb[i] + self.zt[i])

    def node_z(self, nl, rc):
        """z (um) of every node of nl.  A node with a layer: the middle of
        that layer.  Without a layer: the layer of its wire resistors,
        else the middle between the lowest and the highest z of the nodes
        it connects to (repeated through chains of such nodes), else the
        median z of the netlist.  Cached on nl; nl.node_z_src counts the
        nodes per source."""
        c = getattr(nl, "_node_z", None)
        if c is not None and c[0] is self:
            return c[1]
        zm = np.append(0.5 * (self.zb + self.zt), np.nan)
        z = zm[rc.node_canon]
        n = len(z)
        miss = ~np.isfinite(z)
        cnt = {"layer": int(n - miss.sum()), "wire layer": 0,
               "neighbours": 0, "median": 0}
        if miss.any() and len(nl.r_a):
            a, b = nl.r_a, nl.r_b
            cls_layer = np.array([self.index.get(nm, -1) for nm in rc.names]
                                 + [-1], dtype=np.int64)
            wl = cls_layer[rc.cls]
            wire = (wl >= 0) & ~rc.is_via[rc.cls]
            wz = zm[wl]
            lo = np.full(n, np.inf)
            hi = np.full(n, -np.inf)
            for e in (a, b):
                m = wire & miss[e]
                np.minimum.at(lo, e[m], wz[m])
                np.maximum.at(hi, e[m], wz[m])
            got = miss & (hi >= lo)
            z[got] = 0.5 * (lo[got] + hi[got])
            miss &= ~got
            cnt["wire layer"] = int(got.sum())
            while miss.any():
                lo.fill(np.inf)
                hi.fill(-np.inf)
                fin = np.isfinite(z)
                for u, v in ((a, b), (b, a)):
                    m = miss[u] & fin[v]
                    np.minimum.at(lo, u[m], z[v[m]])
                    np.maximum.at(hi, u[m], z[v[m]])
                got = miss & (hi >= lo)
                if not got.any():
                    break
                z[got] = 0.5 * (lo[got] + hi[got])
                miss &= ~got
                cnt["neighbours"] += int(got.sum())
        if miss.any():
            fin = np.isfinite(z)
            z[miss] = float(np.median(z[fin])) if fin.any() else \
                float(np.nanmedian(zm)) if np.isfinite(zm).any() else 0.0
            cnt["median"] = int(miss.sum())
        nl._node_z = (self, z)
        nl.node_z_src = cnt
        return z

    def raw_to_canon(self, nl):
        return np.array([self.index[self.lmap(r)] for r in nl.layers] + [-1],
                        dtype=np.int64)

    def node_canon(self, nl):
        """Canonical layer index per node (-1 unknown)."""
        m = self.raw_to_canon(nl)
        return m[nl.node_layer]          # -1 maps to the last entry (-1)

    def lines(self):
        out = ["%-24s %9s %9s  %s" % ("layer", "z_bot", "z_top", "kind")]
        for i, c in enumerate(self.names):
            out.append("%-24s %9.4f %9.4f  %s%s" % (
                c, self.zb[i], self.zt[i],
                "via" if self.is_via[i] else "wire",
                "" if self.known_z[i] else "  (not in the stack: z %s)" %
                self.z_src.get(c, "")))
        return out


class ResClasses(object):
    """Resistor classes of one netlist: a layer name ('M1') for resistors
    on one layer or with a layer attribute, 'M1-M2' for resistors between
    two layers, '?' when unknown.

    cls[e] class index per resistor, names[k], is_via[k]
    length[e] wire length in um (nan unknown, 0 for vias)
    """

    def __init__(self, nl, layers):
        ncanon = layers.node_canon(nl)
        rmap = layers.raw_to_canon(nl)
        la = ncanon[nl.r_a] if len(nl.r_a) else np.zeros(0, np.int64)
        lb = ncanon[nl.r_b] if len(nl.r_b) else np.zeros(0, np.int64)
        rl = rmap[nl.r_layer] if len(nl.r_layer) else np.zeros(0, np.int64)
        names = []
        index = {}
        is_via = []
        cls = np.zeros(len(nl.r_val), dtype=np.int64)
        key_cache = {}
        for e in range(len(nl.r_val)):
            k = (int(rl[e]), int(la[e]), int(lb[e]))
            ci = key_cache.get(k)
            if ci is None:
                r, a, b = k
                if r >= 0:
                    nm = layers.names[r]
                    via = bool(layers.is_via[r]) or (a >= 0 and b >= 0 and
                                                     a != b)
                elif a >= 0 and b >= 0 and a != b:
                    lo, hi = (a, b) if a < b else (b, a)
                    nm = layers.via_between(lo, hi) or \
                        (layers.names[lo] + "-" + layers.names[hi])
                    via = True
                elif a >= 0 or b >= 0:
                    x = a if a >= 0 else b
                    nm = layers.names[x]
                    via = bool(layers.is_via[x])
                else:
                    nm = "?"
                    via = False
                ci = index.get(nm)
                if ci is None:
                    ci = len(names)
                    names.append(nm)
                    index[nm] = ci
                    is_via.append(via)
                key_cache[k] = ci
            cls[e] = ci
        self.names = names
        self.index = index
        self.is_via = np.array(is_via, dtype=bool)
        self.cls = cls
        dx = nl.node_x[nl.r_b] - nl.node_x[nl.r_a] if len(cls) else \
            np.zeros(0)
        dy = nl.node_y[nl.r_b] - nl.node_y[nl.r_a] if len(cls) else \
            np.zeros(0)
        length = np.hypot(dx, dy)
        if len(cls):
            length[self.is_via[cls]] = 0.0
        self.length = length
        self.node_canon = ncanon
        self.cap_la = rmap[nl.c_la] if len(nl.c_la) else np.zeros(0, np.int64)
        self.cap_lb = rmap[nl.c_lb] if len(nl.c_lb) else np.zeros(0, np.int64)
        # capacitor layers: attribute first, node layer otherwise
        if len(nl.c_a):
            self.cap_la = np.where(self.cap_la >= 0, self.cap_la,
                                   ncanon[nl.c_a])
            nb = np.where(nl.c_b >= 0, nl.c_b, 0)
            lb_node = np.where(nl.c_b >= 0, ncanon[nb], -1)
            self.cap_lb = np.where(self.cap_lb >= 0, self.cap_lb, lb_node)
        self._medians = None

    def medians(self, nl, mask=None, min_len=1e-4):
        """Per class median of R/L (wires, ohm/um) or R (vias, ohm) over
        the resistors selected by mask (signal nets: wide power rails
        would make every signal wire look narrow)."""
        if self._medians is None:
            med = np.full(len(self.names), np.nan)
            sel = np.ones(len(self.cls), bool) if mask is None else mask
            for k in range(len(self.names)):
                m = (self.cls == k) & sel
                if not m.any():
                    m = self.cls == k
                if self.is_via[k]:
                    v = nl.r_val[m]
                else:
                    L = self.length[m]
                    ok = np.isfinite(L) & (L > min_len)
                    v = nl.r_val[m][ok] / L[ok]
                v = v[v > 0]
                if len(v):
                    med[k] = float(np.median(v))
            self._medians = med
        return self._medians
