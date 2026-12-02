"""Pack analysis results into one self-contained HTML file (three.js 3D
view + plotly charts, all libraries embedded: works offline)."""

import base64
import io
import json
import os
import re
import time

import numpy as np

from . import geometry
from .report import PS, FF, aggressors, cap_matrix, top_elements, worst_arc

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
MAX_SINKS_VIEW = 2000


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

    def __init__(self, nets=None, bbox=None, layers=None, min_share=0.0):
        self.nets = nets            # regex or None
        self.bbox = bbox            # (x1, y1, x2, y2) or None
        self.layers = layers        # set of canonical names or None
        self.min_share = min_share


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
    zm = np.append(0.5 * (lay.zb + lay.zt), 0.0)
    la = rc.node_canon[nl.r_a[g]]
    lb = rc.node_canon[nl.r_b[g]]
    cls_layer = np.array([lay.index.get(n, -1) for n in rc.names] + [-1],
                         dtype=np.int64)
    cl = cls_layer[ng.e_cls[sel]]
    la = np.where(la >= 0, la, cl)
    lb = np.where(lb >= 0, lb, cl)
    za = zm[la]
    zb = zm[lb]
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


def _pack_caps(run, nr, cfg, spec, ev):
    """Coupling capacitors of a net for the 3D view, summed per (victim
    node, aggressor node): end points, value, aggressor, layers, and the
    delay cost for every embedded sink."""
    nl, rc, layers = run["nl"], run["rc"], run["layers"]
    ng = nr.graph
    m = (ng.cap_kind == 1) | (ng.cap_kind == 2)
    idx = np.nonzero(m)[0]
    if len(idx) == 0:
        return None
    vic = ng.cap_node[idx]
    oth = ng.cap_other[idx]
    key = vic * (len(nl.node_names) + 1) + oth
    uniq, first, inv = np.unique(key, return_index=True, return_inverse=True)
    val = np.bincount(inv, weights=ng.cap_val[idx])
    score = val / max(val.max(), 1e-300)
    dets = []
    for a in nr.arcs:
        for k in a.detail_order:
            d = a.details.get(k)
            if d is not None:
                w = np.bincount(inv, weights=d.contrib_c[idx])
                dets.append((a, k, w))
                mx = np.abs(w).max()
                if mx > 0:
                    score = np.maximum(score, np.abs(w) / mx)
    g0 = idx[first]                      # one capacitor side per group
    vx, vy = ng.cx[vic[first]], ng.cy[vic[first]]
    ok = np.isfinite(vx) & np.isfinite(vy)
    if spec.bbox is not None:
        x1, y1, x2, y2 = spec.bbox
        ok &= (vx >= x1) & (vx <= x2) & (vy >= y1) & (vy <= y2)
    sel = np.nonzero(ok)[0]
    if len(sel) > cfg["max_view_caps"]:
        sel = np.sort(sel[np.argsort(-score[sel])[:cfg["max_view_caps"]]])
    if len(sel) == 0:
        return None
    zm = np.append(0.5 * (layers.zb + layers.zt), np.nan)
    lv = ng.cap_lown[g0][sel]
    lv = np.where(lv >= 0, lv, ng.clayer[vic[first][sel]])
    la = ng.cap_loth[g0][sel]
    o = oth[first][sel]
    la = np.where(la >= 0, la, rc.node_canon[o])
    vz = zm[lv]
    vz = np.where(np.isfinite(vz), vz, 0.0)
    ox, oy = nl.node_x[o], nl.node_y[o]
    oz = zm[la]
    nopos = ~(np.isfinite(ox) & np.isfinite(oy))
    ox = np.where(nopos, vx[sel], ox)
    oy = np.where(nopos, vy[sel], oy)
    oz = np.where(np.isfinite(oz), oz, vz + 0.05)
    aggr = ng.cap_aggr[g0][sel]
    names = sorted(set(nl.nets[a] for a in aggr))
    nidx = dict((n, i) for i, n in enumerate(names))
    out = {"n": int(len(sel)),
           "x1": b64(vx[sel]), "y1": b64(vy[sel]), "z1": b64(vz),
           "x2": b64(ox), "y2": b64(oy), "z2": b64(oz),
           "c": b64(val[sel] * FF),
           "pw": b64((ng.cap_kind[g0][sel] == 2).astype(np.uint8), "u1"),
           "a": b64(np.array([nidx[nl.nets[a]] for a in aggr]), "<u2"),
           "lv": b64(lv, "<i2"), "la": b64(la, "<i2"),
           "names": names, "nopos": int(nopos.sum())}
    return out, sel, dets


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
            0.5 * (y1 + y2), rc.is_via[cls])
    L = np.hypot(x2 - x1, y2 - y1)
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
    cp = _pack_caps(run, nr, cfg, spec, ev)
    if cp is not None:
        out["cc"], csel, cdets = cp
        for ap, a in zip(arcs, nr.arcs):
            for dp in ap["details"]:
                for a2, k2, w in cdets:
                    if a2 is a and k2 == dp["sink_index"]:
                        dp["ccw"] = b64(w[csel] * PS)
    okn = np.isfinite(ng.cx) & np.isfinite(ng.cy)
    if cfg["view_merge"]:
        # keep branch points, chain ends and pins; the capacitance of the
        # other nodes is shown on the wire segments
        deg = np.bincount(np.concatenate([ng.e_a, ng.e_b]), minlength=ng.n)
        keepn = deg != 2
        sp = [c for c, _, _ in ng.pins] + list(ng.ports)
        for a in nr.arcs:
            sp += [int(c) for c in a.arc.drivers] + \
                [int(c) for c in a.sink_nodes]
        keepn[np.asarray(sp, dtype=np.int64)] = True
        okn &= keepn
    nidx = np.nonzero(okn)[0]
    npos = np.full(ng.n, -1, dtype=np.int64)
    npos[nidx] = np.arange(len(nidx))
    zm = np.append(0.5 * (layers.zb + layers.zt), 0.0)
    ccap = np.bincount(ng.cap_node, weights=np.where(ng.cap_kind == 3, 0.0,
                                                     ng.cap_val),
                       minlength=ng.n)
    out["nodes"] = {
        "n": int(len(nidx)),
        "x": b64(ng.cx[nidx]), "y": b64(ng.cy[nidx]),
        "z": b64(zm[ng.clayer[nidx]]),
        "c": b64(ccap[nidx] * FF),
        "names": "\n".join(nl.node_names[i] for i in ng.rep_global[nidx]),
    }
    for ap, a in zip(arcs, nr.arcs):
        ap["drv"] = [int(npos[c]) for c in a.arc.drivers]
        for s in ap["sinks"]:
            s["node"] = int(npos[s["cnode"]])
        for dp in ap["details"]:
            d = a.details[dp["sink_index"]]
            dp["cc"] = b64(ev.agg_caps(ng, d.contrib_c) * PS)
            dp["cgd"] = b64(ev.agg_caps(ng, np.where(
                ng.cap_kind == 0, d.contrib_c, 0.0)) * PS)
    if "powerres" in out:
        p = out["powerres"]
        for s in p.get("pins", []):
            s["node"] = int(npos[s["cnode"]])
        p["drv"] = [int(npos[c]) for c in ng.ports]
        if nr.power.ok:
            p["v"] = b64(nr.power.ir_v[nidx])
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
    out = {"layers": lays, "nbox": int(len(li)),
           "l": b64(li, "<u2"),
           "x1": b64(sh["x1"]), "y1": b64(sh["y1"]), "z1": b64(sh["z1"]),
           "x2": b64(sh["x2"]), "y2": b64(sh["y2"]), "z2": b64(sh["z2"]),
           "polys": [{"l": lidx[p[0]], "z1": _num(p[1]), "z2": _num(p[2]),
                      "v": [_num(x, 7) for x in p[3].ravel()]}
                     for p in sh["polys"]],
           "truncated": sh["truncated"], "no_z": sh["no_z"]}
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


