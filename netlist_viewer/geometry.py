"""Link netlist resistors to structure shapes: the shape that contains a
resistor's midpoint on the resistor's layer.  Gives the drawn width of
wires (and an estimate of the sheet resistance R * W / L per layer) and
lets the viewer colour the real metal with the analysis results."""

import math

import numpy as np


CAT_NORMAL, CAT_FLOAT, CAT_DEVICE = 0, 1, 2


class ShapeIndex(object):
    """Grid hash of the boxes and polygons of a Structure.shapes() dict,
    per layer name (lower case).

    With the structure tags, find() never returns floating shapes, skips
    shapes of other nets when use_net is set (the structure net names
    match the netlist) and prefers shapes of the asked net over untagged
    shapes over device regions."""

    def __init__(self, shapes, layer_name, tags=None):
        self.shapes = shapes
        self.nb = len(shapes["lid"])
        self.polys = shapes["polys"]
        n = self.nb + len(self.polys)
        self.cat = np.zeros(n, dtype=np.int8)
        self.snet = [None] * n
        self.use_net = False
        if tags:
            tg = np.concatenate([np.asarray(shapes.get("tag", ()),
                                            dtype=np.int64),
                                 np.asarray(shapes.get("ptag", ()),
                                            dtype=np.int64)])
            if len(tg) == n:
                for i in np.nonzero(tg >= 0)[0]:
                    t = tags[tg[i]]
                    if t["kind"] == "float":
                        self.cat[i] = CAT_FLOAT
                    elif t["kind"] == "device":
                        self.cat[i] = CAT_DEVICE
                    if t["net"]:
                        self.snet[i] = t["net"].lower()
        names = [layer_name.get(int(l), "id%d" % l).lower()
                 for l in shapes["lid"]]
        self.box_layer = names
        w = shapes["x2"] - shapes["x1"]
        h = shapes["y2"] - shapes["y1"]
        dims = np.concatenate([w, h]) if self.nb else np.zeros(0)
        dims = dims[dims > 0]
        self.cell = float(np.median(dims) * 8) if len(dims) else 1.0
        self.cell = max(self.cell, 1e-3)
        self.grid = {}
        c = self.cell
        for i in range(self.nb):
            lay = names[i]
            for gx in range(int(math.floor(shapes["x1"][i] / c)),
                            int(math.floor(shapes["x2"][i] / c)) + 1):
                for gy in range(int(math.floor(shapes["y1"][i] / c)),
                                int(math.floor(shapes["y2"][i] / c)) + 1):
                    self.grid.setdefault((lay, gx, gy), []).append(i)
        self.poly_layer = [layer_name.get(p[0], "id%d" % p[0]).lower()
                           for p in self.polys]
        self.poly_bb = [(p[3][:, 0].min(), p[3][:, 1].min(),
                         p[3][:, 0].max(), p[3][:, 1].max())
                        for p in self.polys]

    def nets(self):
        """Lower case net names of the tagged shapes."""
        return set(n for n in self.snet if n)

    def rank(self, i, net):
        """Preference of shape i for a point of net (lower case or None):
        0 same net, 1 untagged / no net asked, 2 device region; None if
        the shape cannot carry the point (floating, other net)."""
        c = self.cat[i]
        if c == CAT_FLOAT:
            return None
        sn = self.snet[i]
        r = 1
        if self.use_net and net is not None and sn is not None:
            if sn != net:
                return None
            r = 0
        return 2 if c == CAT_DEVICE else r

    def find(self, layer, x, y, net=None):
        """Index of the best shape on layer containing (x, y): boxes
        0..nb-1, polygons nb.., or -1.  Best: lowest rank(), then the
        smallest area."""
        lay = layer.lower()
        if net is not None:
            net = net.lower()
        c = self.cell
        cand = self.grid.get((lay, int(math.floor(x / c)),
                              int(math.floor(y / c))), ())
        s = self.shapes
        best = -1
        best_k = None
        eps = 1e-9
        for i in cand:
            if s["x1"][i] - eps <= x <= s["x2"][i] + eps and \
                    s["y1"][i] - eps <= y <= s["y2"][i] + eps:
                r = self.rank(i, net)
                if r is None:
                    continue
                k = (r, (s["x2"][i] - s["x1"][i]) * (s["y2"][i] - s["y1"][i]))
                if best_k is None or k < best_k:
                    best, best_k = i, k
        if best >= 0 and best_k[0] == 0:
            return best
        for j, p in enumerate(self.polys):
            if self.poly_layer[j] != lay:
                continue
            bb = self.poly_bb[j]
            if not (bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]):
                continue
            r = self.rank(self.nb + j, net)
            if r is None or (best_k is not None and r > best_k[0]):
                continue
            if _inside(p[3], x, y):
                k = (r, _area(p[3]))
                if best_k is None or k < best_k:
                    best, best_k = self.nb + j, k
        return best

    def width(self, i):
        if i < 0:
            return math.nan
        s = self.shapes
        if i < self.nb:
            return float(min(s["x2"][i] - s["x1"][i],
                             s["y2"][i] - s["y1"][i]))
        return math.nan


