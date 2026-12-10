"""Pack analysis results into one self-contained HTML file (three.js 3D
view + plotly charts, all libraries embedded: works offline)."""

import base64
import io
import json
import os
import re
import time

import numpy as np

from . import config, geometry, quality, stage
from .report import PS, FF, aggressors, cap_matrix, top_elements, worst_arc

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
MAX_SINKS_VIEW = 2000
# settings shown with their values on the Help page
HELP_PARAMS = ("miller_factor", "driver_res", "short_threshold", "max_sinks",
               "view_sinks", "input_sinks", "max_power_pins", "neck_factor",
               "neck_min_share", "single_via_share", "process_sigma_r",
               "process_sigma_c", "process_exact", "view_merge",
               "ground_z", "ground_layers", "path_vdd", "path_slew",
               "path_pin_cap", "path_port_load")


def b64(a, dtype="<f4"):
    a = np.ascontiguousarray(np.asarray(a), dtype=dtype)
    return base64.b64encode(a.tobytes()).decode("ascii")


def _num(v, nd=6):
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    return float("%.*g" % (nd, v))


class ViewSpec(object):
    """What goes into the 3D view."""

    def __init__(self, nets=None, bbox=None, layers=None, min_share=0.0,
                 no3d=False):
        self.nets = nets            # regex or None
        self.bbox = bbox            # (x1, y1, x2, y2) or None
        self.layers = layers        # set of canonical names or None
        self.min_share = min_share
        self.no3d = no3d            # no 3D data at all (smaller page)


def choose_view_nets(results, cfg, spec, forced=None):
    if forced is not None:
        return [r for r in results if r.name in forced]
    if spec.nets:
        rx = re.compile(spec.nets)
        return [r for r in results if rx.search(r.name)]
    sig = [r for r in results if r.metrics]
    sig.sort(key=lambda r: -r.metrics.get("T_ps", 0.0))
    return sig[:max(0, cfg["view_nets"])]


# ---------------------------------------------------------------------------

def _elem_z(run, ng, sel):
    nl, rc, lay = run["nl"], run["rc"], run["layers"]
    g = ng.e_glob[sel]
    nz = lay.node_z(nl, rc)
    la = rc.node_canon[nl.r_a[g]]
    lb = rc.node_canon[nl.r_b[g]]
    cls_layer = np.array([lay.index.get(n, -1) for n in rc.names] + [-1],
                         dtype=np.int64)
    cl = cls_layer[ng.e_cls[sel]]
    za = nz[nl.r_a[g]]
    zb = nz[nl.r_b[g]]
    la = np.where(la >= 0, la, cl)
    lb = np.where(lb >= 0, lb, cl)
    # a via whose two ends sit on the same layer (or unknown): span its own
    # layer
    via = rc.is_via[ng.e_cls[sel]]
    same = via & (la == lb) & (cl >= 0)
    if same.any():
        za = np.where(same, lay.zb[np.maximum(cl, 0)], za)
        zb = np.where(same, lay.zt[np.maximum(cl, 0)], zb)
    return za, zb, la, lb


class ElemView(object):
    """Resistors of a net as drawn: series chains merged into segments
    (view_merge), then selected (region, layers, min share, size)."""

    def __init__(self, run, nr, cfg, spec):
        nl, rc = run["nl"], run["rc"]
        ng = nr.graph
        E = len(ng.e_r)
        if cfg["view_merge"] and E:
            special = set(c for c, _, _ in ng.pins) | set(ng.ports)
            for a in nr.arcs:
                special |= set(int(c) for c in a.arc.drivers)
            seg = geometry.merge_chains(nl, rc, ng, special)
        else:
            seg = None
        if seg is None or E == 0:
            self.lab = np.arange(E)
            self.nseg = E
            g = ng.e_glob
            self.x1, self.y1 = nl.node_x[nl.r_a[g]], nl.node_y[nl.r_a[g]]
            self.x2, self.y2 = nl.node_x[nl.r_b[g]], nl.node_y[nl.r_b[g]]
            self.first = np.arange(E)
            self.count = np.ones(E, dtype=np.int64)
            self.last = np.arange(E)
        else:
            self.lab = seg.lab
            self.nseg = seg.n
            self.x1, self.y1, self.x2, self.y2 = seg.x1, seg.y1, seg.x2, \
                seg.y2
            self.first = seg.e_first
            self.count = seg.count
            self.last = seg.e_last
        score = np.zeros(self.nseg)
        for a in nr.arcs:
            score = np.maximum(score, self.agg_all(np.abs(a.env)))
        if nr.power is not None and nr.power.ok:
            score = np.maximum(score, self.agg_all(nr.power.ir_share))
        ok = np.isfinite(self.x1) & np.isfinite(self.y1) & \
            np.isfinite(self.x2) & np.isfinite(self.y2)
        if spec.bbox is not None:
            x1, y1, x2, y2 = spec.bbox
            ok &= (np.maximum(self.x1, self.x2) >= x1) & \
                (np.minimum(self.x1, self.x2) <= x2) & \
                (np.maximum(self.y1, self.y2) >= y1) & \
                (np.minimum(self.y1, self.y2) <= y2)
        cls = ng.e_cls[self.first] if E else np.zeros(0, np.int64)
        if spec.layers is not None and self.nseg:
            ok &= np.array([rc.names[c] in spec.layers or any(
                p in spec.layers for p in rc.names[c].split("-"))
                for c in cls], dtype=bool)
        if spec.min_share > 0:
            ok &= score >= spec.min_share
        sel = np.nonzero(ok)[0]
        self.truncated = 0
        if len(sel) > cfg["max_view_elems"]:
            keep = np.argsort(-score[sel])[:cfg["max_view_elems"]]
            sel = np.sort(sel[keep])
            self.truncated = int(len(np.nonzero(ok)[0]) - len(sel))
        self.sel = sel
        self.pos = np.full(self.nseg, -1, dtype=np.int64)
        self.pos[sel] = np.arange(len(sel))
        self.cls = cls[sel]

    def node_segments(self, ng):
        """Segment id of one resistor at each compressed node (-1 for a
        node without resistors)."""
        ns = np.full(ng.n, -1, dtype=np.int64)
        E = len(ng.e_a)
        ns[ng.e_b] = self.lab[np.arange(E)]
        ns[ng.e_a] = self.lab[np.arange(E)]
        return ns

    def agg_caps(self, ng, w):
        """Capacitor side values summed onto the segment at their node."""
        if not hasattr(self, "_cap_seg"):
            self._cap_seg = self.node_segments(ng)[ng.cap_node]
        m = self._cap_seg >= 0
        out = np.bincount(self._cap_seg[m], weights=w[m],
                          minlength=self.nseg)
        return out[self.sel]

    def agg_all(self, v, how="sum"):
        if how == "max":
            out = np.full(self.nseg, -np.inf)
            np.maximum.at(out, self.lab, v)
            return out
        if how == "min":
            out = np.full(self.nseg, np.inf)
            np.minimum.at(out, self.lab, v)
            return out
        return np.bincount(self.lab, weights=v, minlength=self.nseg)

    def agg(self, v, how="sum"):
        return self.agg_all(v, how)[self.sel]

    def view_of_edge(self, e):
        return int(self.pos[self.lab[e]])