def build(runs, cfg, spec, structure=None, diff=None, title="",
          inputs=None, summary=None):
    """runs: list of (label, run).  Returns the data dict for the page."""
    data = {"meta": {"title": title, "created": time.strftime(
        "%Y-%m-%d %H:%M:%S"), "inputs": inputs or [],
        "miller_factor": cfg["miller_factor"],
        "driver_res": cfg["driver_res"], "summary": summary or ""},
        "datasets": [], "structure": None, "diff": None}
    layers = runs[0][1]["layers"]
    data["layers"] = [{"name": n, "zb": _num(layers.zb[i]),
                       "zt": _num(layers.zt[i]),
                       "via": bool(layers.is_via[i]),
                       "known": bool(layers.known_z[i])}
                      for i, n in enumerate(layers.names)]
    view = []
    forced = None
    if diff is not None and not spec.nets:
        forced = set()
        for d in diff["arcs"][:cfg["view_nets"]]:
            forced.add(d.net)
    for label, run in runs:
        nets = choose_view_nets(run["results"], cfg, spec, forced)
        nets = nets + _aggressor_nets(run, nets, cfg)
        view.append((run, nets))
    sidx = None
    sh = None
    if structure is not None:
        bbox = view_bbox(view, cfg["struct_margin"])
        if spec.bbox is not None and bbox is not None:
            bbox = (max(bbox[0], spec.bbox[0]), max(bbox[1], spec.bbox[1]),
                    min(bbox[2], spec.bbox[2]), min(bbox[3], spec.bbox[3]))
        lok = None
        if spec.layers is not None:
            lset = set(x.lower() for x in spec.layers)
            lok = lambda nm: nm.lower() in lset
        data["structure"], sh = pack_structure(structure, bbox, cfg, lok)
        sidx = geometry.ShapeIndex(sh, structure.layer_name)
    report_n = cfg.get("report_nets", 50)
    sheet = {}
    for (label, run), (_, vnets) in zip(runs, view):
        rc = run["rc"]
        ds = {"label": label, "file": run["nl"].path,
              "rclasses": rc.names, "rvia": [bool(v) for v in rc.is_via],
              "nets": [], "portfolio": [], "power": []}
        vset = set(id(n) for n in vnets)
        first = set(id(n) for n in choose_view_nets(run["results"], cfg,
                                                    spec, forced))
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
            pk, extra = pack_net(run, nr, cfg, spec, sidx, id(nr) in vset)
            pk["role"] = "aggressor" if id(nr) in aset else "view"
            if extra is not None and sidx is not None:
                ev, shape, width = extra
                ng = nr.graph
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
        data["datasets"].append(ds)
    data["sheet"] = [[lab, nm, _num(np.median(v[0])), v[1],
                      _num(np.median(v[2]))]
                     for (lab, nm), v in sorted(sheet.items())]
    if diff is not None:
        data["diff"] = pack_diff(diff)
    return data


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
        "@@THREE@@": asset("three.bundle.js"),
        "@@PLOTLY@@": asset("plotly.min.js"),
        "@@DATA@@": js,
        "@@APP@@": asset("viewer.js"),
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
