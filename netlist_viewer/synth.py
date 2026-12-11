"""Synthetic test data: a small cell with a driver, a routed output net
with loads, neighbours, power rails, a narrow wire piece, a single via
and a loop, written as SPICE + .pos, SPF and a structure file.

Variant 'b' is an edited layout (neck widened, the neighbour moved away,
M1 resistance +10 %) for the version diff.
"""

import math
import os
import re

# layer: (z_bottom, z_top, sheet ohm/sq, ground cap fF/um, lvl id)
STACK = [
    ("OD", 0.00, 0.05, 50.0, 0.00, 1),
    ("PO", 0.05, 0.10, 8.0, 0.06, 2),
    ("CO", 0.10, 0.20, 0.0, 0.00, 3),
    ("M1", 0.20, 0.30, 0.25, 0.08, 4),
    ("VIA1", 0.30, 0.40, 0.0, 0.00, 5),
    ("M2", 0.40, 0.52, 0.20, 0.07, 6),
    ("VIA2", 0.52, 0.64, 0.0, 0.00, 7),
    ("M3", 0.64, 0.80, 0.12, 0.06, 8),
    ("VIA3", 0.80, 0.92, 0.0, 0.00, 9),
    ("M4", 0.92, 1.10, 0.08, 0.05, 10),
]
LAY = dict((s[0], s) for s in STACK)
VIA_R = {"CO": 40.0, "VIA1": 18.0, "VIA2": 12.0, "VIA3": 8.0}
CUT = {"CO": ("PO", "M1"), "VIA1": ("M1", "M2"), "VIA2": ("M2", "M3"),
       "VIA3": ("M3", "M4")}
STRUCT_ID = {"OD": 11, "PO": 12, "CO": 13, "M1": 21, "VIA1": 22, "M2": 31,
             "VIA2": 32, "M3": 41, "VIA3": 42, "M4": 51}
DIEL = ("M1", "M4")     # the background dielectric spans these layers


class Builder(object):
    def __init__(self, variant, seg=0.25, loads=3):
        self.variant = variant
        self.seg = seg
        self.nodes = {}       # name -> (net, x, y, layer)
        self.cnt = {}
        self.res = []         # (net, n1, n2, R, layer)
        self.caps = []        # (n1, n2 or '0', C, l1, l2)
        self.pieces = []      # (net, layer, x1, y1, x2, y2, w, n1, n2)
        self.shapes = []      # (layer, kind, data, tag)
        self.insts = []       # (name, model, {term: node})
        self.pins = {}        # node -> (inst, term)
        self.ports = {}       # net -> node
        self.loads = loads

    def node(self, net, x, y, layer):
        key = (net, round(x, 6), round(y, 6), layer)
        nm = self.nodes.get(key)
        if nm is None:
            k = self.cnt.get(net, 0) + 1
            self.cnt[net] = k
            nm = "%s#%d" % (net, k)
            self.nodes[key] = nm
            self._info = getattr(self, "_info", {})
            self._info[nm] = (net, x, y, layer)
        return nm

    def info(self, nm):
        return self._info[nm]

    def wire(self, net, layer, x1, y1, x2, y2, w, rmul=1.0):
        """Straight wire split at a global grid of pitch seg (as an
        extractor fractures parallel wires at the same places, so that
        facing nodes line up)."""
        L = math.hypot(x2 - x1, y2 - y1)
        rs = LAY[layer][3]
        horiz = abs(x2 - x1) >= abs(y2 - y1)
        a0, a1 = (x1, x2) if horiz else (y1, y2)
        lo, hi = min(a0, a1), max(a0, a1)
        cuts = [k * self.seg for k in range(int(math.ceil(lo / self.seg)),
                                            int(math.floor(hi / self.seg)) + 1)
                if lo + 1e-6 < k * self.seg < hi - 1e-6]
        ts = [0.0] + [(c - a0) / (a1 - a0) for c in cuts] + [1.0] \
            if a1 != a0 else [0.0, 1.0]
        ts.sort()
        prev = self.node(net, x1, y1, layer)
        for k in range(1, len(ts)):
            xa = x1 + (x2 - x1) * ts[k]
            ya = y1 + (y2 - y1) * ts[k]
            cur = self.node(net, xa, ya, layer)
            r = rs * (L * (ts[k] - ts[k - 1])) / w * rmul
            self.res.append((net, prev, cur, r, layer))
            px, py = self.info(prev)[1:3]
            self.pieces.append((net, layer, px, py, xa, ya, w, prev, cur))
            prev = cur
        if abs(x2 - x1) > abs(y2 - y1):
            self.shapes.append((layer, "rect", (min(x1, x2), y1 - w / 2,
                                                max(x1, x2), y1 + w / 2),
                                ("net", net)))
        else:
            self.shapes.append((layer, "rect", (x1 - w / 2, min(y1, y2),
                                                x1 + w / 2, max(y1, y2)),
                                ("net", net)))

    def via(self, net, cut, x, y, ncut=1, dx=0.0):
        lo, hi = CUT[cut]
        a = self.node(net, x, y, lo)
        b = self.node(net, x, y, hi)
        for k in range(ncut):
            ox = x + (k - (ncut - 1) / 2.0) * 0.06 if ncut > 1 else x
            if ncut > 1:
                # each cut between its own sub nodes: a loop through the
                # parallel cuts
                a2 = self.node(net, ox, y, lo)
                b2 = self.node(net, ox, y, hi)
                if a2 != a:
                    self.res.append((net, a, a2, 0.05, lo))
                if b2 != b:
                    self.res.append((net, b, b2, 0.05, hi))
                self.res.append((net, a2, b2, VIA_R[cut], cut))
            else:
                self.res.append((net, a, b, VIA_R[cut], cut))
            self.shapes.append((cut, "box", (ox - 0.02, y - 0.02,
                                             LAY[cut][1], ox + 0.02,
                                             y + 0.02, LAY[cut][2]),
                                ("node", net, a)))
        return a, b

    def device(self, name, model, d, g, s, x, y):
        """Transistor at (x, y): terminal nodes on PO (gate) and OD."""
        nodes = {}
        for term, net, lay, ox in (("d", d, "OD", -0.1), ("g", g, "PO", 0.0),
                                   ("s", s, "OD", 0.1)):
            nm = "%s#%s" % (name, term)
            self._info = getattr(self, "_info", {})
            self._info[nm] = (net, x + ox, y, lay)
            self.nodes[("pin", name, term)] = nm
            nodes[term] = nm
            self.pins[nm] = (name, term)
        nodes["b"] = s
        self.insts.append((name, model, nodes))
        self.shapes.append(("OD", "rect", (x - 0.15, y - 0.1, x + 0.15,
                                           y + 0.1), None))
        self.shapes.append(("PO", "poly", [(x - 0.01, y - 0.15),
                                           (x + 0.01, y - 0.15),
                                           (x + 0.01, y + 0.15),
                                           (x - 0.01, y + 0.15)],
                            ("net", g)))
        # the channel under the gate
        self.shapes.append(("OD", "box", (x - 0.01, y - 0.1, LAY["OD"][1],
                                          x + 0.01, y + 0.1, LAY["OD"][2]),
                            ("device", name)))
        return nodes

    def fill(self, layers=("M2", "M3"), pitch=0.6, size=0.2, gap=0.1):
        """Floating dummy fill in the empty places of the routing layers
        (simpleFloat squares, every fifth one an L shape, complexFloat)."""
        rects = [(sh[0], sh[2]) for sh in self.shapes if sh[1] == "rect"]
        if not rects:
            return
        x0 = min(r[1][0] for r in rects)
        y0 = min(r[1][1] for r in rects)
        x1 = max(r[1][2] for r in rects)
        y1 = max(r[1][3] for r in rects)
        k = 0
        for lay in layers:
            mine = [r[1] for r in rects if r[0] == lay]
            nx = int((x1 - x0) / pitch)
            ny = int((y1 - y0) / pitch)
            for i in range(nx):
                for j in range(ny):
                    a = x0 + pitch * (i + 0.5) - size / 2
                    c = y0 + pitch * (j + 0.5) - size / 2
                    bb = (a - gap, c - gap, a + size + gap, c + size + gap)
                    if any(r[0] < bb[2] and r[2] > bb[0] and
                           r[1] < bb[3] and r[3] > bb[1] for r in mine):
                        continue
                    k += 1
                    if k % 5 == 0:
                        h = size / 2
                        self.shapes.append((lay, "poly", [
                            (a, c), (a + size, c), (a + size, c + h),
                            (a + h, c + h), (a + h, c + size),
                            (a, c + size)], ("float", "complexFloat")))
                    else:
                        self.shapes.append((lay, "rect", (
                            a, c, a + size, c + size),
                            ("float", "simpleFloat")))

    def attach(self, pin, net, layer, x, y, r):
        """Connect a device pin node to a routing node."""
        nm = self.node(net, x, y, layer)
        self.res.append((net, pin, nm, r, "CO" if layer == "M1" else layer))
        return nm