def _area(v):
    x, y = v[:, 0], v[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) -
                           np.dot(y, np.roll(x, -1))))


def _inside(v, x, y):
    n = len(v)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = v[i]
        xj, yj = v[j]
        if (yi > y) != (yj > y):
            xc = xi + (y - yi) * (xj - xi) / (yj - yi)
            if x < xc:
                inside = not inside
        j = i
    return inside


def map_points(sidx, names, xm, ym, is_via, net=None):
    """Shape index and width (wires) of the shape containing each point
    on the given layer name (points of the given net)."""
    n = len(names)
    shape = np.full(n, -1, dtype=np.int64)
    width = np.full(n, np.nan)
    for k in range(n):
        if not (np.isfinite(xm[k]) and np.isfinite(ym[k])):
            continue
        name = names[k]
        if "-" in name or name == "?":
            continue
        i = sidx.find(name, float(xm[k]), float(ym[k]), net)
        shape[k] = i
        if i >= 0 and not is_via[k]:
            width[k] = sidx.width(i)
    return shape, width


def sheet_estimate(rc, ng, elems, width):
    """Median R * W / L per wire class (ohm/sq) from mapped widths."""
    out = {}
    L = rc.length[ng.e_glob[elems]]
    R = ng.e_r[elems]
    cls = ng.e_cls[elems]
    ok = np.isfinite(width) & np.isfinite(L) & (L > 1e-4) & (width > 0)
    for c in np.unique(cls[ok]):
        m = ok & (cls == c)
        v = R[m] * width[m] / L[m]
        out[rc.names[c]] = (float(np.median(v)), int(m.sum()),
                            float(np.median(width[m])))
    return out


class Segments(object):
    """Straight series chains of resistors merged for the 3D view.

    lab[e]  segment id of edge e;  n  number of segments
    x1, y1, x2, y2  segment end points; e_first[s] one edge of segment s
    count[s] resistors in the segment
    """


