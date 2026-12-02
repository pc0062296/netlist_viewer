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
        # fallback z for layers without stack entry
        unknown = [c for c in names if zinfo[c] is None]
        if unknown:
            known = [zinfo[c] for c in names if zinfo[c] is not None]
            if known:
                base = max(z[1] for z in known)
                step = max(0.05, np.median([z[1] - z[0] for z in known]))
            else:
                base, step = 0.0, 0.1
            levels = sorted(set(_fallback_level(c) for c in unknown))
            lpos = dict((lv, k) for k, lv in enumerate(levels))
            for c in unknown:
                k = lpos[_fallback_level(c)]
                zb = base + (2 * k + (1 if known else 0)) * step
                zinfo[c] = (zb, zb + step)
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
                "" if self.known_z[i] else "  (z not in stack: fallback)"))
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