def build(variant="a", loads=3, seg=0.25, gate_caps=False):
    b = Builder(variant, seg, loads)
    W1, W2, W3 = 0.05, 0.05, 0.08
    neck_w = 0.018 if variant == "a" else W2
    m1mul = 1.0 if variant == "a" else 1.1
    agg_y = 1.12 if variant == "a" else 1.25
    xend = 2.5 + 2.4 * loads
    # ---- devices -------------------------------------------------------
    pd = b.device("XMP0", "pch", "ZN", "I", "VDD", 0.6, 1.8)
    nd = b.device("XMN0", "nch", "ZN", "I", "VSS", 0.6, 0.2)
    loads_xy = [2.5 + 2.4 * k for k in range(loads)]
    gates = []
    for k, x in enumerate(loads_xy):
        p = b.device("XMP%d" % (k + 1), "pch", "Z%d" % k, "ZN", "VDD", x, 1.8)
        n = b.device("XMN%d" % (k + 1), "nch", "Z%d" % k, "ZN", "VSS", x, 0.2)
        gates.append((x, p, n))
    ad = b.device("XMPA", "pch", "A1", "IA", "VDD", 0.9, 2.3)
    an = b.device("XMNA", "nch", "A1", "IA", "VSS", 0.9, -0.3)
    # ---- ZN: drains -> M1 vertical -> VIA1 -> M2 trunk -> loads ---------
    b.attach(pd["d"], "ZN", "M1", 0.5, 1.8, 30.0)
    b.attach(nd["d"], "ZN", "M1", 0.5, 0.2, 30.0)
    b.wire("ZN", "M1", 0.5, 0.2, 0.5, 1.0, W1, m1mul)
    b.wire("ZN", "M1", 0.5, 1.0, 0.5, 1.8, W1, m1mul)
    b.via("ZN", "VIA1", 0.5, 1.0, ncut=2)
    xs = [0.5] + loads_xy
    for k in range(len(xs) - 1):
        xa, xb = xs[k], xs[k + 1]
        if k == 0:
            xm = (xa + xb) / 2.0
            b.wire("ZN", "M2", xa, 1.0, xm, 1.0, W2)
            b.wire("ZN", "M2", xm, 1.0, xm + 0.25, 1.0, neck_w)
            b.wire("ZN", "M2", xm + 0.25, 1.0, xb, 1.0, W2)
        else:
            b.wire("ZN", "M2", xa, 1.0, xb, 1.0, W2)
    for k, (x, p, n) in enumerate(gates):
        # M2 -> VIA1 -> M1 down to the gates (poly contact at y = 1.0)
        b.via("ZN", "VIA1", x, 1.0, ncut=1 if k == 0 else 2)
        b.wire("ZN", "M1", x, 1.0, x - 0.2, 1.0, W1, m1mul)
        b.via("ZN", "CO", x - 0.2, 1.0)
        b.wire("ZN", "PO", x - 0.2, 1.0, x, 1.0, 0.04)
        b.wire("ZN", "PO", x, 1.0, x, 1.65, 0.02)
        b.wire("ZN", "PO", x, 1.0, x, 0.35, 0.02)
        b.res.append(("ZN", b.node("ZN", x, 1.65, "PO"), p["g"], 5.0, "PO"))
        b.res.append(("ZN", b.node("ZN", x, 0.35, "PO"), n["g"], 5.0, "PO"))
    # M3 strap over the trunk (loop) and the port
    x0, x1 = loads_xy[0], loads_xy[-1]
    b.via("ZN", "VIA2", x0, 1.0)
    b.via("ZN", "VIA2", x1, 1.0)
    b.wire("ZN", "M3", x0, 1.0, x1, 1.0, W3)
    b.wire("ZN", "M3", x1, 1.0, xend + 0.6, 1.0, W3)
    b.ports["ZN"] = b.node("ZN", xend + 0.6, 1.0, "M3")
    # ---- input net I: port -> M1 -> CO -> poly gates -------------------
    b.wire("I", "M1", -0.4, 1.0, 0.3, 1.0, W1)
    b.via("I", "CO", 0.3, 1.0)
    b.wire("I", "PO", 0.3, 1.0, 0.6, 1.0, 0.04)
    b.wire("I", "PO", 0.6, 1.0, 0.6, 1.65, 0.02)
    b.wire("I", "PO", 0.6, 1.0, 0.6, 0.35, 0.02)
    b.res.append(("I", b.node("I", 0.6, 1.65, "PO"), pd["g"], 5.0, "PO"))
    b.res.append(("I", b.node("I", 0.6, 0.35, "PO"), nd["g"], 5.0, "PO"))
    b.ports["I"] = b.node("I", -0.4, 1.0, "M1")
    # ---- aggressor A1 parallel to the ZN trunk on M2 -------------------
    b.attach(ad["d"], "A1", "M1", 1.0, 2.3, 30.0)
    b.attach(an["d"], "A1", "M1", 1.0, -0.3, 30.0)
    b.wire("A1", "M1", 1.0, -0.3, 1.0, agg_y, W1)
    b.wire("A1", "M1", 1.0, agg_y, 1.0, 2.3, W1)
    b.via("A1", "VIA1", 1.0, agg_y)
    b.wire("A1", "M2", 1.0, agg_y, xend - 1.0, agg_y, W2)
    b.ports["A1"] = b.node("A1", xend - 1.0, agg_y, "M2")
    b.wire("IA", "M1", 0.7, -0.6, 0.9, -0.6, W1)
    b.res.append(("IA", b.node("IA", 0.9, -0.6, "M1"), an["g"], 20.0, "CO"))
    b.res.append(("IA", b.node("IA", 0.7, -0.6, "M1"), ad["g"], 60.0, "CO"))
    b.ports["IA"] = b.node("IA", 0.7, -0.6, "M1")
    # ---- outputs of the loads (short stubs to ports) -------------------
    for k, (x, p, n) in enumerate(gates):
        net = "Z%d" % k
        b.attach(p["d"], net, "M1", x + 0.3, 1.8, 30.0)
        b.attach(n["d"], net, "M1", x + 0.3, 0.2, 30.0)
        b.wire(net, "M1", x + 0.3, 0.2, x + 0.3, 1.8, W1)
        b.ports[net] = b.node(net, x + 0.3, 1.8, "M1")
    # ---- power rails ---------------------------------------------------
    for net, y, devs in (("VDD", 2.0, "p"), ("VSS", 0.0, "n")):
        xs_att = []
        for inst, model, nodes in b.insts:
            if (model == "pch") == (devs == "p"):
                xs_att.append((b.info(nodes["s"])[1], nodes["s"]))
        pts = sorted(set([-0.4, xend + 0.6] + [x for x, _ in xs_att]))
        for xa, xb in zip(pts[:-1], pts[1:]):
            b.wire(net, "M1", xa, y, xb, y, 0.12)
        for x, pin in xs_att:
            b.attach(pin, net, "M1", x, y, 25.0)
        b.ports[net] = b.node(net, -0.4, y, "M1")
    b.fill()
    extract_caps(b)
    if gate_caps:
        # gate overlap: gate poly to the drain and source diffusion
        for inst, model, nodes in b.insts:
            for t in ("d", "s"):
                b.caps.append((nodes["g"], nodes[t], 0.04e-15, "PO", "OD"))
    return b


def extract_caps(b, area=False):
    """Ground capacitance per piece, sidewall coupling of parallel pieces
    on one layer, crossings on adjacent layers and (area) overlap of
    parallel pieces on different layers."""
    for (net, lay, xa, ya, xb, yb, w, n1, n2) in b.pieces:
        L = math.hypot(xb - xa, yb - ya)
        cg = LAY[lay][4] * L * 1e-15
        if cg > 0:
            b.caps.append((n1, "0", cg / 2, lay, None))
            b.caps.append((n2, "0", cg / 2, lay, None))
    P = b.pieces
    cell = 0.5
    grid = {}
    for i, pc in enumerate(P):
        x0, x1 = min(pc[2], pc[4]), max(pc[2], pc[4])
        y0, y1 = min(pc[3], pc[5]), max(pc[3], pc[5])
        for gx in range(int(math.floor(x0 / cell)), int(math.floor(x1 / cell)) + 1):
            for gy in range(int(math.floor(y0 / cell)), int(math.floor(y1 / cell)) + 1):
                grid.setdefault((gx, gy), []).append(i)
    done = set()
    for (gx, gy), members in grid.items():
        cand = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                cand += grid.get((gx + dx, gy + dy), [])
        cand = sorted(set(cand))
        for i in members:
            ni, li, xa, ya, xb, yb, wi = P[i][:7]
            for j in cand:
                if j <= i or (i, j) in done:
                    continue
                nj, lj, xc, yc, xd, yd, wj = P[j][:7]
                if ni == nj:
                    continue
                done.add((i, j))
                if li == lj:
                    cc = _parallel(xa, ya, xb, yb, xc, yc, xd, yd, wi, wj)
                    if cc > 0:
                        # the nodes of both pieces nearest to the middle of
                        # their overlap: the capacitor joins facing points
                        if abs(ya - yb) < 1e-9:
                            m = 0.5 * (max(min(xa, xb), min(xc, xd)) +
                                       min(max(xa, xb), max(xc, xd)))
                            pt = (m, ya, m, yc)
                        else:
                            m = 0.5 * (max(min(ya, yb), min(yc, yd)) +
                                       min(max(ya, yb), max(yc, yd)))
                            pt = (xa, m, xc, m)
                        b.caps.append((_near(P[i], pt[0], pt[1]),
                                       _near(P[j], pt[2], pt[3]),
                                       cc * 1e-15, li, lj))
                elif abs(LAY[li][1] - LAY[lj][1]) < 0.5 and \
                        LAY[li][3] > 0 and LAY[lj][3] > 0 and \
                        LAY[lj][0] != "OD":
                    cc = _cross(xa, ya, xb, yb, xc, yc, xd, yd)
                    if cc > 0:
                        # crossing point of the horizontal and vertical piece
                        if abs(ya - yb) < 1e-9:
                            cx_, cy_ = xc, ya
                        else:
                            cx_, cy_ = xa, yc
                        b.caps.append((_near(P[i], cx_, cy_),
                                       _near(P[j], cx_, cy_),
                                       cc * 1e-15, li, lj))
                if area and li != lj and LAY[li][3] > 0 and LAY[lj][3] > 0:
                    cc = _overlap(P[i], P[j])
                    if cc > 0:
                        if abs(ya - yb) < 1e-9:
                            m = 0.5 * (max(min(xa, xb), min(xc, xd)) +
                                       min(max(xa, xb), max(xc, xd)))
                            pa, pb = (m, ya), (m, yc)
                        else:
                            m = 0.5 * (max(min(ya, yb), min(yc, yd)) +
                                       min(max(ya, yb), max(yc, yd)))
                            pa, pb = (xa, m), (xc, m)
                        b.caps.append((_near(P[i], pa[0], pa[1]),
                                       _near(P[j], pb[0], pb[1]),
                                       cc * 1e-15, li, lj))