def _aggressor_nets(run, nets, cfg):
    """The view_aggressors largest-delay-cost aggressors of every view
    net that are not in the view yet."""
    n = cfg["view_aggressors"]
    if n <= 0:
        return []
    byname = dict((r.name, r) for r in run["results"])
    have = set(id(r) for r in nets)
    extra = []
    for nr in nets:
        a = worst_arc(nr)
        w = a.details[a.worst].contrib_c if a is not None else None
        rows = [r for r in aggressors(nr.graph, run["nl"], w)
                if cfg["view_power_aggressors"] or not r[1]]
        rows.sort(key=lambda r: -(r[3] if w is not None else r[2]))
        for name, pw, c, wd in rows[:n]:
            r = byname.get(name)
            if r is not None and id(r) not in have:
                have.add(id(r))
                extra.append(r)
    return extra


def _cap_groups(run, nr):
    """Coupling capacitors of a net summed per (victim node, aggressor
    node): end points (um), layers, value and the delay cost for every
    embedded sink."""
    nl, rc, layers = run["nl"], run["rc"], run["layers"]
    ng = nr.graph
    m = (ng.cap_kind == 1) | (ng.cap_kind == 2)
    idx = np.nonzero(m)[0]
    if len(idx) == 0:
        return None
    vic = ng.cap_node[idx]
    oth = ng.cap_other[idx]
    key = vic * (len(nl.node_names) + 1) + oth
    _, first, inv = np.unique(key, return_index=True, return_inverse=True)
    G = {"val": np.bincount(inv, weights=ng.cap_val[idx]),
         "cnt": np.bincount(inv)}
    dets = []
    for a in nr.arcs:
        for k in a.detail_order:
            d = a.details.get(k)
            if d is not None:
                dets.append((a, k, np.bincount(inv, weights=d.contrib_c[idx])))
    G["dets"] = dets
    g0 = idx[first]                      # one capacitor side per group
    vn = vic[first]
    o = oth[first]
    zm = np.append(0.5 * (layers.zb + layers.zt), np.nan)
    nz = layers.node_z(nl, rc)
    lv = ng.cap_lown[g0]
    lv = np.where(lv >= 0, lv, ng.clayer[vn])
    la = ng.cap_loth[g0]
    la = np.where(la >= 0, la, rc.node_canon[o])
    vx, vy = ng.cx[vn], ng.cy[vn]
    vz = zm[lv]
    vz = np.where(np.isfinite(vz), vz, nz[ng.rep_global[vn]])
    ox, oy = nl.node_x[o], nl.node_y[o]
    nopos = ~(np.isfinite(ox) & np.isfinite(oy))
    oz = zm[la]
    oz = np.where(np.isfinite(oz) | nopos, oz, nz[o])
    G.update({"vx": vx, "vy": vy, "vz": vz, "lv": lv, "la": la,
              "ox": np.where(nopos, vx, ox), "oy": np.where(nopos, vy, oy),
              "oz": np.where(np.isfinite(oz), oz, vz + 0.05),
              "nopos": nopos, "aggr": ng.cap_aggr[g0],
              "pw": ng.cap_kind[g0] == 2,
              "vnode": ng.rep_global[vn], "onode": o, "elem": ng.cap_glob[g0]})
    return G


def _pack_caps(run, nr, cfg, spec, G):
    """The largest coupling groups (delay cost and value) for the 3D
    sticks."""
    nl = run["nl"]
    val = G["val"]
    score = val / max(val.max(), 1e-300)
    for _, _, w in G["dets"]:
        mx = np.abs(w).max()
        if mx > 0:
            score = np.maximum(score, np.abs(w) / mx)
    vx, vy = G["vx"], G["vy"]
    ok = np.isfinite(vx) & np.isfinite(vy)
    if spec.bbox is not None:
        x1, y1, x2, y2 = spec.bbox
        ok &= (vx >= x1) & (vx <= x2) & (vy >= y1) & (vy <= y2)
    sel = np.nonzero(ok)[0]
    if len(sel) > cfg["max_view_caps"]:
        sel = np.sort(sel[np.argsort(-score[sel])[:cfg["max_view_caps"]]])
    if len(sel) == 0:
        return None
    aggr = G["aggr"][sel]
    names = sorted(set(nl.nets[a] for a in aggr))
    nidx = dict((n, i) for i, n in enumerate(names))
    out = {"n": int(len(sel)),
           "x1": b64(vx[sel]), "y1": b64(vy[sel]), "z1": b64(G["vz"][sel]),
           "x2": b64(G["ox"][sel]), "y2": b64(G["oy"][sel]),
           "z2": b64(G["oz"][sel]),
           "c": b64(val[sel] * FF),
           "pw": b64(G["pw"][sel].astype(np.uint8), "u1"),
           "a": b64(np.array([nidx[nl.nets[a]] for a in aggr]), "<u2"),
           "lv": b64(G["lv"][sel], "<i2"), "la": b64(G["la"][sel], "<i2"),
           "names": names, "nopos": int(G["nopos"][sel].sum()),
           "cnt": b64(G["cnt"][sel], "<i4"),
           "vn": "\n".join(nl.node_names[i] for i in G["vnode"][sel]),
           "on": "\n".join(nl.node_names[i] for i in G["onode"][sel]),
           "el": "\n".join(nl.c_name[i] for i in G["elem"][sel])}
    return out, sel


