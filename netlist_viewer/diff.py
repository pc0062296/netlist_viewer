"""Version diff: where does the delay difference between two netlists of
the same design come from?

Both netlists are analyzed on their own.  For every matched arc (net,
transition, sink name) the difference

    dT = T_B - T_A

is split exactly in three independent ways, each summing to dT:

  * by resistor class  (sum of R_e i_e(k) i_e(C) per layer / via class)
  * by capacitance     (sum of c_j R_kj per ground layer / aggressor net)
  * by region          (the same R view on a grid of tiles)

The split is an accounting of the two decompositions (B minus A), not a
causal attribution: a change in one place shifts currents elsewhere too.
"""

import math

import numpy as np

from .analysis import sink_detail
from .rcnet import CAP_GND, CAP_POW, CAP_SELF, CAP_SIG


def cap_categories(ng, nl, layer_names):
    cats = []
    for i in range(len(ng.cap_val)):
        k = ng.cap_kind[i]
        if k == CAP_GND:
            l = ng.cap_lown[i]
            cats.append("gnd:" + (layer_names[l] if l >= 0 else "?"))
        elif k == CAP_SIG:
            cats.append("cc:" + nl.nets[ng.cap_aggr[i]])
        elif k == CAP_POW:
            cats.append("cc_pwr:" + nl.nets[ng.cap_aggr[i]])
        else:
            cats.append(None)
    return cats


def _by_name(names, values):
    out = {}
    for n, v in zip(names, values):
        if n is None:
            continue
        out[n] = out.get(n, 0.0) + float(v)
    return out


class DiffArc(object):
    pass


def diff_runs(run_a, run_b, cfg):
    """run_*: dict with keys nl, layers, rc, results (list of NetResult).
    Returns a dict with 'arcs' (list of DiffArc, largest |dT| first) and
    'nets' (per net capacitance / resistance summary)."""
    ra = dict((r.name, r) for r in run_a["results"])
    rb = dict((r.name, r) for r in run_b["results"])
    out_arcs = []
    nets = []
    for name in sorted(set(ra) & set(rb)):
        na, nb = ra[name], rb[name]
        ga, gb = na.graph, nb.graph
        ca, cb = ga.cap_totals(), gb.cap_totals()
        nets.append({"net": name, "power": ga.is_power,
                     "ctot_a": sum(ca[:3]), "ctot_b": sum(cb[:3]),
                     "cg_a": ca[0], "cg_b": cb[0],
                     "cc_a": ca[1] + ca[2], "cc_b": cb[1] + cb[2],
                     "res_a": len(ga.e_r), "res_b": len(gb.e_r)})
        arcs_a = dict((a.trans, a) for a in na.arcs)
        for b_arc in nb.arcs:
            a_arc = arcs_a.get(b_arc.trans)
            if a_arc is None:
                continue
            ia = dict((s, k) for k, s in enumerate(a_arc.sink_names))
            common = [(ia[s], k, s) for k, s in enumerate(b_arc.sink_names)
                      if s in ia and not a_arc.open[ia[s]] and
                      not b_arc.open[k]]
            if not common:
                continue
            rows = []
            for ka, kb, s in common:
                rows.append({"sink": s, "T_a": float(a_arc.T[ka]),
                             "T_b": float(b_arc.T[kb]),
                             "d2m_a": float(a_arc.d2m[ka]),
                             "d2m_b": float(b_arc.d2m[kb])})
            # focus: the sink with the largest |dT|
            j = int(np.argmax([abs(r["T_b"] - r["T_a"]) for r in rows]))
            ka, kb, s = common[j]
            da = sink_detail(ga, a_arc, ka, cfg)
            db = sink_detail(gb, b_arc, kb, cfg)
            d = DiffArc()
            d.net = name
            d.trans = b_arc.trans
            d.sink = s
            d.sinks = rows
            d.T_a, d.T_b = da.T, db.T
            d.reff_a, d.reff_b = da.reff, db.reff
            d.dT = db.T - da.T
            rca, rcb = run_a["rc"], run_b["rc"]
            ra_cls = _by_name([rca.names[c] for c in ga.e_cls], da.contrib_r)
            rb_cls = _by_name([rcb.names[c] for c in gb.e_cls], db.contrib_r)
            d.by_rclass = _delta(ra_cls, rb_cls)
            rra = _by_name([rca.names[c] for c in ga.e_cls], da.reff_r)
            rrb = _by_name([rcb.names[c] for c in gb.e_cls], db.reff_r)
            d.reff_by_rclass = _delta(rra, rrb)
            cat_a = cap_categories(ga, run_a["nl"], run_a["layers"].names)
            cat_b = cap_categories(gb, run_b["nl"], run_b["layers"].names)
            d.by_cap = _delta(_by_name(cat_a, da.contrib_c),
                              _by_name(cat_b, db.contrib_c))
            d.tiles = _tiles(run_a, ga, da, run_b, gb, db, cfg)
            out_arcs.append(d)
    out_arcs.sort(key=lambda d: -abs(d.dT))
    return {"arcs": out_arcs, "nets": nets}