def _overlap(pi, pj):
    """Area coupling (fF) of two parallel pieces on different layers whose
    footprints overlap; falls with the vertical gap."""
    li, xa, ya, xb, yb, wi = pi[1], pi[2], pi[3], pi[4], pi[5], pi[6]
    lj, xc, yc, xd, yd, wj = pj[1], pj[2], pj[3], pj[4], pj[5], pj[6]
    if abs(ya - yb) < 1e-9 and abs(yc - yd) < 1e-9:
        off = abs(ya - yc)
        ov = min(max(xa, xb), max(xc, xd)) - max(min(xa, xb), min(xc, xd))
    elif abs(xa - xb) < 1e-9 and abs(xc - xd) < 1e-9:
        off = abs(xa - xc)
        ov = min(max(ya, yb), max(yc, yd)) - max(min(ya, yb), min(yc, yd))
    else:
        return 0.0
    if ov <= 0 or off >= 0.5 * (wi + wj):
        return 0.0
    lo, hi = (LAY[li], LAY[lj]) if LAY[li][1] < LAY[lj][1] else \
        (LAY[lj], LAY[li])
    gap = max(hi[1] - lo[2], 0.05)
    return 0.004 * ov * min(wi, wj) / 0.05 / gap


def build_bus(seg=0.25):
    """Coupling demo: six parallel M2 signals (S2 / S3 close, a VSS shield
    between S4 and S5), M1 risers and M3 drops crossing the bus, two M4
    nets over S1 and S4, VDD / VSS M3 straps across, drivers on the left,
    two receivers per signal."""
    b = Builder("bus", seg, 0)
    W1, W2, W3, W4 = 0.05, 0.05, 0.07, 0.08
    L = 9.0
    ys = [1.00, 1.13, 1.26, 1.35, 1.48, 1.74]
    y_sh = 1.61
    ytop, ybot = 2.4, 0.35          # P / N device rows
    yvdd, yvss = 2.7, 0.05
    rx_bot, rx_top = 0.6, 2.15      # receiver connection rows
    xs_vdd, xs_vss = 5.0, 7.0       # M3 power straps
    for k, yk in enumerate(ys):
        net = "S%d" % k
        inp = "I%d" % k
        xd = 0.4 + 0.45 * k
        pd = b.device("XMPD%d" % k, "pch", net, inp, "VDD", xd, ytop)
        nd = b.device("XMND%d" % k, "nch", net, inp, "VSS", xd, ybot)
        xr = xd - 0.1
        b.wire(net, "M1", xr, ybot, xr, yk, W1)
        b.wire(net, "M1", xr, yk, xr, ytop, W1)
        b.attach(pd["d"], net, "M1", xr, ytop, 30.0)
        b.attach(nd["d"], net, "M1", xr, ybot, 30.0)
        b.via(net, "VIA1", xr, yk)
        b.wire(net, "M2", xr, yk, L, yk, W2)
        # gate poly between the P and N device, input port at its bottom
        b.wire(inp, "PO", xd, ybot + 0.15, xd, ytop - 0.15, 0.02)
        b.res.append((inp, b.node(inp, xd, ytop - 0.15, "PO"), pd["g"], 5.0,
                      "PO"))
        b.res.append((inp, b.node(inp, xd, ybot + 0.15, "PO"), nd["g"], 5.0,
                      "PO"))
        b.ports[inp] = b.node(inp, xd, ybot + 0.15, "PO")
        # two receivers: bottom row (N) and top row (P), M3 drops
        for side, x, yrow, model, dev_y in (
                ("a", 3.25 + 0.5 * k, rx_bot, "nch", ybot),
                ("b", 6.25 + 0.5 * k, rx_top, "pch", ytop)):
            out = "O%d%s" % (k, side)
            dev = b.device("XMR%d%s" % (k, side), model, out, net,
                           "VSS" if model == "nch" else "VDD", x, dev_y)
            b.via(net, "VIA2", x, yk)
            b.wire(net, "M3", x, yk, x, yrow, W3)
            b.via(net, "VIA2", x, yrow)
            b.via(net, "VIA1", x, yrow)
            b.attach(dev["g"], net, "M1", x, yrow, 40.0)
            yo = 0.2 if model == "nch" else 2.55
            b.attach(dev["d"], out, "M1", x - 0.1, yo, 30.0)
            b.wire(out, "M1", x - 0.1, yo, x - 0.35, yo, W1)
            b.ports[out] = b.node(out, x - 0.35, yo, "M1")
    # VSS shield track between S4 and S5, tied to the VSS strap
    b.wire("VSS", "M2", 1.0, y_sh, L, y_sh, W2)
    b.via("VSS", "VIA2", xs_vss, y_sh)
    # M4 nets over S1 and S4: port on the left, receiver on the right
    for k, (net, yk, x0, x1) in enumerate((("X0", ys[1], 2.0, 6.0),
                                           ("X1", ys[4], 3.0, 8.0))):
        xe = 9.5 + 0.5 * k
        b.wire(net, "M4", x0, yk, xe, yk, W4)
        b.ports[net] = b.node(net, x0, yk, "M4")
        for cut in ("VIA3", "VIA2", "VIA1"):
            b.via(net, cut, xe, yk)
        b.wire(net, "M1", xe, yk, xe, rx_bot, W1)
        dev = b.device("XMRX%d" % k, "nch", "OX%d" % k, net, "VSS", xe, ybot)
        b.attach(dev["g"], net, "M1", xe, rx_bot, 40.0)
        b.attach(dev["d"], "OX%d" % k, "M1", xe - 0.1, 0.2, 30.0)
        b.wire("OX%d" % k, "M1", xe - 0.1, 0.2, xe - 0.35, 0.2, W1)
        b.ports["OX%d" % k] = b.node("OX%d" % k, xe - 0.35, 0.2, "M1")
    # M3 power straps across the bus
    b.wire("VDD", "M3", xs_vdd, rx_bot, xs_vdd, yvdd, W3)
    b.wire("VSS", "M3", xs_vss, yvss, xs_vss, y_sh, W3)
    b.wire("VSS", "M3", xs_vss, y_sh, xs_vss, rx_top, W3)
    for net, x, y in (("VDD", xs_vdd, yvdd), ("VSS", xs_vss, yvss)):
        b.via(net, "VIA2", x, y)
        b.via(net, "VIA1", x, y)
    # rails, split at the device sources and the straps
    xend = 10.6
    for net, y, devs, extra in (("VDD", yvdd, "p", [xs_vdd]),
                                ("VSS", yvss, "n", [xs_vss])):
        xs_att = []
        for inst, model, nodes in b.insts:
            if (model == "pch") == (devs == "p"):
                xs_att.append((b.info(nodes["s"])[1], nodes["s"]))
        pts = sorted(set([-0.4, xend] + extra + [x for x, _ in xs_att]))
        for xa, xb in zip(pts[:-1], pts[1:]):
            b.wire(net, "M1", xa, y, xb, y, 0.12)
        for x, pin in xs_att:
            b.attach(pin, net, "M1", x, y, 25.0)
        b.ports[net] = b.node(net, -0.4, y, "M1")
    b.fill()
    extract_caps(b, area=True)
    return b


def _near(piece, x, y):
    """End node of a piece nearest to (x, y)."""
    xa, ya, xb, yb = piece[2:6]
    da = (xa - x) ** 2 + (ya - y) ** 2
    db = (xb - x) ** 2 + (yb - y) ** 2
    return piece[7] if da <= db else piece[8]


def _parallel(xa, ya, xb, yb, xc, yc, xd, yd, wi, wj):
    """Sidewall coupling of two parallel pieces (fF)."""
    if abs(ya - yb) < 1e-9 and abs(yc - yd) < 1e-9:
        s = abs(ya - yc) - (wi + wj) / 2
        ov = min(max(xa, xb), max(xc, xd)) - max(min(xa, xb), min(xc, xd))
    elif abs(xa - xb) < 1e-9 and abs(xc - xd) < 1e-9:
        s = abs(xa - xc) - (wi + wj) / 2
        ov = min(max(ya, yb), max(yc, yd)) - max(min(ya, yb), min(yc, yd))
    else:
        return 0.0
    if ov <= 0 or s <= 0.005 or s > 0.4:
        return 0.0
    return 0.012 * ov / s


def _cross(xa, ya, xb, yb, xc, yc, xd, yd):
    """Crossing of a horizontal and a vertical piece on adjacent layers."""
    h1 = abs(ya - yb) < 1e-9
    h2 = abs(yc - yd) < 1e-9
    if h1 == h2:
        return 0.0
    if not h1:
        xa, ya, xb, yb, xc, yc, xd, yd = xc, yc, xd, yd, xa, ya, xb, yb
    if min(xa, xb) <= xc <= max(xa, xb) and min(yc, yd) <= ya <= max(yc, yd):
        return 0.01
    return 0.0