def merge_chains(nl, rc, ng, special):
    """Merge resistors in series (a node with exactly two resistors, both
    wires of the same class and collinear, not a pin / port / driver)
    into one drawn segment.  Values that add along a series chain (delay
    and Reff contributions, R) are summed per segment by the caller."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    E = len(ng.e_a)
    g = ng.e_glob
    xa, ya = nl.node_x[nl.r_a[g]], nl.node_y[nl.r_a[g]]
    xb, yb = nl.node_x[nl.r_b[g]], nl.node_y[nl.r_b[g]]
    dx, dy = xb - xa, yb - ya
    L = np.hypot(dx, dy)
    via = rc.is_via[ng.e_cls] if E else np.zeros(0, bool)
    seg = Segments()
    if E == 0:
        seg.lab = np.zeros(0, np.int64)
        seg.n = 0
        return seg
    ends = np.concatenate([ng.e_a, ng.e_b])
    eid = np.concatenate([np.arange(E), np.arange(E)])
    order = np.argsort(ends, kind="stable")
    ends_s = ends[order]
    eid_s = eid[order]
    deg = np.bincount(ends, minlength=ng.n)
    start = np.searchsorted(ends_s, np.arange(ng.n))
    cand = deg == 2
    if len(special):
        cand[np.asarray(list(special), dtype=np.int64)] = False
    nodes2 = np.nonzero(cand)[0]
    e1 = eid_s[start[nodes2]]
    e2 = eid_s[start[nodes2] + 1]
    with np.errstate(invalid="ignore"):
        ok = (e1 != e2) & (ng.e_cls[e1] == ng.e_cls[e2]) & ~via[e1] & \
            ~via[e2] & (L[e1] > 0) & (L[e2] > 0) & \
            np.isfinite(L[e1]) & np.isfinite(L[e2])
        cross = np.abs(dx[e1] * dy[e2] - dy[e1] * dx[e2])
        ok &= cross <= 1e-3 * L[e1] * L[e2]
    m = coo_matrix((np.ones(int(ok.sum())), (e1[ok], e2[ok])), shape=(E, E))
    n, lab = connected_components(m, directed=False)
    seg.lab = lab
    seg.n = n
    # representative edge and direction per segment
    rep = np.zeros(n, dtype=np.int64)
    rep[lab[::-1]] = np.arange(E)[::-1]
    with np.errstate(invalid="ignore", divide="ignore"):
        ux = np.where(L[rep] > 0, dx[rep] / L[rep], 1.0)
        uy = np.where(L[rep] > 0, dy[rep] / L[rep], 0.0)
    x0, y0 = xa[rep], ya[rep]
    ta = (xa - x0[lab]) * ux[lab] + (ya - y0[lab]) * uy[lab]
    tb = (xb - x0[lab]) * ux[lab] + (yb - y0[lab]) * uy[lab]
    tmin = np.full(n, np.inf)
    tmax = np.full(n, -np.inf)
    np.minimum.at(tmin, lab, np.minimum(ta, tb))
    np.maximum.at(tmax, lab, np.maximum(ta, tb))
    single = np.bincount(lab, minlength=n) == 1
    seg.count = np.bincount(lab, minlength=n)
    seg.x1 = np.where(single, xa[rep], x0 + tmin * ux)
    seg.y1 = np.where(single, ya[rep], y0 + tmin * uy)
    seg.x2 = np.where(single, xb[rep], x0 + tmax * ux)
    seg.y2 = np.where(single, yb[rep], y0 + tmax * uy)
    seg.e_first = rep
    seg.e_last = np.zeros(n, dtype=np.int64)
    seg.e_last[lab] = np.arange(E)
    return seg


# ---------------------------------------------------------------------------
# coupling capacitance on structure faces
#
# Face ids: boxes 0 -x, 1 +x, 2 -y, 3 +y, 4 -z (bottom), 5 +z (top);
# polygons 0 bottom, 1 top, 2 + k side k (vertex k -> k + 1).
# ---------------------------------------------------------------------------

FACE_NAMES = ("-x side", "+x side", "-y side", "+y side", "bottom", "top")


def _box_exit(b, p, d):
    best, face = None, -1
    for ax in range(3):
        if d[ax] > 1e-12:
            t, f = (b[ax + 3] - p[ax]) / d[ax], 2 * ax + 1
        elif d[ax] < -1e-12:
            t, f = (b[ax] - p[ax]) / d[ax], 2 * ax
        else:
            continue
        if best is None or t < best:
            best, face = t, f
    return face


def _box_entry(b, p, d):
    best, face = None, -1
    for ax in range(3):
        if d[ax] > 1e-12:
            t, f = (b[ax] - p[ax]) / d[ax], 2 * ax
        elif d[ax] < -1e-12:
            t, f = (b[ax + 3] - p[ax]) / d[ax], 2 * ax + 1
        else:
            continue
        if best is None or t > best:
            best, face = t, f
    return face


def _poly_crossings(poly, p, d):
    """(t, face) of every crossing of the ray p + t d with the boundary of
    an extruded polygon (lid, z1, z2, vertices)."""
    _, z1, z2, v = poly
    out = []
    if abs(d[2]) > 1e-12:
        for face, z in ((0, z1), (1, z2)):
            t = (z - p[2]) / d[2]
            x, y = p[0] + t * d[0], p[1] + t * d[1]
            if _inside(v, x, y):
                out.append((t, face))
    n = len(v)
    for k in range(n):
        ax, ay = v[k]
        bx, by = v[(k + 1) % n]
        ex, ey = bx - ax, by - ay
        den = d[0] * ey - d[1] * ex
        if abs(den) < 1e-18:
            continue
        t = ((ax - p[0]) * ey - (ay - p[1]) * ex) / den
        s = ((ax - p[0]) * d[1] - (ay - p[1]) * d[0]) / den
        if -1e-9 <= s <= 1 + 1e-9:
            z = p[2] + t * d[2]
            if z1 - 1e-9 <= z <= z2 + 1e-9:
                out.append((t, 2 + k))
    return out


def coupling_faces(sidx, la, xa, ya, za, lb, xb, yb, zb, na=None,
                   nb=None):
    """For capacitors between point a (layer name la, net na) and point
    b (layer lb, nets nb, one per capacitor or None): the face through
    which the ray a -> b leaves the shape of a and the face through which
    it enters the shape of b.  Returns four int arrays (shape_a, face_a,
    shape_b, face_b), -1 where not found."""
    n = len(xa)
    sa = np.full(n, -1, dtype=np.int64)
    fa = np.full(n, -1, dtype=np.int64)
    sb = np.full(n, -1, dtype=np.int64)
    fb = np.full(n, -1, dtype=np.int64)
    s = sidx.shapes
    cache = {}

    def find(layer, x, y, net):
        key = (layer, x, y, net)
        r = cache.get(key)
        if r is None:
            r = sidx.find(layer, x, y, net) if layer else -1
            cache[key] = r
        return r

    for k in range(n):
        p = (xa[k], ya[k], za[k])
        q = (xb[k], yb[k], zb[k])
        if not all(np.isfinite(p)) or not all(np.isfinite(q)):
            continue
        d = (q[0] - p[0], q[1] - p[1], q[2] - p[2])
        if abs(d[0]) + abs(d[1]) + abs(d[2]) < 1e-12:
            continue
        i = find(la[k], p[0], p[1], na)
        if i >= 0:
            if i < sidx.nb:
                b = (s["x1"][i], s["y1"][i], s["z1"][i], s["x2"][i],
                     s["y2"][i], s["z2"][i])
                f = _box_exit(b, p, d)
            else:
                cr = [c for c in _poly_crossings(sidx.polys[i - sidx.nb],
                                                 p, d) if c[0] > 1e-9]
                f = min(cr)[1] if cr else -1
            if f >= 0:
                sa[k], fa[k] = i, f
        j = find(lb[k], q[0], q[1], nb[k] if nb is not None else None)
        if j >= 0:
            if j < sidx.nb:
                b = (s["x1"][j], s["y1"][j], s["z1"][j], s["x2"][j],
                     s["y2"][j], s["z2"][j])
                f = _box_entry(b, p, d)
            else:
                cr = [c for c in _poly_crossings(sidx.polys[j - sidx.nb],
                                                 p, d) if c[0] < 1 - 1e-9]
                f = max(cr)[1] if cr else -1
            if f >= 0:
                sb[k], fb[k] = j, f
    return sa, fa, sb, fb