def _delta(a, b):
    rows = []
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k, 0.0), b.get(k, 0.0)
        rows.append((k, va, vb, vb - va))
    rows.sort(key=lambda r: -abs(r[3]))
    return rows


def _elem_mid(run, ng):
    nl = run["nl"]
    g = ng.e_glob
    x = 0.5 * (nl.node_x[nl.r_a[g]] + nl.node_x[nl.r_b[g]])
    y = 0.5 * (nl.node_y[nl.r_a[g]] + nl.node_y[nl.r_b[g]])
    return x, y


def _tiles(run_a, ga, da, run_b, gb, db, cfg):
    xa, ya = _elem_mid(run_a, ga)
    xb, yb = _elem_mid(run_b, gb)
    cxa, cya = ga.cx[ga.cap_node], ga.cy[ga.cap_node]
    cxb, cyb = gb.cx[gb.cap_node], gb.cy[gb.cap_node]
    xs = np.concatenate([xa, xb, cxa, cxb])
    ys = np.concatenate([ya, yb, cya, cyb])
    ok = np.isfinite(xs) & np.isfinite(ys)
    if not ok.any():
        return None
    x0, x1 = float(xs[ok].min()), float(xs[ok].max())
    y0, y1 = float(ys[ok].min()), float(ys[ok].max())
    span = max(x1 - x0, y1 - y0, 1e-6)
    ts = cfg["diff_tile"]
    if ts == "auto":
        raw = span / 24.0
        e = 10.0 ** math.floor(math.log10(raw))
        ts = min((m * e for m in (1, 2, 2.5, 5, 10) if m * e >= raw),
                 default=raw)
    ts = float(ts)
    nx = int(math.floor((x1 - x0) / ts)) + 1
    ny = int(math.floor((y1 - y0) / ts)) + 1
    if nx * ny > 250000:
        f = math.sqrt(nx * ny / 250000.0)
        ts *= f
        nx = int(math.floor((x1 - x0) / ts)) + 1
        ny = int(math.floor((y1 - y0) / ts)) + 1

    def grid(x, y, w, sign):
        g = np.zeros((ny, nx))
        m = np.isfinite(x) & np.isfinite(y)
        ix = np.clip(((x[m] - x0) / ts).astype(int), 0, nx - 1)
        iy = np.clip(((y[m] - y0) / ts).astype(int), 0, ny - 1)
        np.add.at(g, (iy, ix), sign * w[m])
        unplaced = float(sign * w[~m].sum())
        return g, unplaced

    ra, ua = grid(xa, ya, da.contrib_r, -1.0)
    rb, ub = grid(xb, yb, db.contrib_r, 1.0)
    ca, va = grid(cxa, cya, da.contrib_c, -1.0)
    cb, vb = grid(cxb, cyb, db.contrib_c, 1.0)
    return {"x0": x0, "y0": y0, "ts": ts, "nx": nx, "ny": ny,
            "dr": ra + rb, "dc": ca + cb, "unplaced_r": ua + ub,
            "unplaced_c": va + vb}