def write(b, outdir, name="cell", struct_unit=0.001):
    if not os.path.isdir(outdir):
        os.makedirs(outdir)
    lvl = dict((s[0], s[5]) for s in STACK)
    nets = []
    for nm, info in sorted(b._info.items()):
        if info[0] not in nets:
            nets.append(info[0])
    ports = sorted(b.ports)
    by_net = dict((n, []) for n in nets)
    for nm, info in b._info.items():
        by_net[info[0]].append(nm)
    res_by_net = dict((n, []) for n in nets)
    for r in b.res:
        res_by_net[r[0]].append(r)
    cap_by_net = dict((n, []) for n in nets)
    for c in b.caps:
        cap_by_net[b.info(c[0])[0]].append(c)
    # ---- SPF -------------------------------------------------------------
    p = os.path.join(outdir, name + ".spf")
    with open(p, "w") as f:
        f.write("*|DSPF 1.3\n*|DESIGN \"%s\"\n*|DELIMITER #\n"
                "*|GROUND_NET 0\n" % name)
        f.write("*LAYER_MAP\n")
        for s in STACK:
            f.write("*%d %s\n" % (s[5], s[0]))
        f.write("\n.SUBCKT %s %s\n" % (name, " ".join(ports)))
        rk = ck = 0
        for net in nets:
            ctot = sum(c[2] for c in cap_by_net[net])
            f.write("\n*|NET %s %.6g\n" % (net, ctot))
            for nm in sorted(by_net[net]):
                _, x, y, lay = b.info(nm)
                if nm in b.pins:
                    inst, term = b.pins[nm]
                    f.write("*|I (%s %s %s B 0 %.4f %.4f) // $lvl=%d\n" % (
                        nm, inst, term, x, y, lvl[lay]))
                elif b.ports.get(net) == nm:
                    f.write("*|P (%s B 0 %.4f %.4f) // $lvl=%d\n" % (
                        net, x, y, lvl[lay]))
                else:
                    f.write("*|S (%s %.4f %.4f) // $lvl=%d\n" % (
                        nm, x, y, lvl[lay]))
            for (_, n1, n2, r, lay) in res_by_net[net]:
                rk += 1
                f.write("R%d %s %s %.6g $lvl=%d\n" % (
                    rk, _spf(b, n1), _spf(b, n2), r, lvl[lay]))
            for (n1, n2, c, l1, l2) in cap_by_net[net]:
                ck += 1
                if n2 == "0":
                    f.write("C%d %s 0 %.6g $lvl1=%d\n" % (
                        ck, _spf(b, n1), c, lvl[l1]))
                else:
                    f.write("C%d %s %s %.6g $lvl1=%d $lvl2=%d\n" % (
                        ck, _spf(b, n1), _spf(b, n2), c, lvl[l1], lvl[l2]))
        f.write("\n* Instance Section\n")
        for inst, model, nodes in b.insts:
            f.write("%s %s %s %s %s %s\n" % (
                inst, nodes["d"], nodes["g"], nodes["s"],
                _spf(b, nodes["b"]), model))
        f.write(".ENDS\n")
    # ---- SPICE + .pos ----------------------------------------------------
    p = os.path.join(outdir, name + ".sp")

    def sp(nm):
        if nm == "0" or nm not in b._info:
            return nm
        net = b.info(nm)[0]
        if nm in b.pins:
            return "%s&%s_%s" % (net, b.pins[nm][0], b.pins[nm][1])
        if b.ports.get(net) == nm:
            return net
        return nm.replace("#", "&")
    with open(p, "w") as f:
        f.write("* synthetic %s\n.SUBCKT %s %s\n" % (name, name,
                                                     " ".join(ports)))
        rk = ck = 0
        for net in nets:
            for (_, n1, n2, r, lay) in res_by_net[net]:
                rk += 1
                f.write("R%d %s %s %.6g $lvl=%s\n" % (rk, sp(n1), sp(n2), r,
                                                      lay))
        for net in nets:
            for (n1, n2, c, l1, l2) in cap_by_net[net]:
                ck += 1
                if n2 == "0":
                    f.write("C%d %s 0 %.6g $lvl1=%s\n" % (ck, sp(n1), c, l1))
                else:
                    f.write("C%d %s %s %.6g $lvl1=%s $lvl2=%s\n" % (
                        ck, sp(n1), sp(n2), c, l1, l2))
        for inst, model, nodes in b.insts:
            f.write("%s %s %s %s %s %s L=0.02u\n" % (
                inst, sp(nodes["d"]), sp(nodes["g"]), sp(nodes["s"]),
                nodes["b"], model))
        f.write(".ENDS\n")
    with open(os.path.join(outdir, name + ".pos"), "w") as f:
        for nm, (net, x, y, lay) in sorted(b._info.items()):
            f.write("N %s %.4f %.4f %s\n" % (sp(nm), x, y, lay))
    # ---- structure file --------------------------------------------------
    s = 1.0 / struct_unit
    with open(os.path.join(outdir, name + ".struct"), "w") as f:
        f.write("; synthetic structure file\n")
        f.write("; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...\n")
        # top down: z boundaries and the layers in each slab (layers with
        # the same z in one slab)
        slabs = []
        for st in reversed(STACK):
            if slabs and slabs[-1][0] == st[2] and slabs[-1][1] == st[1]:
                slabs[-1][2].insert(0, st[0])
            else:
                slabs.append([st[2], st[1], [st[0]]])
        for top, _, nms in slabs:
            f.write("; z=%g\n;  %s\n" % (top, ", ".join(nms)))
        f.write("; z=0\n;\n")
        f.write("; LAYERS (FROM THE TECHNOLOGY FILE)...\n")
        for st in STACK:
            kind = "layer" if st[0] not in VIA_R else "viaLayer"
            f.write("%s %s thickness=%g ID=%d color=auto\n" % (
                kind, st[0], st[2] - st[1], STRUCT_ID[st[0]]))
        f.write(";*************** BODY ******************\n")
        # untagged shapes first, then one header per tag
        groups = []
        by_tag = {}
        for shp in b.shapes:
            g = by_tag.get(shp[3])
            if g is None:
                g = by_tag[shp[3]] = []
                groups.append((shp[3], g))
            g.append(shp)
        groups.sort(key=lambda t: t[0] is not None)
        body = []
        for tag, g in groups:
            if tag is not None:
                if tag[0] == "net":
                    body.append(("net %s" % tag[1], None))
                elif tag[0] == "node":
                    body.append(("node %s %s" % (tag[1], sp(tag[2])), None))
                elif tag[0] == "device":
                    body.append(("deviceRegion ; %s" % tag[1], None))
                else:
                    body.append((tag[1], None))
            body.extend((None, shp) for shp in g)
            if tag is None:
                # background dielectric: skipped by the reader
                body.append(("dielectricLayer IMD1 ; 3.9", None))
                body.append(("(-1000 -1000 0 9000 9000 %g\n"
                             "-1000 -1000 %g 9000 9000 %g)\n" % (
                                 LAY[DIEL[0]][1], LAY[DIEL[0]][1],
                                 LAY[DIEL[1]][2]), None))
        for head, shp in body:
            if head is not None:
                f.write(head + "\n")
                continue
            lay, kind, data = shp[:3]
            lid = STRUCT_ID[lay]
            if kind == "rect":
                f.write("(setLayer %d\n%d %d %d %d)\n\n" % (
                    lid, round(data[0] * s), round(data[1] * s),
                    round(data[2] * s), round(data[3] * s)))
            elif kind == "box":
                f.write("(setLayer %d\n%d %d %g %d %d %g)\n\n" % (
                    lid, round(data[0] * s), round(data[1] * s), data[2],
                    round(data[3] * s), round(data[4] * s), data[5]))
            else:
                z0, z1 = LAY[lay][1], LAY[lay][2]
                pts = "\n".join("%d %d" % (round(x * s), round(y * s))
                                for x, y in data)
                f.write("(setLayer %d\npoly %g %g\n(%s))\n\n" % (
                    lid, z0, z1, pts))
        f.write("RCchecksum 0000 %d\n" % len(b.shapes))
    with open(os.path.join(outdir, name + "_cfg.toml"), "w") as f:
        f.write("# settings for the synthetic cell (only non-defaults)\n"
                "struct_xy_scale = %g\n" % struct_unit)


def _spf(b, nm):
    if nm == "0" or nm not in b._info:
        return nm
    net = b.info(nm)[0]
    if b.ports.get(net) == nm:
        return net
    return nm


DEMO_README = """\
Demo inputs (netlist_viewer synth --kind demo): an inverter chain (I ->
ZN) with the cases of the layer and structure handling.

demo.sp / demo.pos       SPICE netlist and node positions
demo.struct              structure file
demo_zmap.txt            z rules for netlist layers missing from the stack
demo.toml                settings for -c (struct_layer_z = plotLayer)
demo_own.toml            the same with struct_layer_z = own

What to look at:
- layers_debug.txt
    NETLIST LAYERS: V1X (not in the stack, placed between M1 and M2 by
    its neighbours), V2_x (z map rule '^V2_ M2 M3': between M2 and M3),
    NSUB is a ground layer
    STACK Z CHECK: M3 MISMATCH (layer line 0.66 .. 0.8, ; z= 0.64 ..
    0.8), M4 '; z= only', M5 'layer line only', 'bad' one number
    STRUCTURE LAYER IDS: M1_dr drawn as M1 by its plotLayer (its own z
    0.21 .. 0.29 is used only with demo_own.toml), OD_dr drawn as OD by
    its capLayer, junk: plotLayer=77 does not exist (WARNING)
- the 3D view
    edges on (demo.toml: view_edges = true), x / y / z scale 1
    click a shape, a wire or a node: it is coloured with thick edges;
    shift + click adds; a click on empty space clears
    hover the M1 shapes of net A1: 'structure layer M1_dr (id 91), drawn
    as M1 by its plotLayer' (with demo_own.toml: 'at its own z')
    Show: nodes; hover the node ZN&5: a second node ZN&dup is at the same
    point ('same point')
    nodes Z1&4 .. Z1&6 have no layer in demo.pos: their z comes from
    their wires
    Signal path: I -> ZN (show), device regions panel
    Nets: ZN; its aggressors do not include VSUB: the capacitors to
    VSUB&1 (layer NSUB, below the ground plane) are ground capacitors
"""