def _pack_faces(run, nr, cfg, G, sidx):
    """Coupling capacitance accumulated on the faces of the structure:
    the face where the ray victim node -> aggressor node leaves the
    victim's shape (side 0) and where it enters the aggressor's shape
    (side 1)."""
    layers = run["layers"]
    n = len(G["val"])
    sel = np.arange(n)
    ok = np.isfinite(G["vx"]) & np.isfinite(G["vy"]) & ~G["nopos"]
    sel = sel[ok]
    if len(sel) > cfg["max_face_caps"]:
        sel = np.sort(sel[np.argsort(-G["val"][sel])[:cfg["max_face_caps"]]])
    if len(sel) == 0:
        return None
    names = layers.names

    def lname(i):
        return names[i] if i >= 0 else ""
    la = [lname(i) for i in G["lv"][sel]]
    lb = [lname(i) for i in G["la"][sel]]
    nets = run["nl"].nets
    nb = [nets[a] if a >= 0 else None for a in G["aggr"][sel]]
    sa, fa, sb, fb = geometry.coupling_faces(
        sidx, la, G["vx"][sel], G["vy"][sel], G["vz"][sel],
        lb, G["ox"][sel], G["oy"][sel], G["oz"][sel], nr.name, nb)
    val = G["val"][sel]
    tot = float(G["val"].sum())
    cover = [float(val[sa >= 0].sum()) / tot if tot > 0 else 0.0,
             float(val[sb >= 0].sum()) / tot if tot > 0 else 0.0]
    NA = len(run["nl"].nets) + 1
    ag = G["aggr"][sel] + 1
    key = np.concatenate([np.where(sa >= 0, ((sa * 64 + fa) * 2) * NA + ag, -1),
                          np.where(sb >= 0, ((sb * 64 + fb) * 2 + 1) * NA + ag,
                                   -1)])
    pick = np.concatenate([np.arange(len(sel)), np.arange(len(sel))])
    m = key >= 0
    if not m.any():
        return {"n": 0, "cover": cover}
    uk, inv = np.unique(key[m], return_inverse=True)
    c = np.bincount(inv, weights=val[pick[m]])
    cnt = np.bincount(inv)
    score = c / c.max()
    dsum = []
    for a, k, w in G["dets"]:
        ws = np.bincount(inv, weights=w[sel][pick[m]])
        dsum.append((a, k, ws))
        mx = np.abs(ws).max()
        if mx > 0:
            score = np.maximum(score, np.abs(ws) / mx)
    keep = np.argsort(-score)[:cfg["max_view_faces"]]
    keep.sort()
    agg = uk[keep] % NA - 1
    rest = uk[keep] // NA
    side = rest % 2
    sf = rest // 2
    fnames = sorted(set(run["nl"].nets[a] for a in agg if a >= 0))
    fidx = dict((nm, i) for i, nm in enumerate(fnames))
    out = {"n": int(len(keep)), "s": b64(sf // 64, "<i4"),
           "f": b64(sf % 64, "u1"), "side": b64(side, "u1"),
           "a": b64(np.array([fidx.get(run["nl"].nets[a], 0) if a >= 0
                              else 0 for a in agg]), "<u2"),
           "anames": fnames,
           "c": b64(c[keep] * FF), "cnt": b64(cnt[keep], "<i4"),
           "cover": cover, "nall": int(len(uk))}
    return out, [(a, k, ws[keep]) for a, k, ws in dsum]


def _pack_path(run, ng, ares, d, ev):
    """Main current path driver -> sink with cumulative length, Elmore
    and resistance (potential for 1 A into the sink)."""
    from .analysis import main_path
    rc = run["rc"]
    nl = run["nl"]
    nodes, edges = main_path(ng, d.R_kj, ares.sink_nodes[d.index],
                             ares.arc.drivers)
    if not edges:
        return None
    L = np.nan_to_num(rc.length[ng.e_glob[edges]])
    cum = np.concatenate([[0.0], np.cumsum(L)])
    v = np.nan_to_num(ares.v[nodes]) * PS
    u = np.nan_to_num(d.R_kj[nodes])
    cls = ng.e_cls[edges]
    keep = np.arange(len(edges))
    if len(edges) > 3000:
        change = np.nonzero(np.diff(cls) != 0)[0]
        keep = np.unique(np.concatenate([
            np.linspace(0, len(edges) - 1, 2500).astype(int), change,
            change + 1]))
    # point k of the output = node after edge keep[k]; plus the driver
    pts = np.concatenate([[0], keep + 1])
    out = {"L": [_num(x, 5) for x in cum[pts]],
           "v": [_num(x, 5) for x in v[pts]],
           "u": [_num(x, 5) for x in u[pts]],
           "c": [int(x) for x in cls[keep]],
           "e": [nl.r_name[ng.e_glob[edges[k]]] for k in keep],
           "s": [ev.view_of_edge(edges[k]) for k in keep]
           if ev is not None else [],
           "nedges": len(edges)}
    return out


def pack_net(run, nr, cfg, spec, sidx=None, with_3d=True):
    nl, rc, layers = run["nl"], run["rc"], run["layers"]
    ng = nr.graph
    E = len(ng.e_r)
    out = {"name": nr.name, "power": bool(ng.is_power), "has3d": False,
           "metrics": dict((k, _num(v) if not isinstance(v, str) else v)
                           for k, v in nr.metrics.items()),
           "nshort": ng.n_short}
    cg, cs, cp, cself = ng.cap_totals()
    out["caps"] = {"cg": _num(cg * FF), "cc": _num(cs * FF),
                   "cc_pwr": _num(cp * FF), "self": _num(cself * FF),
                   "spf_total": _num(nl.spf_net_cap[nr.name] * FF)
                   if nr.name in nl.spf_net_cap else None}
    out["capm"] = [[k[0], k[1], k[2], _num(v * FF)]
                   for k, v in sorted(cap_matrix(ng, layers.names).items(),
                                      key=lambda kv: -kv[1])]
    # capacitance per layer pair (code of analysis.cap_pairs), without the
    # capacitors inside the net and without the Miller factor
    from .analysis import cap_pairs
    m = ng.cap_kind != 3
    if m.any():
        uc, inv = np.unique(cap_pairs(ng, len(layers.names))[m],
                            return_inverse=True)
        cv = np.bincount(inv, weights=ng.cap_val[m], minlength=len(uc))
        out["cpair"] = [[int(c), _num(v * FF, 6)] for c, v in zip(uc, cv)
                        if v != 0]
    else:
        out["cpair"] = []
    out["aggr"] = [[n, pw, _num(c * FF)]
                   for n, pw, c, _ in aggressors(ng, nl)[:40]]
    ev = ElemView(run, nr, cfg, spec) if with_3d else None
    arcs = [_pack_arc(run, nr, a, ev) for a in nr.arcs]
    out["arcs"] = arcs
    if nr.power is not None:
        out["powerres"] = _pack_power(run, nr, nr.power, ev)
    out["necks"] = []
    for n in nr.necks:
        e = dict((k, _num(v) if isinstance(v, float) else v)
                 for k, v in n.items())
        e["view"] = ev.view_of_edge(n["edge"]) if ev is not None else -1
        out["necks"].append(e)
    if ev is None or len(ev.sel) == 0:
        return out, None
    # ---- 3D arrays --------------------------------------------------------
    out["has3d"] = True
    out["nelem_total"] = int(E)
    out["truncated"] = ev.truncated
    sel = ev.sel
    first = ev.first[sel]
    za, _, _, _ = _elem_z(run, ng, first)
    _, zb, _, _ = _elem_z(run, ng, ev.last[sel])
    single = ev.count[sel] == 1
    za1, zb1, _, _ = _elem_z(run, ng, first)
    za = np.where(single, za1, za)
    zb = np.where(single, zb1, zb)
    cls = ev.cls
    kind = rc.is_via[cls].astype(np.uint8)
    x1, y1, x2, y2 = ev.x1[sel], ev.y1[sel], ev.x2[sel], ev.y2[sel]
    width = np.full(len(sel), np.nan)
    shape = np.full(len(sel), -1, dtype=np.int64)
    if sidx is not None:
        shape, width = geometry.map_points(
            sidx, [rc.names[c] for c in cls], 0.5 * (x1 + x2),
            0.5 * (y1 + y2), rc.is_via[cls], nr.name)
    gl = rc.length[ng.e_glob]
    wl = gl[np.isfinite(gl) & (gl > 0)]
    dflt = float(np.clip(0.3 * np.median(wl), 0.005, 0.5)) if len(wl) \
        else 0.05
    width_draw = np.where(np.isfinite(width) & (width > 0), width, dflt)
    names = []
    cnt = ev.count[sel]
    for k in range(len(sel)):
        a = nl.r_name[ng.e_glob[first[k]]]
        if cnt[k] > 1:
            names.append("%s..%s (%d R)" % (
                a, nl.r_name[ng.e_glob[ev.last[sel][k]]], cnt[k]))
        else:
            names.append(a)
    out["elems"] = {
        "n": int(len(sel)),
        "x1": b64(x1), "y1": b64(y1), "z1": b64(za),
        "x2": b64(x2), "y2": b64(y2), "z2": b64(zb),
        "w": b64(width_draw), "kind": b64(kind, "u1"),
        "cls": b64(cls, "<u2"), "R": b64(ev.agg(ng.e_r)),
        "L": b64(ev.agg(np.nan_to_num(gl))),
        "names": "\n".join(names),
        "shape": b64(shape, "<i4"), "dflt_w": dflt,
        "C": b64(ev.agg_caps(ng, np.where(ng.cap_kind == 3, 0.0,
                                          ng.cap_val)) * FF),
        "Cg": b64(ev.agg_caps(ng, np.where(ng.cap_kind == 0, ng.cap_val,
                                           0.0)) * FF),
    }
    G = _cap_groups(run, nr)
    cp = _pack_caps(run, nr, cfg, spec, G) if G is not None else None
    if cp is not None:
        out["cc"], csel = cp
        for ap, a in zip(arcs, nr.arcs):
            for dp in ap["details"]:
                for a2, k2, w in G["dets"]:
                    if a2 is a and k2 == dp["sink_index"]:
                        dp["ccw"] = b64(w[csel] * PS)
    if G is not None and sidx is not None:
        fp = _pack_faces(run, nr, cfg, G, sidx)
        if isinstance(fp, tuple):
            out["faces"], fdets = fp
            for ap, a in zip(arcs, nr.arcs):
                for dp in ap["details"]:
                    for a2, k2, w in fdets:
                        if a2 is a and k2 == dp["sink_index"]:
                            dp["fd"] = b64(w * PS)
        elif fp is not None:
            out["faces"] = fp
    # ---- nodes: every netlist node of the net with coordinates (with
    # view_all_nodes off: branch points, chain ends and pins only).  Values
    # are per compressed node (shorts merged), looked up through "cm".
    gn = ng.gnodes
    lok = np.isfinite(nl.node_x[gn]) & np.isfinite(nl.node_y[gn])
    deg = np.bincount(np.concatenate([ng.e_a, ng.e_b]), minlength=ng.n)
    keepc = deg != 2
    sp = [c for c, _, _ in ng.pins] + list(ng.ports)
    for a in nr.arcs:
        sp += [int(c) for c in a.arc.drivers] + [int(c) for c in a.sink_nodes]
    keepc[np.asarray(sp, dtype=np.int64)] = True
    if not cfg["view_all_nodes"]:
        lok &= keepc[ng.comp]
    li = np.nonzero(lok)[0]
    out["nodes_dropped"] = 0
    if len(li) > cfg["max_view_nodes"]:
        imp = li[keepc[ng.comp[li]]]
        rest = li[~keepc[ng.comp[li]]]
        room = max(0, cfg["max_view_nodes"] - len(imp))
        if len(rest) > room:
            rest = rest[np.linspace(0, len(rest) - 1, room).astype(int)] \
                if room else rest[:0]
        out["nodes_dropped"] = int(len(li) - len(imp) - len(rest))
        li = np.sort(np.concatenate([imp, rest]))
    g = gn[li]
    cm = ng.comp[li]
    zm = np.append(0.5 * (layers.zb + layers.zt), np.nan)
    lay = rc.node_canon[g]
    lay = np.where(lay >= 0, lay, ng.clayer[cm])
    nzg = zm[lay]
    nzg = np.where(np.isfinite(nzg), nzg, layers.node_z(nl, rc)[g])
    npos = np.full(ng.n, -1, dtype=np.int64)
    npos[cm[::-1]] = np.arange(len(li))[::-1]
    ccap = np.bincount(ng.cap_node, weights=np.where(ng.cap_kind == 3, 0.0,
                                                     ng.cap_val),
                       minlength=ng.n)
    out["nodes"] = {
        "n": int(len(li)), "nc": int(ng.n),
        "x": b64(nl.node_x[g]), "y": b64(nl.node_y[g]), "z": b64(nzg),
        "l": b64(lay, "<i2"), "cm": b64(cm, "<i4"),
        "c": b64(ccap * FF),
        "names": "\n".join(nl.node_names[i] for i in g),
    }
    ndet = sum(len(ap["details"]) for ap in arcs)
    all_nu = ng.n * max(ndet, 1) <= 400000
    for ap, a in zip(arcs, nr.arcs):
        ap["drv"] = [int(npos[c]) for c in a.arc.drivers]
        for s in ap["sinks"]:
            s["node"] = int(npos[s["cnode"]])
        v = np.nan_to_num(a.v) * PS
        va, vb = v[ng.e_a], v[ng.e_b]
        ap["vlo"] = b64(ev.agg(np.minimum(va, vb), "min"))
        ap["vhi"] = b64(ev.agg(np.maximum(va, vb), "max"))
        ap["dv"] = b64(ev.agg(np.abs(va - vb)))
        ap["nv"] = b64(v)
        for j, dp in enumerate(ap["details"]):
            d = a.details[dp["sink_index"]]
            dp["cc"] = b64(ev.agg_caps(ng, d.contrib_c) * PS)
            u = d.R_kj
            ua, ub = u[ng.e_a], u[ng.e_b]
            dp["ulo"] = b64(ev.agg(np.minimum(ua, ub), "min"))
            dp["uhi"] = b64(ev.agg(np.maximum(ua, ub), "max"))
            dp["du"] = b64(ev.agg(np.abs(ua - ub)))
            if all_nu or j == 0:
                dp["nu"] = b64(u)
            dp["cgd"] = b64(ev.agg_caps(ng, np.where(
                ng.cap_kind == 0, d.contrib_c, 0.0)) * PS)
    if "powerres" in out:
        p = out["powerres"]
        for s in p.get("pins", []):
            s["node"] = int(npos[s["cnode"]])
        p["drv"] = [int(npos[c]) for c in ng.ports]
        if nr.power.ok:
            p["v"] = b64(np.nan_to_num(nr.power.ir_v))
    return out, (ev, shape, width)


def _pack_arc(run, nr, a, ev):
    ng = nr.graph
    rc = run["rc"]
    layers = run["layers"]
    nl = run["nl"]
    order = np.argsort(-np.nan_to_num(a.T, nan=-1.0))[:MAX_SINKS_VIEW]
    sinks = []
    pos_of = {}
    for j, k in enumerate(order):
        pos_of[int(k)] = j
        sinks.append({"name": a.sink_names[k], "cnode": int(a.sink_nodes[k]),
                      "T": _num(a.T[k] * PS), "d2m": _num(a.d2m[k] * PS),
                      "reff": _num(a.reff[k]), "open": bool(a.open[k])})
    ap = {"trans": a.trans, "drivers": a.driver_names,
          "load": _num(a.load * PS), "ctot": _num(a.ctot * FF),
          "sinks": sinks, "nsinks": len(a.sink_names),
          "worst": pos_of.get(a.worst, 0),
          "process": [dict((k, _num(v) if isinstance(v, float) else v)
                           for k, v in r.items())
                      for r in nr.process.get(a.trans, [])]}
    if ev is not None:
        ap["env"] = b64(ev.agg(a.env))
    dets = []
    for k in a.detail_order:
        d = a.details.get(k)
        if d is None:
            continue
        dp = {"sink": pos_of.get(k, -1), "sink_index": k, "name": d.name,
              "T": _num(d.T * PS), "reff": _num(d.reff)}
        cd = a.cls_delay[k]
        cr = a.cls_reff[k]
        dp["cls"] = [[rc.names[c], bool(rc.is_via[c]), _num(cd[c] * PS),
                      _num(cr[c])] for c in range(len(rc.names))
                     if cd[c] != 0 or cr[c] != 0]
        dp["capm"] = [[k2[0], k2[1], k2[2], _num(v * PS)] for k2, v in
                      sorted(cap_matrix(ng, layers.names,
                                        d.contrib_c).items(),
                             key=lambda kv: -kv[1])]
        dp["aggr"] = [[n, pw, _num(c * FF), _num(w * PS)] for n, pw, c, w in
                      aggressors(ng, nl, d.contrib_c)[:40]]
        top = top_elements(ng, d, 40)
        dp["top"] = [[nl.r_name[ng.e_glob[e]], rc.names[ng.e_cls[e]],
                      _num(d.contrib_r[e] * PS), _num(d.reff_r[e]),
                      _num(d.cur[e])] for e in top]
        dp["path"] = _pack_path(run, ng, a, d, ev)
        M = getattr(d, "M", None)
        if M is not None and hasattr(a, "pairs"):
            # [resistor class, layer pair code, delay ps]; sum = T
            r, g = np.nonzero(M)
            dp["M"] = [[int(ri), int(a.pairs[gi]), _num(M[ri, gi] * PS, 7)]
                       for ri, gi in zip(r, g)]
        cgnd = float(d.contrib_c[ng.cap_kind == 0].sum())
        csig = float(d.contrib_c[ng.cap_kind == 1].sum())
        cpow = float(d.contrib_c[ng.cap_kind == 2].sum())
        dp["csplit"] = [_num(cgnd * PS), _num(csig * PS), _num(cpow * PS)]
        if ev is not None:
            dp["cr"] = b64(ev.agg(d.contrib_r) * PS)
            dp["rr"] = b64(ev.agg(d.reff_r))
            dp["cur"] = b64(ev.agg(d.cur, "max"))
        dets.append(dp)
    ap["details"] = dets
    return ap


def _pack_power(run, nr, p, ev):
    rc = run["rc"]
    out = {"ok": bool(p.ok), "drivers": p.driver_names,
           "npins": len(p.sink_names)}
    if not p.ok:
        return out
    order = np.argsort(-np.nan_to_num(p.reff, nan=-1.0))[:MAX_SINKS_VIEW]
    out["pins"] = [{"name": p.sink_names[k], "cnode": int(p.sink_nodes[k]),
                    "reff": _num(p.reff[k]),
                    "v": _num(p.ir_v[p.sink_nodes[k]])} for k in order]
    out["cls_ir"] = [[rc.names[c], _num(p.cls_ir[c])]
                     for c in range(len(rc.names)) if p.cls_ir[c] != 0]
    if p.worst >= 0:
        cr = p.cls_reff[p.worst]
        out["worst"] = p.sink_names[p.worst]
        out["cls_reff"] = [[rc.names[c], _num(cr[c])]
                           for c in range(len(rc.names)) if cr[c] != 0]
    if ev is not None:
        out["ir_share"] = b64(ev.agg(p.ir_share))
        out["ir_cur"] = b64(ev.agg(p.ir_cur, "max"))
        if p.worst >= 0:
            out["rr"] = b64(ev.agg(p.details[p.worst].reff_r))
    return out


# ---------------------------------------------------------------------------

def _pack_signal_path(run, sp, evs):
    """One signal path: per net the current (fC per volt of swing) on
    the drawn segments and the main current path, the devices with the
    positions of their pins."""
    nl, rc, layers = run["nl"], run["rc"], run["layers"]
    nz = layers.node_z(nl, rc)

    def pt(node):
        return [_num(nl.node_x[node], 7), _num(nl.node_y[node], 7),
                _num(nz[node], 5)]
    nets = []
    for pn in sp.nets:
        e = {"net": pn.name, "role": pn.role, "trans": pn.trans,
             "q": _num(pn.q * 1e15), "ok": bool(pn.ok), "note": pn.note}
        ev = evs.get(pn.name)
        if pn.ok and pn.cur is not None and ev is not None and \
                len(pn.cur):
            e["cur"] = b64(ev.agg(pn.cur * 1e15, "max"))
            fl = np.zeros(len(pn.cur))
            fl[pn.path] = 1.0
            e["path"] = b64(ev.agg(fl, "max"), "u1")
            e["peak"] = _num(float(pn.cur.max()) * 1e15)
        elif pn.ok:
            e["note"] = "not drawn in the 3D view"
        nets.append(e)
    devs = []
    for d, share, series, k in sp.devices:
        devs.append({"name": d.name, "type": d.type,
                     "g": nl.nets[d.net["g"]], "d": nl.nets[d.net["d"]],
                     "s": nl.nets[d.net["s"]], "share": _num(share),
                     "series": bool(series), "stage": k,
                     "pts": dict((t, pt(d.node[t])) for t in ("d", "g", "s"))})
    return {"label": stage.label(nl, sp), "in": nl.nets[sp.inp],
            "out": nl.nets[sp.out], "trans": sp.trans,
            "stages": [{"in": nl.nets[x["inp"]], "out": nl.nets[x["out"]],
                        "trans": x["trans"], "devices": x["devices"],
                        "rails": x["rails"], "q": _num(x["q"] * 1e15)}
                       for x in sp.stages],
            "nets": nets, "devs": devs}


def pack_structure(st, bbox, cfg, layer_ok=None):
    sh = st.shapes(bbox=bbox, layer_ok=layer_ok, limit=cfg["max_view_polys"])
    via_re = re.compile(cfg["via_layers"])
    used = sorted(set(int(i) for i in sh["lid"]) |
                  set(int(p[0]) for p in sh["polys"]))
    lidx = dict((l, k) for k, l in enumerate(used))
    lays = []
    for l in used:
        nm = st.layer_name.get(l, "id%d" % l)
        z = st.layer_z(nm)
        lays.append({"name": nm, "id": l, "kind": st.layer_kind.get(l, ""),
                     "via": bool(via_re.match(nm)),
                     "zb": _num(z[0]) if z else None,
                     "zt": _num(z[1]) if z else None})
    li = np.array([lidx[int(i)] for i in sh["lid"]], dtype=np.int64)
    # tags of the shapes in view, renumbered
    tb, tp = sh["tag"], sh["ptag"]
    used_t = sorted(set(int(t) for t in tb if t >= 0) |
                    set(int(t) for t in tp if t >= 0))
    tnew = dict((t, k) for k, t in enumerate(used_t))
    tnew[-1] = -1
    tags = []
    for t in used_t:
        g = st.tags[t]
        tags.append({"k": g["kind"], "s": g["sub"], "net": g["net"],
                     "node": g["node"], "name": g["name"]})
    out = {"layers": lays, "nbox": int(len(li)),
           "l": b64(li, "<u2"),
           "x1": b64(sh["x1"]), "y1": b64(sh["y1"]), "z1": b64(sh["z1"]),
           "x2": b64(sh["x2"]), "y2": b64(sh["y2"]), "z2": b64(sh["z2"]),
           "polys": [{"l": lidx[p[0]], "z1": _num(p[1]), "z2": _num(p[2]),
                      "v": [_num(x, 7) for x in p[3].ravel()],
                      "t": tnew[int(tp[k])]}
                     for k, p in enumerate(sh["polys"])],
           "tags": tags,
           "t": b64(np.where(tb >= 0, np.searchsorted(
               np.asarray(used_t, dtype=np.int64), tb), -1), "<i4"),
           "truncated": sh["truncated"], "no_z": sh["no_z"],
           "dielectric": st.n_dielectric}
    # shapes of a layer drawn as another one (plotLayer / capLayer)
    ol = np.concatenate([sh["olid"], sh["polid"]]).astype(np.int64)
    dl = np.concatenate([sh["lid"], np.asarray(
        [p[0] for p in sh["polys"]], dtype=np.int64)]).astype(np.int64)
    if len(ol) and (ol != dl).any():
        al = sorted(set(int(i) for i in ol[ol != dl]))
        aidx = dict((i, k) for k, i in enumerate(al))
        out["alias"] = [{"name": st.layer_name.get(i, "id%d" % i), "id": i,
                         "how": (st.layer_draw.get(i) or (None, None))[1] or
                         "name",
                         "own": bool(st.own_z and st.layer_z(
                             st.layer_name.get(i, "id%d" % i)) is not None)}
                        for i in al]
        out["o"] = b64(np.array([aidx[int(a)] if a != d else -1
                                 for a, d in zip(ol, dl)],
                                dtype=np.int64), "<i2")
    return out, sh


def view_bbox(runs_nets, margin):
    xs, ys = [], []
    for run, nets in runs_nets:
        nl = run["nl"]
        for nr in nets:
            g = nr.graph.gnodes
            x, y = nl.node_x[g], nl.node_y[g]
            m = np.isfinite(x) & np.isfinite(y)
            if m.any():
                xs += [x[m].min(), x[m].max()]
                ys += [y[m].min(), y[m].max()]
    if not xs:
        return None
    return (min(xs) - margin, min(ys) - margin, max(xs) + margin,
            max(ys) + margin)


def pack_diff(diff):
    arcs = []
    for d in diff["arcs"][:300]:
        t = d.tiles
        arcs.append({
            "net": d.net, "trans": d.trans, "sink": d.sink,
            "Ta": _num(d.T_a * PS), "Tb": _num(d.T_b * PS),
            "dT": _num(d.dT * PS), "reffa": _num(d.reff_a),
            "reffb": _num(d.reff_b),
            "sinks": [[s["sink"], _num(s["T_a"] * PS), _num(s["T_b"] * PS)]
                      for s in sorted(d.sinks, key=lambda s: -abs(
                          s["T_b"] - s["T_a"]))[:50]],
            "rcls": [[k, _num(a * PS), _num(b * PS), _num(v * PS)]
                     for k, a, b, v in d.by_rclass],
            "rreff": [[k, _num(a), _num(b), _num(v)]
                      for k, a, b, v in d.reff_by_rclass],
            "cap": [[k, _num(a * PS), _num(b * PS), _num(v * PS)]
                    for k, a, b, v in d.by_cap[:40]],
            "tiles": None if t is None else {
                "x0": t["x0"], "y0": t["y0"], "ts": t["ts"], "nx": t["nx"],
                "ny": t["ny"], "dr": b64(t["dr"].ravel() * PS),
                "dc": b64(t["dc"].ravel() * PS),
                "ur": _num(t["unplaced_r"] * PS),
                "uc": _num(t["unplaced_c"] * PS)},
        })
    nets = [dict((k, _num(v * FF) if k.startswith("c") else v)
                 for k, v in n.items()) for n in diff["nets"]]
    return {"arcs": arcs, "nets": nets}


def coupling_table(run, victims):
    """Capacitance of every victim net summed per (victim layer,
    aggressor net, aggressor layer), ground as aggressor 'GND', with the
    delay cost at the victim's slowest sink (none for power nets; the page
    shows power nets as victims on request)."""
    nl, layers = run["nl"], run["layers"]
    names = []
    nidx = {}

    def ni(name):
        i = nidx.get(name)
        if i is None:
            i = len(names)
            names.append(name)
            nidx[name] = i
        return i
    cols = {"vn": [], "vl": [], "an": [], "al": [], "c": [], "d": []}
    pw = {}
    L = len(layers.names) + 2
    for nr in victims:
        ng = nr.graph
        if len(ng.cap_val) == 0:
            continue
        if ng.is_power:
            pw[nr.name] = True
        a = worst_arc(nr)
        w = a.details[a.worst].contrib_c if a is not None else None
        m = ng.cap_kind != 3
        gnd = ng.cap_kind == 0
        vl = ng.cap_lown + 1
        al = np.where(gnd, 0, ng.cap_loth + 1)
        an = np.where(gnd, -1, ng.cap_aggr) + 1
        key = ((an * L) + al) * L + vl
        uk, first, inv = np.unique(key[m], return_index=True,
                                   return_inverse=True)
        c = np.bincount(inv, weights=ng.cap_val[m])
        dsum = np.bincount(inv, weights=w[m]) if w is not None else None
        vi = ni(nr.name)
        for j, k in enumerate(uk):
            k = int(k)
            v_l = k % L - 1
            a_l = (k // L) % L - 1
            a_n = k // (L * L) - 1
            if a_n < 0:
                aname = "GND"
            else:
                aname = nl.nets[a_n]
                pw[aname] = bool(ng.cap_kind[np.nonzero(m)[0][first[j]]] == 2)
            cols["vn"].append(vi)
            cols["vl"].append(v_l)
            cols["an"].append(ni(aname))
            cols["al"].append(a_l)
            cols["c"].append(_num(c[j] * FF, 5))
            cols["d"].append(_num(dsum[j] * PS, 5) if dsum is not None
                             else None)
    cols["names"] = names
    cols["power"] = [pw.get(n, False) for n in names]
    cols["layers"] = list(layers.names)
    return cols


def _grouping(cfg):
    return {"merge": [[k, list(v)] for k, v in cfg["layer_merge"].items()],
            "cap": [[k, list(v)] for k, v in cfg["cap_groups"].items()]}


def build(runs, cfg, spec, structure=None, diff=None, title="",
          inputs=None, summary=None, compare=None, structure_ds=None,
          structures=None):
    """runs: list of (label, run); a run may carry its own settings
    (run["cfg"], a comparison), else cfg.  structure: one structure for
    the runs in structure_ds (default all); structures: else one per
    run (None: no structure; the same object is packed once).  Returns
    the data dict for the page: data["structures"] holds the packed
    structures, ds["st"] the index of a dataset's one (-1: none)."""
    data = {"meta": {"title": title, "created": time.strftime(
        "%Y-%m-%d %H:%M:%S"), "inputs": inputs or [],
        "miller_factor": cfg["miller_factor"],
        "path_vdd": cfg["path_vdd"], "path_slew": cfg["path_slew"],
        "path_pin_cap": cfg["path_pin_cap"],
        "path_port_load": cfg["path_port_load"],
        "driver_res": cfg["driver_res"], "summary": summary or "",
        "view_scale": [cfg["view_x_scale"], cfg["view_y_scale"],
                       cfg["view_z_scale"]],
        "view_edges": cfg["view_edges"], "view_select": cfg["view_select"],
        "view_select_color": cfg["view_select_color"],
        "grouping": _grouping(cfg),
        "colors": {"layer": [[k, v] for k, v in
                             cfg["layer_colors"].items()],
                   "net": [[k, v] for k, v in cfg["net_colors"].items()]},
        "process_sigma": cfg["process_sigma"],
        "params": dict((k, cfg[k]) for k in HELP_PARAMS),
        "param_help": dict((k, config.setting_help(k)) for k in
                           HELP_PARAMS + ("layer_merge", "cap_groups",
                                          "process_sigma")),
        "cmd": os.environ.get("NETLIST_VIEWER_BIN") or
        "python -m netlist_viewer"},
        "datasets": [], "structures": [], "diff": None, "quality": []}
    layers = runs[0][1]["layers"]
    data["layers"] = [{"name": n, "zb": _num(layers.zb[i]),
                       "zt": _num(layers.zt[i]),
                       "via": bool(layers.is_via[i]),
                       "known": bool(layers.known_z[i]),
                       "zsrc": layers.z_src.get(n, ""),
                       "ground": bool(layers.is_ground[i])}
                      for i, n in enumerate(layers.names)]
    view = []
    forced = None
    if diff is not None and not spec.nets:
        forced = set()
        for d in diff["arcs"][:cfg["view_nets"]]:
            forced.add(d.net)
    sig_paths = []
    if structures is None:
        sd = set(range(len(runs)) if structure_ds is None else structure_ds)
        structures = [structure if k in sd else None
                      for k in range(len(runs))]
    if spec.no3d:
        structures = [None] * len(runs)
    for label, run in runs:
        rcfg = run.get("cfg") or cfg
        nets = choose_view_nets(run["results"], rcfg, spec,
                                run.get("view_forced", forced))
        nets = nets + _aggressor_nets(run, nets, rcfg)
        if spec.no3d:
            nets = []
        try:
            paths, notes, topo = stage.find_paths(run, rcfg)
        except Exception as e:          # pragma: no cover - keep the page
            paths, notes, topo = [], ["signal paths failed: %s" % e], None
        have = set(id(n) for n in nets)
        by_net = dict((r.net, r) for r in run["results"])
        for sp in paths:
            for pn in sp.nets:
                r = by_net.get(pn.net)
                if r is not None and id(r) not in have and pn.ok:
                    have.add(id(r))
                    nets.append(r)
        sig_paths.append((paths, notes, topo))
        view.append((run, nets))
    # each structure once, cut to the view of the runs read with it
    uniq = []
    for k, st in enumerate(structures):
        if st is None:
            continue
        for u in uniq:
            if u[0] is st:
                u[1].append(k)
                break
        else:
            uniq.append((st, [k]))
    sidx_of = [None] * len(runs)
    st_of = [-1] * len(runs)
    lok = None
    if spec.layers is not None:
        lset = set(x.lower() for x in spec.layers)
        lok = lambda nm: nm.lower() in lset
    for i, (st, ks) in enumerate(uniq):
        scfg = runs[ks[0]][1].get("cfg") or cfg
        bbox = view_bbox([view[k] for k in ks], scfg["struct_margin"])
        if spec.bbox is not None and bbox is not None:
            bbox = (max(bbox[0], spec.bbox[0]), max(bbox[1], spec.bbox[1]),
                    min(bbox[2], spec.bbox[2]), min(bbox[3], spec.bbox[3]))
        pk, sh = pack_structure(st, bbox, scfg, lok)
        sidx = geometry.ShapeIndex(sh, st.layer_name, st.tags)
        snets = sidx.nets()
        if snets:
            nn = set()
            for k in ks:
                nn.update(n.lower() for n in runs[k][1]["nl"].nets)
            sidx.use_net = bool(snets & nn)
        pk["use_net"] = sidx.use_net
        pk["file"] = getattr(st, "path", "") or ""
        pk["ds"] = ks
        data["structures"].append(pk)
        for k in ks:
            sidx_of[k] = sidx
            st_of[k] = i
    report_n = cfg.get("report_nets", 50)
    sheet = {}
    for k_ds, ((label, run), (_, vnets), (paths, pnotes, topo)) in \
            enumerate(zip(runs, view, sig_paths)):
        rc = run["rc"]
        cfg_ds = cfg
        cfg = run.get("cfg") or cfg_ds
        sidx_ds = sidx_of[k_ds]
        evs = {}
        ds = {"label": label, "file": run["nl"].path,
              "lnames": list(run["layers"].names),
              "rclasses": rc.names, "rvia": [bool(v) for v in rc.is_via],
              "grouping": _grouping(cfg),
              "present": sorted(run["layers"].present) if hasattr(
                  run["layers"], "present") else None,
              "nets": [], "portfolio": [], "power": [],
              "st": st_of[k_ds]}
        vset = set(id(n) for n in vnets)
        mapping = {}
        faces_stat = []
        first = set(id(n) for n in choose_view_nets(
            run["results"], cfg, spec, run.get("view_forced", forced)))
        aset = vset - first
        sig = sorted([r for r in run["results"] if r.metrics],
                     key=lambda r: -r.metrics.get("T_ps", 0.0))
        rep = set(id(r) for r in sig[:report_n]) | vset
        for nr in run["results"]:
            if nr.metrics:
                m = dict((k, _num(v) if not isinstance(v, str) else v)
                         for k, v in nr.metrics.items())
                m["net"] = nr.name
                m["necks"] = len(nr.necks)
                ds["portfolio"].append(m)
            if nr.power is not None and nr.power.ok:
                p = nr.power
                ds["power"].append({"net": nr.name,
                                    "pins": len(p.sink_names),
                                    "max_reff": _num(np.nanmax(p.reff))
                                    if np.isfinite(p.reff).any() else None,
                                    "worst": p.sink_names[p.worst]
                                    if p.worst >= 0 else ""})
            if id(nr) not in rep and not (nr.power is not None and
                                          id(nr) in vset):
                continue
            pk, extra = pack_net(run, nr, cfg, spec, sidx_ds,
                                 id(nr) in vset)
            pk["role"] = "aggressor" if id(nr) in aset else "view"
            if extra is not None:
                evs[nr.name] = extra[0]
            if extra is not None and sidx_ds is not None:
                ev, shape, width = extra
                ng = nr.graph
                segL = ev.agg(np.nan_to_num(rc.length[ng.e_glob]))
                for ci in np.unique(ev.cls):
                    msk = ev.cls == ci
                    e = mapping.setdefault(rc.names[ci], {
                        "length": 0.0, "mapped_length": 0.0, "count": 0,
                        "mapped": 0})
                    if rc.is_via[ci]:
                        e["count"] += int(msk.sum())
                        e["mapped"] += int((msk & (shape >= 0)).sum())
                    else:
                        e["length"] += float(segL[msk].sum())
                        e["mapped_length"] += float(
                            segL[msk & (shape >= 0)].sum())
                fc = pk.get("faces")
                if fc is not None and "cover" in fc:
                    cc = float(ng.cap_val[(ng.cap_kind == 1) |
                                          (ng.cap_kind == 2)].sum())
                    faces_stat.append((cc, fc["cover"][0], fc["cover"][1]))
                # per resistor width from its segment, for the sheet
                # resistance estimate and the neck table
                wseg = np.full(ev.nseg, np.nan)
                wseg[ev.sel] = width
                wel = wseg[ev.lab]
                allr = np.arange(len(ng.e_r))
                for nm, v in geometry.sheet_estimate(rc, ng, allr,
                                                     wel).items():
                    e = sheet.setdefault((label, nm), [[], 0, []])
                    e[0].append(v[0])
                    e[1] += v[1]
                    e[2].append(v[2])
                for n in pk["necks"]:
                    w = wel[n["edge"]]
                    if np.isfinite(w):
                        n["width"] = _num(w)
            ds["nets"].append(pk)
        victims = [r for r in run["results"] if id(r) in rep]
        byc = sorted([r for r in run["results"] if r.metrics],
                     key=lambda r: -r.metrics.get("ctot_fF", 0) *
                     r.metrics.get("cc_ratio", 0))
        for r in byc[:cfg["matrix_nets"]]:
            if id(r) not in rep:
                victims.append(r)
        victims += [r for r in run["results"]
                    if r.graph.is_power and id(r) not in rep]
        ds["coupling"] = coupling_table(run, victims)
        ds["paths"] = [_pack_signal_path(run, sp, evs) for sp in paths]
        ds["path_notes"] = pnotes
        if topo is not None:
            ds["rails"] = [[nm, topo.roles[i]] for i, nm in
                           enumerate(run["nl"].nets)
                           if topo.roles[i] != stage.SIG]
        data["datasets"].append(ds)
        data["quality"].append({"label": label, "rows": quality.check_run(
            run, label, cfg, run.get("structure", structures[k_ds]),
            mapping if sidx_ds is not None else None, faces_stat)})
        cfg = cfg_ds
    data["sheet"] = [[lab, nm, _num(np.median(v[0])), v[1],
                      _num(np.median(v[2]))]
                     for (lab, nm), v in sorted(sheet.items())]
    if diff is not None:
        data["diff"] = pack_diff(diff)
    data["compare"] = compare
    return data


# The JavaScript of the page (three.js, plotly.js and the page script) is
# kept in .txt files: mail services such as Gmail refuse .js files, also
# inside .tar.gz / .zip archives, and the files are only read as text and
# embedded in the HTML.
def write_html(path, data):
    def asset(name):
        with io.open(os.path.join(ASSETS, name), "r", encoding="ascii") as f:
            return f.read()
    js = json.dumps(data, ensure_ascii=True, separators=(",", ":"),
                    allow_nan=False)
    js = js.replace("</", "<\\/")
    page = asset("template.html")
    title = data["meta"].get("title") or "netlist viewer"
    title = (title.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;"))
    parts = {
        "@@TITLE@@": title,
        "@@CSS@@": asset("viewer.css"),
        "@@THREE@@": asset("three_bundle_js.txt"),
        "@@PLOTLY@@": asset("plotly_min_js.txt"),
        "@@DATA@@": js,
        "@@APP@@": asset("viewer_app_js.txt"),
    }
    out = []
    pos = 0
    for m in re.finditer(r"@@[A-Z]+@@", page):
        out.append(page[pos:m.start()])
        out.append(parts.get(m.group(0), m.group(0)))
        pos = m.end()
    out.append(page[pos:])
    text = "".join(out)
    text.encode("ascii")
    with io.open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(text)
    return len(text)