def make_demo(outdir):
    """Inputs that use the layer and structure features: z on layer
    lines (one differs from the '; z=' stack), groundplane and NSUB,
    plotLayer / capLayer layers (one with its own z), a missing
    plotLayer, netlist layers missing from the stack (one by its
    neighbours, one by a z map rule), nodes without a layer, two nodes at
    the same point and capacitors to the substrate."""
    b = build("a")
    write(b, outdir, "demo")
    for ext in (".spf", "_cfg.toml"):
        os.remove(os.path.join(outdir, "demo" + ext))
    sp = os.path.join(outdir, "demo.sp")
    pos = os.path.join(outdir, "demo.pos")
    st = os.path.join(outdir, "demo.struct")
    _demo_struct(b, st)
    _demo_netlist(sp, pos)
    files = [sp, pos, st]
    for name, text in (
            ("demo_zmap.txt",
             "# netlist layer   z from\n"
             "^V2_             M2 M3     # between stack layers M2 and "
             "M3\n"),
            ("demo.toml",
             "# settings of the demo (used with -c, after "
             "config/config.toml)\n"
             "struct_xy_scale = 0.001     # structure file in nm\n"
             "view_edges = true           # the 3D view opens with edge "
             "lines\n"),
            ("demo_own.toml",
             "# as demo.toml, and structure layers with plotLayer at "
             "their own z\n"
             "struct_xy_scale = 0.001\n"
             "view_edges = true\n"
             "struct_layer_z = \"own\"\n"),
            ("README.txt", DEMO_README)):
        p = os.path.join(outdir, name)
        with open(p, "w") as f:
            f.write(text)
        files.append(p)
    return files


def _demo_struct(b, path):
    with open(path) as f:
        text = f.read()
    # ground plane and substrate below OD
    text = text.replace("; z=0\n;\n", "; z=0 --- groundplane ----\n"
                        "; NSUB\n; z=-0.0001\n;\n")
    lines = []
    for s in STACK:
        nm, zb, zt = s[0], s[1], s[2]
        kind = "layer" if nm not in VIA_R else "viaLayer"
        if nm == "M4":
            z = ""                                  # '; z=' only
        elif nm == "M3":
            z = " %g %g" % (zb + 0.02, zt)          # MISMATCH
        else:
            z = " %g %g" % (zb, zt)
        lines.append("%s %s%s thickness=%g ID=%d color=auto" % (
            kind, nm, z, zt - zb, STRUCT_ID[nm]))
    lines += ["layer NSUB -0.0001 0 ID=5",
              "layer M1_dr 0.21 0.29 ID=91 capLayer=21 plotLayer=21",
              "layer OD_dr ID=92 capLayer=11",
              "layer junk ID=93 plotLayer=77",
              "layer M5 1.2 1.4 ID=61",
              "layer bad 0.5 ID=95"]
    a = text.index("; LAYERS (FROM THE TECHNOLOGY FILE)...\n")
    a += len("; LAYERS (FROM THE TECHNOLOGY FILE)...\n")
    z = text.index(";*************** BODY")
    text = text[:a] + "\n".join(lines) + "\n" + text[z:]
    # body: substrate box, a shape of a layer without z, M1 of net A1 on
    # M1_dr, the first OD shapes on OD_dr
    xs = [v[1] for v in b._info.values()]
    ys = [v[2] for v in b._info.values()]
    box = (round((min(xs) - 0.5) * 1000), round((min(ys) - 0.5) * 1000),
           round((max(xs) + 0.5) * 1000), round((max(ys) + 0.5) * 1000))
    head = ";*************** BODY ******************\n"
    text = text.replace(head, head + "(setLayer 5\n%d %d %d %d)\n\n"
                        "(setLayer 93\n0 0 200 200)\n\n" % box)
    out, tag, n_od = [], None, 0
    for line in text.split("\n"):
        w = line.split()
        if w and w[0].lower() in ("net", "node", "deviceregion",
                                  "simplefloat", "complexfloat"):
            tag = " ".join(w[:2])
        if line == "(setLayer 21" and tag == "net A1":
            line = "(setLayer 91"
        elif line == "(setLayer 11" and tag is None and n_od < 4:
            line = "(setLayer 92"
            n_od += 1
        out.append(line)
    with open(path, "w") as f:
        f.write("\n".join(out))


def _demo_netlist(sp, pos):
    with open(pos) as f:
        plines = f.read().split("\n")
    at = {}
    for k, line in enumerate(plines):
        t = line.split()
        if len(t) >= 5:
            at[t[1]] = (t[2], t[3], t[4])
        # nodes without a layer: their z comes from their wires
        if len(t) >= 5 and t[1] in ("Z1&4", "Z1&5", "Z1&6"):
            plines[k] = " ".join(t[:4])
    x, y, lay = at["ZN&5"]
    plines.insert(0, "N ZN&dup %s %s %s" % (x, y, lay))
    plines.insert(0, "N VSUB&1 %s %s NSUB" % (x, y))
    with open(pos, "w") as f:
        f.write("\n".join(plines))
    with open(sp) as f:
        slines = f.read().split("\n")
    for k, line in enumerate(slines):
        t = line.split()
        if len(t) < 5 or not t[0].upper().startswith("R"):
            continue
        if t[1].startswith("A1&") and t[4] == "$lvl=VIA1":
            slines[k] = line.replace("$lvl=VIA1", "$lvl=V1X")
        elif t[1].startswith("ZN&") and t[4] == "$lvl=VIA2":
            slines[k] = line.replace("$lvl=VIA2", "$lvl=V2_x")
    end = slines.index(".ENDS")
    slines[end:end] = [
        "* a second node at the same point as ZN&5",
        "Rdup ZN&5 ZN&dup 0.5 $lvl=%s" % lay,
        "* capacitors to the substrate (NSUB, below the ground plane)",
        "Cg1 ZN&5 VSUB&1 3e-16", "Cg2 ZN&6 VSUB&1 2e-16"]
    with open(sp, "w") as f:
        f.write("\n".join(slines))


GROUPS_README = """\
Demo inputs (netlist_viewer synth --kind groups): the synthetic cell with
layer names that call for merged layers and cap groups.

groups.spf / groups.sp + groups.pos / groups.struct
groups.toml              settings for -c: layer_merge, cap_groups,
                         layer_colors, net_colors, process_sigma

Layers: nsd / psd (N / P diffusion), a_poly (gates of the loads, net ZN)
and b_poly (gates of the inverter, net I), a1 / a2 / a3 (metals).  The
gate poly overlaps the drain and source diffusion (0.04 fF each).

groups.toml:
  [layer_merge]   a = a1, a2, a3        poly = a_poly, b_poly
  [cap_groups]    cf = a_poly|b_poly <-> nsd|psd   (gate overlap)
                  gate_gnd = poly <-> GND           (a merged name)
                  up = a <-> a                     (metal to metal)

What to look at:
- Groups tab: the merged layers, the layer pairs of every group, the
  check messages; change a rule and every page follows
- Net report: pies by layer / layer pair (form: two rings)
- Coupling: rows 'layer pair / cap group'
- What-if: rows a and poly (merged), cf / gate_gnd / up (groups) in %
- Sensitivity: bars per merged layer and cap group, all nets
- 3D view: colour by 'layer colours', net colours on
- layers_debug.txt: LAYER GROUPS
"""
GROUPS_TOML = """\
# settings of the groups demo (netlist_viewer synth --kind groups)
struct_xy_scale = 0.001

[layer_merge]
a = ['a\\d+']                 # a1, a2, a3
poly = ['(a|b)_poly']

[cap_groups]
cf = ['a_poly|b_poly <-> nsd|psd']
gate_gnd = ['poly <-> GND']
up = ['a <-> a']

[layer_colors]
a = '#6a4ce2'
cf = '#ec4647'

[net_colors]
ZN = '#00b894'
'Z\\d' = '#f2a600'

[process_sigma]
a = { r = 0.08 }
cf = { c = 0.1 }
"""
# groups demo: layer -> (lvl id, structure id); same z as the original
GROUPS_STACK = [("nsd", "OD", 1, 11), ("psd", "OD", 11, 14),
                ("a_poly", "PO", 2, 12), ("b_poly", "PO", 12, 15),
                ("CO", "CO", 3, 13), ("a1", "M1", 4, 21),
                ("VIA1", "VIA1", 5, 22), ("a2", "M2", 6, 31),
                ("VIA2", "VIA2", 7, 32), ("a3", "M3", 8, 41),
                ("VIA3", "VIA3", 9, 42), ("M4", "M4", 10, 51)]


def make_groups(outdir):
    """The cell with the layers of GROUPS_STACK: PO split into a_poly (net
    ZN) and b_poly (net I), OD into nsd / psd by the device, M1..M3 named
    a1..a3; gate overlap capacitors poly -> diffusion."""
    _write_groups(_groups_builder(), outdir, "groups")
    os.remove(os.path.join(outdir, "groups_cfg.toml"))
    with open(os.path.join(outdir, "groups.toml"), "w") as f:
        f.write(GROUPS_TOML)
    with open(os.path.join(outdir, "README.txt"), "w") as f:
        f.write(GROUPS_README)
    return [os.path.join(outdir, "groups.%s" % e)
            for e in ("sp", "spf", "struct", "toml")]


def _groups_builder(seg=0.25):
    b = build("a", gate_caps=True, seg=seg)
    model = dict((inst, m) for inst, m, _ in b.insts)
    metal = {"M1": "a1", "M2": "a2", "M3": "a3"}

    def new(lay, node):
        if lay == "PO":
            return "b_poly" if b.info(node)[0] == "I" else "a_poly"
        if lay == "OD":
            dev = b.pins.get(node, ("?",))[0]
            return "psd" if model.get(dev) == "pch" else "nsd"
        return metal.get(lay, lay)
    for nm, (net, x, y, lay) in list(b._info.items()):
        b._info[nm] = (net, x, y, new(lay, nm))
    b.res = [(net, n1, n2, r, new(lay, n1 if n1 in b.pins else n2))
             for net, n1, n2, r, lay in b.res]
    b.caps = [(n1, n2, c, new(l1, n1), new(l2, n2) if l2 else l2)
              for n1, n2, c, l1, l2 in b.caps]
    shapes = []
    for i, (lay, kind, data, tag) in enumerate(b.shapes):
        if lay == "PO":
            lay = "b_poly" if tag and tag[1] == "I" else "a_poly"
        elif lay == "OD":
            dev = tag[1] if tag and tag[0] == "device" else \
                b.shapes[i + 2][3][1]
            lay = "psd" if model.get(dev) == "pch" else "nsd"
        else:
            lay = metal.get(lay, lay)
        shapes.append((lay, kind, data, tag))
    b.shapes = shapes
    return b


def _write_groups(b, outdir, name):
    global STACK, LAY, STRUCT_ID, DIEL
    old = (STACK, LAY, STRUCT_ID, DIEL)
    try:
        STACK = [(nm,) + LAY[src][1:5] + (lvl,)
                 for nm, src, lvl, _ in GROUPS_STACK]
        LAY = dict((st[0], st) for st in STACK)
        STRUCT_ID = dict((nm, sid) for nm, _, _, sid in GROUPS_STACK)
        DIEL = ("a1", "M4")
        write(b, outdir, name)
    finally:
        STACK, LAY, STRUCT_ID, DIEL = old


# ---- simulation demo ---------------------------------------------------
SIM_README = """\
Demo inputs (netlist_viewer synth --kind sim): the groups cell with two
testbenches for the simulation flow, run by the stand-in simulator
fakesim (netlist_viewer fakesim; no SPICE needed).

cell.sp + cell.pos + cell.cap   netlist, positions, structure (found next
                                to the netlist)
cell.toml                       settings: merged layers, cap groups
tb_rise.sp                      deck: measures tpd_zn_rise, tpd_a1_rise
tb_fall.sp                      deck: measure tpd_zn_fall; fails once on
                                purpose (the retry)
sim.toml                        simulation file: local runner, decks,
                                commands, measures, Elmore arcs, verify
sim_lsf.toml                    the same with bsub (queue, time limit)
whatif_up.yaml                  a scaling simulated as a whole (verify)
tb_path.sp                      deck: input port I to ZN in one measure
                                (fakesim path=; with and without the
                                Miller effect of the coupling)
sim_pair.toml                   net pair knob: the I - ZN gate / drain
                                coupling, and each side alone
ab/                             two netlists (A, B) with rise / fall
                                decks of the same file name and one
                                settings file with the [sim] table
                                (ab/README.txt)

Run:
  netlist_viewer analyze cell.sp -c cell.toml --sim sim.toml -o out
  netlist_viewer analyze cell.sp -c cell.toml --sim sim_pair.toml -o out2

What to look at:
- header: Delay model (Elmore / simulation vs Elmore / simulation only)
- Simulation tab: R by layer, Ctotal by layer, Ccoupling by coupling
  group, ...: simulated next to Elmore; 'simulated as a whole' with the
  sum of the parts; the what-if file; the jobs
- What-if tab: 'Simulated measures' follows the % inputs
- Groups tab: a new merged layer or cap group shows up in the
  Simulation tab at once (sums of the simulated layers / pairs)
- out/sim_knobs.csv, sim_verify.csv, sim_jobs.csv; the job folders in
  nlv_sim/cell/ (deck, run.sh, sim.log, .mt0, result.json)
- out2: Simulation tab, card 'Net pairs': the I - ZN coupling scaled
  (both nets see it), only I, only ZN (to ground), and pair - sum of the
  sides (with the Miller effect, measure tpd_i_zn: about the sum of the
  sides again; without it, tpd_i_zn_nomiller: about 0); the Elmore
  change split into the I arc and the ZN arc; out2/sim_pairs.csv

fakesim: the 50 % time of the step response of the net's RC network
(driver resistance rdrv, every capacitor to ground) plus t0, so its
sensitivities differ from the Elmore ones like a real simulation.
path= adds the 50 % times of several nets (the device between them is
t0); mf=2 counts the coupling to signal nets twice (both ends move).
"""
SIM_DECKS = {
    "tb_rise.sp": """\
* rise testbench (fakesim deck: .meas ... fakesim net= arc= sink=)
.include 'cell.sp'
.meas tran tpd_zn_rise fakesim net=ZN arc=rise sink=XMN3:g rdrv=300 t0=8p
.meas tran tpd_a1_rise fakesim net=A1 arc=rise rdrv=500 t0=6p
.end
""",
    "tb_path.sp": """\
* input port I to the output: one measure over both nets (fakesim path=)
.include 'cell.sp'
.meas tran tpd_i_zn fakesim path=I:in:XMP0:g,ZN:rise:XMN3:g rdrv=300
+ t0=8p mf=2
.meas tran tpd_i_zn_nomiller fakesim path=I:in:XMP0:g,ZN:rise:XMN3:g
+ rdrv=300 t0=8p mf=1
.end
""",
    "tb_fall.sp": """\
* fall testbench (fakesim deck); fails once on purpose (retry)
.include 'cell.sp'
.option fakesim_fail_once
.meas tran tpd_zn_fall fakesim net=ZN arc=fall sink=XMN3:g rdrv=200
+ t0=7p
.end
"""}
SIM_TOML = """\
# netlist_viewer simulation file (analyze --sim sim.toml)
runner = "%(runner)s"%(queue)s
time_limit = 2                 # minutes per job
retries = 2
jobs = 4                       # local: jobs at once
work = "nlv_sim"
factors = [0.8, 1.25]
knobs = ["r_layers", "c_pairs", "groups", "all"]
verify = ["whatif_up.yaml"]

[[deck]]
file = "tb_rise.sp"
commands = '''
%(cmd)s {deck}
'''
measures = ["tpd_zn_rise", "tpd_a1_rise"]

[[deck]]
file = "tb_fall.sp"
commands = '''
echo fall testbench
%(cmd)s {deck}
'''
measures = ["tpd_zn_fall"]

[[measure]]
name = "tpd_zn_rise"
arcs = ["ZN:rise:XMN3:g"]

[[measure]]
name = "tpd_a1_rise"
arcs = ["A1:rise"]

[[measure]]
name = "tpd_zn_fall"
arcs = ["ZN:fall:XMN3:g"]
"""
SIM_PAIR_TOML = """\
# netlist_viewer simulation file: the coupling of two nets (analyze --sim)
runner = "local"
time_limit = 2
jobs = 4
work = "nlv_sim_pair"
factors = [0.8, 1.25]
knobs = []                     # only the net pair below

[[deck]]
file = "tb_path.sp"
commands = '''
%(cmd)s {deck}
'''
measures = ["tpd_i_zn", "tpd_i_zn_nomiller"]

[[measure]]
name = "tpd_i_zn"              # input port I -> ZN: the I arc to the P
arcs = ["I:in:XMP0:g", "ZN:rise:XMN3:g"]  # gate + the ZN arc

[[measure]]
name = "tpd_i_zn_nomiller"
arcs = ["I:in:XMP0:g", "ZN:rise:XMN3:g"]

[[pair]]
name = "I-ZN gate"             # the gate / drain coupling of XMP0, XMN0
nets = ["I", "ZN"]             # net A, net B
layers = ["poly", "nsd|psd"]   # the layer on I's end, on ZN's end
sides = true                   # also only I / only ZN (to ground)
"""
SIM_WHATIF = """\
# simulated as a whole (verify): R of the metals +20%, C of group up +30%
r:
  a: 1.2
g:
  up: 1.3
"""


def fakesim_command():
    """The shell command that runs fakesim with this interpreter."""
    import shlex
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return "PYTHONPATH=%s %s -m netlist_viewer fakesim" % (
        shlex.quote(root), shlex.quote(sys.executable))


AB_DECK = """\
* netlist %(nl)s, ZN %(tr)s: I %(itr)s, the %(dev)s transistor drives ZN
* (fakesim deck; the real one: hspice invd1.sp -> invd1.mt0)
.include '../invd1.sp'
.meas tran tpd fakesim path=I:in:%(gate)s,ZN:%(tr)s:port:ZN rdrv=%(rdrv)s
+ t0=%(t0)s mf=2
.end
"""
AB_SIM = """\

# ======================================================================
# Simulations: analyze -c invd1.toml runs them.  Two netlists, A and B;
# each has a rise and a fall deck that include it: the decks of a
# netlist are the ones that include it.  Both decks measure tpd, so the
# measures are rise:tpd and fall:tpd (deck name:measure).
# ======================================================================
[sim]
runner = "local"
jobs = 4
work = "nlv_sim"
factors = [0.9, 1.1]
knobs = ["r_layers", "c_pairs", "groups", "all"]
%(decks)s
# ZN rise: I to the P gates (the slowest), then ZN from the P drain to
# the ZN port; ZN fall: the N gates and the N drain
[[sim.measure]]
name = "rise:tpd"
arcs = ["I:in:pmos", "ZN:rise:port:ZN"]

[[sim.measure]]
name = "fall:tpd"
arcs = ["I:in:nmos", "ZN:fall:port:ZN"]
"""
AB_DECK_ENTRY = """
[[sim.deck]]
name = "%(tr)s"
file = "%(nl)s/%(tr)s/invd1.sp"
commands = '''
%(cmd)s invd1.sp
'''
measures = ["tpd"]
"""
AB_README = """\
Two netlists of one cell, A and B (B: every capacitor x 1.2), each with
a rise and a fall deck (A/rise/invd1.sp ...: fakesim decks; the real
ones run hspice invd1.sp and give invd1.mt0).  One settings file,
invd1.toml: the settings and the [sim] table.

  netlist_viewer analyze A/invd1.sp -c invd1.toml -o outA
  netlist_viewer analyze B/invd1.sp -c invd1.toml -o outB
  netlist_viewer compare A/invd1.sp B/invd1.sp -c invd1.toml \\
      --name A,B -o outAB

Each analyze takes the decks that include its netlist; the job folders
are nlv_sim/invd1/ (A) and nlv_sim/invd1_<hash>/ (B: the same name in
another folder).  compare (and diff) simulate both netlists, each with
its own decks (jobs already run come from the cache): the Simulation
tab has a Netlist selector and the netlists side by side, the output
A_sim_*.csv, B_sim_*.csv and sim_compare.csv.
"""


def make_sim_ab(outdir, base_dir):
    """Two netlists (A, B) of the demo cell with rise / fall decks of the
    same file name and one settings file with the [sim] table."""
    with open(os.path.join(base_dir, "cell.sp")) as fh:
        text = fh.read()

    def cscale(t, f):
        return re.sub(r"^(C\S+ \S+ \S+ )(\S+)", lambda m: "%s%.6g" % (
            m.group(1), float(m.group(2)) * f), t, flags=re.M)
    files = []
    cmd = fakesim_command()
    decks = []
    for nl, f in (("A", 1.0), ("B", 1.2)):
        d = os.path.join(outdir, nl)
        for sub in ("rise", "fall"):
            os.makedirs(os.path.join(d, sub))
        for ext, src in (("sp", cscale(text, f)), ("pos", None),
                         ("cap", None)):
            dst = os.path.join(d, "invd1." + ext)
            if src is None:
                with open(os.path.join(base_dir, "cell." + ext)) as fh:
                    src = fh.read()
            with open(dst, "w") as fh:
                fh.write(src)
            files.append(dst)
        for tr, itr, dev, gate, rdrv, t0 in (
                ("rise", "falls", "P", "XMP0:g", "300", "8p"),
                ("fall", "rises", "N", "XMN0:g", "200", "7p")):
            dst = os.path.join(d, tr, "invd1.sp")
            with open(dst, "w") as fh:
                fh.write(AB_DECK % {"nl": nl, "tr": tr, "itr": itr,
                                    "dev": dev, "gate": gate,
                                    "rdrv": rdrv, "t0": t0})
            files.append(dst)
            decks.append(AB_DECK_ENTRY % {"nl": nl, "tr": tr, "cmd": cmd})
    with open(os.path.join(base_dir, "cell.toml")) as fh:
        st = fh.read().replace("# settings of the simulation demo",
                               "# settings and simulations of A and B")
    p = os.path.join(outdir, "invd1.toml")
    with open(p, "w") as fh:
        fh.write(st.rstrip("\n") + "\n" + AB_SIM % {
            "decks": "".join(decks)})
    files.append(p)
    p = os.path.join(outdir, "README.txt")
    with open(p, "w") as fh:
        fh.write(AB_README)
    files.append(p)
    return files


def make_sim(outdir):
    """The groups cell as cell.sp / .pos / .cap with fakesim decks and
    simulation files."""
    if not os.path.isdir(outdir):
        os.makedirs(outdir)
    _write_groups(_groups_builder(), outdir, "cell")
    os.remove(os.path.join(outdir, "cell.spf"))
    os.remove(os.path.join(outdir, "cell_cfg.toml"))
    os.rename(os.path.join(outdir, "cell.struct"),
              os.path.join(outdir, "cell.cap"))
    files = [os.path.join(outdir, "cell." + e)
             for e in ("sp", "pos", "cap", "toml")]
    with open(files[-1], "w") as f:
        f.write(GROUPS_TOML.replace("groups demo (netlist_viewer synth "
                                    "--kind groups)", "simulation demo"))
    cmd = fakesim_command()
    for nm, text in sorted(SIM_DECKS.items()):
        with open(os.path.join(outdir, nm), "w") as f:
            f.write(text)
        files.append(os.path.join(outdir, nm))
    for nm, runner, queue in (("sim.toml", "local", ""),
                              ("sim_lsf.toml", "lsf",
                               '\nqueue = "short"                # bsub -q')):
        with open(os.path.join(outdir, nm), "w") as f:
            f.write(SIM_TOML % {"runner": runner, "queue": queue,
                                "cmd": cmd})
        files.append(os.path.join(outdir, nm))
    with open(os.path.join(outdir, "sim_pair.toml"), "w") as f:
        f.write(SIM_PAIR_TOML % {"cmd": cmd})
    files.append(os.path.join(outdir, "sim_pair.toml"))
    for nm, text in (("whatif_up.yaml", SIM_WHATIF),
                     ("README.txt", SIM_README)):
        with open(os.path.join(outdir, nm), "w") as f:
            f.write(text)
        files.append(os.path.join(outdir, nm))
    files += make_sim_ab(os.path.join(outdir, "ab"), outdir)
    return files


# ---- comparison sets --------------------------------------------------
def spf_variant(text, layers=None, r=None, c=None, xy=1.0, renumber=False,
                nets=None):
    """Another 'extraction' of an SPF of this module: layer renames
    (*LAYER_MAP), resistor factors per layer name (r: name -> f), capacitor
    factors (c(name1, name2 or 'GND') -> f), coordinates times xy, internal
    nodes NET#k renumbered, nets renamed (nets: old -> new); the *|NET
    totals follow the capacitors."""
    lname = {}
    for m in re.finditer(r"^\*(\d+) (\S+)$", text, re.M):
        lname[m.group(1)] = m.group(2)
    newname = dict((k, (layers or {}).get(v, v)) for k, v in lname.items())
    out = []
    for line in text.split("\n"):
        m = re.match(r"^\*(\d+) (\S+)$", line)
        if m:
            line = "*%s %s" % (m.group(1), newname[m.group(1)])
        m = re.match(r"^(R\S+ \S+ \S+ )(\S+)( \$lvl=(\d+).*)$", line)
        if m and r:
            f = r.get(lname.get(m.group(4), ""), 1.0)
            line = "%s%.6g%s" % (m.group(1), float(m.group(2)) * f,
                                 m.group(3))
        m = re.match(r"^(C\S+ (\S+) (\S+) )(\S+)( \$lvl1=(\d+)"
                     r"(?: \$lvl2=(\d+))?.*)$", line)
        if m and c:
            a = lname.get(m.group(6), "?")
            b = "GND" if m.group(3) == "0" else lname.get(m.group(7) or "",
                                                          "?")
            line = "%s%.6g%s" % (m.group(1), float(m.group(4)) * c(a, b),
                                 m.group(5))
        if xy != 1.0 and re.match(r"^\*\|[SIP] \(", line):
            m = re.match(r"^(.*) (\S+) (\S+)\)(.*)$", line)
            line = "%s %.4f %.4f)%s" % (m.group(1), float(m.group(2)) * xy,
                                        float(m.group(3)) * xy, m.group(4))
        out.append(line)
    text = "\n".join(out)
    if renumber:
        text = re.sub(r"(?<=[\s(])([A-Za-z_]\w*)#(\d+)(?=[\s)]|$)",
                      lambda m: "%s#%d" % (m.group(1),
                                           int(m.group(2)) * 7 + 3), text,
                      flags=re.M)
    for old, new in (nets or {}).items():
        text = re.sub(r"(?<=[\s(])%s(?=[#\s)]|$)" % re.escape(old), new,
                      text, flags=re.M)
    # *|NET totals: the capacitors written in each net section
    lines = text.split("\n")
    head = None
    tot = {}
    for k, line in enumerate(lines):
        if line.startswith("*|NET "):
            head = k
            tot[k] = 0.0
        elif head is not None and re.match(r"^C\S+ \S+ \S+ \S+", line):
            tot[head] += float(line.split()[3])
    for k, v in tot.items():
        p = lines[k].split()
        lines[k] = "*|NET %s %.6g" % (p[1], v)
    return "\n".join(lines)


COMPARE_README = """\
Comparison sets (netlist_viewer synth --kind compare): the groups cell
(synth --kind groups) as other extractions and as another process.

version/      one layout, other extractions (compare_version.toml)
  v1.spf      the base, with the structure cell.struct
  v2.spf      other extraction values: R of a2 x 1.08, gate overlap
              capacitance (cap group cf) x 1.15, coupling between the
              metals (group up) x 0.9; the internal nodes renumbered
  v3.spf      another tool: finer pieces (more nodes, other topology),
              other layer names (metal1, poly_a, cont ...: v3.toml maps
              them back with layer_map), ground capacitance x 1.03, no
              structure file
process/      one design in two processes (compare_process.toml)
  n1.spf      process 1 (the groups cell), structure n1.struct, n1.toml
  n2.spf      process 2: layer names m1..m4, poly, ndiff / pdiff, ct,
              v1..v3; the layout shrunk to 0.7; R per layer x 1.2 .. 1.5,
              ground C x 0.8, same-layer coupling x 1.1, gate overlap
              x 0.7; signal nets named NET_n2 (net_map in the comparison
              file); n2.toml merges the layers onto the names of n1

  netlist_viewer compare version/compare_version.toml -o version_out
  netlist_viewer compare process/compare_process.toml -o process_out

What to look at (Compare tab, top to bottom):
- the tiles: T, Ctot and Reff of the base, the others in %
- capacitance share: one pie per netlist (Ctotal by layer or net,
  Ccoupling by coupling group, or ground / coupling)
- the compact capacitance (Ctotal by layer or net, Ccoupling by coupling
  group), resistance and delay tables: base, other, difference, %
  (switch "chart" on for bars of the values)
- delay sensitivity: elasticity per coupling group, Ctotal of a layer,
  Cground of a layer or R of a layer, one bar per netlist; type a % in the
  What-if beside it (for every netlist or one) and see T of every netlist
  change
- Details (click to open): why the delay changed (waterfall: Ccoupling of
  a coupling group, Cground of a layer, R of a layer), every table and row
  (the same terms, also in compare_tables.csv), values, the nets table and
  scatter or the sinks of one net, matching (nets missing in a netlist)
  and the settings that differ
- Groups tab: the rules of each netlist (n2 has its own)
"""

COMPARE_COMMON = """\
# settings of every netlist of the comparison (layer groups of the base)
struct_xy_scale = 0.001

[layer_merge]
a = ['a\\d+']
poly = ['(a|b)_poly']

[cap_groups]
cf = ['poly <-> nsd|psd']
gate_gnd = ['poly <-> GND']
up = ['a <-> a']
"""

V3_TOML = """\
# another extraction tool: its layer names onto the names of the base
[layer_map]
a1 = ['metal1']
a2 = ['metal2']
a3 = ['metal3']
a_poly = ['poly_a']
b_poly = ['poly_b']
CO = ['cont']
VIA1 = ['via1']
VIA2 = ['via2']
VIA3 = ['via3']
M4 = ['metal4']
"""

N1_TOML = COMPARE_COMMON.replace("every netlist of the comparison (layer "
                                 "groups of the base)", "process 1")

N2_TOML = """\
# process 2: its layers merged onto the names of process 1, so that the
# rows of both meet (a, poly, nsd, psd, CO, VIA1 ...)
[layer_merge]
a = ['m[123]']
poly = ['poly']
nsd = ['ndiff']
psd = ['pdiff']
CO = ['ct']
VIA1 = ['v1']
VIA2 = ['v2']
VIA3 = ['v3']
M4 = ['m4']

[cap_groups]
cf = ['poly <-> nsd|psd']
gate_gnd = ['poly <-> GND']
up = ['a <-> a']
"""

VERSION_MANIFEST = """\
# netlist_viewer compare compare_version.toml -o out
title = "one layout, three extractions"
mode = "version"
base = "v1"
config = "common.toml"

[[dataset]]
name = "v1"
netlist = "v1.spf"
structure = "cell.struct"

[[dataset]]
name = "v2"
netlist = "v2.spf"
structure = "cell.struct"

[[dataset]]
name = "v3"
netlist = "v3.spf"
config = "v3.toml"
"""

PROCESS_MANIFEST = """\
# netlist_viewer compare compare_process.toml -o out
title = "one design, two processes"
mode = "process"
base = "n1"

[[dataset]]
name = "n1"
netlist = "n1.spf"
structure = "n1.struct"
config = "n1.toml"

[[dataset]]
name = "n2"
netlist = "n2.spf"
config = "n2.toml"
net_map = ['(.*)_n2  \\1']
"""


def make_compare(outdir):
    """The comparison sets (see COMPARE_README)."""
    vd = os.path.join(outdir, "version")
    pd = os.path.join(outdir, "process")
    files = []
    for d in (vd, pd):
        if not os.path.isdir(d):
            os.makedirs(d)
    # ---- version set
    _write_groups(_groups_builder(), vd, "v1")
    v1 = open(os.path.join(vd, "v1.spf")).read()
    os.rename(os.path.join(vd, "v1.struct"), os.path.join(vd, "cell.struct"))

    def c_v2(a, b):
        ab = set([a, b])
        if ab & set(["a_poly", "b_poly"]) and ab & set(["nsd", "psd"]):
            return 1.15
        if a in ("a1", "a2", "a3") and b in ("a1", "a2", "a3"):
            return 0.9
        return 1.0
    with open(os.path.join(vd, "v2.spf"), "w") as f:
        f.write(spf_variant(v1, r={"a2": 1.08}, c=c_v2, renumber=True))
    _write_groups(_groups_builder(seg=0.125), vd, "v3")
    v3 = open(os.path.join(vd, "v3.spf")).read()
    tool = {"a1": "metal1", "a2": "metal2", "a3": "metal3",
            "a_poly": "poly_a", "b_poly": "poly_b", "CO": "cont",
            "VIA1": "via1", "VIA2": "via2", "VIA3": "via3", "M4": "metal4"}
    with open(os.path.join(vd, "v3.spf"), "w") as f:
        f.write(spf_variant(v3, layers=tool, renumber=True,
                            c=lambda a, b: 1.03 if b == "GND" else 1.0))
    for e in ("sp", "pos", "struct"):
        os.remove(os.path.join(vd, "v3." + e))
    for nm in ("v1", "v3"):
        p = os.path.join(vd, nm + "_cfg.toml")
        if os.path.exists(p):
            os.remove(p)
    for e in ("sp", "pos"):
        os.remove(os.path.join(vd, "v1." + e))
    for nm, text in (("common.toml", COMPARE_COMMON), ("v3.toml", V3_TOML),
                     ("compare_version.toml", VERSION_MANIFEST)):
        with open(os.path.join(vd, nm), "w") as f:
            f.write(text)
    files += [os.path.join(vd, x) for x in (
        "v1.spf", "v2.spf", "v3.spf", "cell.struct", "common.toml",
        "v3.toml", "compare_version.toml")]
    # ---- process set
    _write_groups(_groups_builder(), pd, "n1")
    n1 = open(os.path.join(pd, "n1.spf")).read()
    for e in ("sp", "pos"):
        os.remove(os.path.join(pd, "n1." + e))
    p = os.path.join(pd, "n1_cfg.toml")
    if os.path.exists(p):
        os.remove(p)
    proc = {"a1": "m1", "a2": "m2", "a3": "m3", "M4": "m4",
            "a_poly": "poly", "b_poly": "poly", "nsd": "ndiff",
            "psd": "pdiff", "CO": "ct", "VIA1": "v1", "VIA2": "v2",
            "VIA3": "v3"}
    rf = {"a1": 1.5, "a2": 1.35, "a3": 1.2, "a_poly": 1.25, "b_poly": 1.25,
          "CO": 1.3, "VIA1": 1.3, "VIA2": 1.3}

    def c_n2(a, b):
        ab = set([a, b])
        if ab & set(["a_poly", "b_poly"]) and ab & set(["nsd", "psd"]):
            return 0.7
        if b == "GND":
            return 0.8
        if a == b:
            return 1.1
        return 1.0
    sig = ["A1", "I", "IA", "ZN", "Z0", "Z1", "Z2"]
    with open(os.path.join(pd, "n2.spf"), "w") as f:
        f.write(spf_variant(n1, layers=proc, r=rf, c=c_n2, xy=0.7,
                            renumber=True,
                            nets=dict((n, n + "_n2") for n in sig)))
    for nm, text in (("n1.toml", N1_TOML), ("n2.toml", N2_TOML),
                     ("compare_process.toml", PROCESS_MANIFEST)):
        with open(os.path.join(pd, nm), "w") as f:
            f.write(text)
    with open(os.path.join(outdir, "README.txt"), "w") as f:
        f.write(COMPARE_README)
    files += [os.path.join(pd, x) for x in (
        "n1.spf", "n2.spf", "n1.struct", "n1.toml", "n2.toml",
        "compare_process.toml")]
    return files + [os.path.join(outdir, "README.txt")]


def make(outdir, loads=3, seg=0.25, kind="cell"):
    if kind == "compare":
        return make_compare(outdir)
    if kind == "demo":
        return make_demo(outdir)
    if kind == "groups":
        return make_groups(outdir)
    if kind == "sim":
        return make_sim(outdir)
    if kind == "bus":
        b = build_bus(seg=seg)
        write(b, outdir, "bus")
        with open(os.path.join(outdir, "bus_cfg.toml"), "a") as f:
            f.write("# embed every signal net and its neighbours in 3D\n"
                    "view_nets = 20\nview_aggressors = 8\n"
                    "view_power_aggressors = true\n")
        return [os.path.join(outdir, "bus.%s" % e)
                for e in ("sp", "spf", "struct")]
    for v in ("a", "b"):
        b = build(v, loads=loads, seg=seg)
        write(b, outdir, "cell_" + v)
    return [os.path.join(outdir, "cell_%s.%s" % (v, e))
            for v in ("a", "b") for e in ("sp", "spf", "struct")]
