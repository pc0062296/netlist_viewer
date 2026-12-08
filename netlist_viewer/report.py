"""Text summary and CSV tables of an analysis run."""

import csv
import os

import numpy as np

from .rcnet import CAP_GND, CAP_POW, CAP_SELF

PS = 1e12
FF = 1e15


# ---------------------------------------------------------------------------
# shared summaries (also used by the viewer)
# ---------------------------------------------------------------------------

def cap_matrix(ng, layer_names, weights=None):
    """{(victim layer, aggressor layer or 'GND', kind): value}.  Without
    weights the capacitance (F), with weights (per capacitor side) e.g.
    the delay contributions."""
    out = {}
    vals = ng.cap_val if weights is None else weights
    for i in range(len(vals)):
        k = ng.cap_kind[i]
        if k == CAP_SELF:
            continue
        lo = ng.cap_lown[i]
        v = layer_names[lo] if lo >= 0 else "?"
        if k == CAP_GND:
            a = "GND"
        else:
            la = ng.cap_loth[i]
            a = layer_names[la] if la >= 0 else "?"
        key = (v, a, ("gnd", "cc", "cc_pwr")[k])
        out[key] = out.get(key, 0.0) + float(vals[i])
    return out


def aggressors(ng, nl, weights=None):
    """[(net, is_power, C (F), weight sum)] largest C first."""
    agg = {}
    m = (ng.cap_aggr >= 0) & (ng.cap_kind != CAP_SELF)
    for i in np.nonzero(m)[0]:
        a = int(ng.cap_aggr[i])
        e = agg.setdefault(a, [0.0, 0.0, ng.cap_kind[i] == CAP_POW])
        e[0] += float(ng.cap_val[i])
        if weights is not None:
            e[1] += float(weights[i])
    rows = [(nl.nets[a], bool(v[2]), v[0], v[1]) for a, v in agg.items()]
    rows.sort(key=lambda r: -r[2])
    return rows


def top_elements(ng, d, n):
    order = np.argsort(-d.contrib_r)[:n]
    return [int(e) for e in order if d.contrib_r[e] > 0]


def worst_arc(nr):
    best = None
    for a in nr.arcs:
        if a.worst >= 0 and a.worst in a.details:
            if best is None or a.T[a.worst] > best.T[best.worst]:
                best = a
    return best


# ---------------------------------------------------------------------------

def _f(v, scale=1.0, fmt="%.4g"):
    if v is None:
        return ""
    try:
        if not np.isfinite(v):
            return ""
    except TypeError:
        return str(v)
    return fmt % (v * scale)


def _write(path, header, rows):
    with open(path, "w") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow(r)


def write_tables(outdir, run, label=""):
    """CSV tables of one analyzed netlist; returns the file names."""
    nl, rc, layers, results = run["nl"], run["rc"], run["layers"], \
        run["results"]
    pre = (label + "_") if label else ""
    files = []

    def path(name):
        p = os.path.join(outdir, pre + name)
        files.append(p)
        return p

    rows = []
    for nr in results:
        for a in nr.arcs:
            for k, s in enumerate(a.sink_names):
                T = a.T[k]
                rows.append([nr.name, a.trans, s, _f(T, PS), _f(a.d2m[k], PS),
                             _f(a.reff[k]), _f(a.load, PS),
                             _f(T + a.load if np.isfinite(T) else None, PS),
                             _f(a.ctot, FF), "OPEN" if a.open[k] else "",
                             " ".join(a.driver_names)])
    rows.sort(key=lambda r: -(float(r[3]) if r[3] else -1))
    _write(path("arcs.csv"), ["net", "trans", "sink", "elmore_ps", "d2m_ps",
                              "reff_ohm", "load_ps", "total_ps", "ctot_fF",
                              "open", "drivers"], rows)

    rows = []
    for nr in results:
        for a in nr.arcs:
            k = a.worst
            if k < 0 or k not in a.cls_delay:
                continue
            T, R = a.T[k], a.reff[k]
            cd, cr = a.cls_delay[k], a.cls_reff[k]
            for ci, nm in enumerate(rc.names):
                if cd[ci] == 0 and cr[ci] == 0:
                    continue
                rows.append([nr.name, a.trans, a.sink_names[k], nm,
                             "via" if rc.is_via[ci] else "wire",
                             _f(cd[ci], PS), _f(cd[ci] / T if T > 0 else 0),
                             _f(cr[ci]), _f(cr[ci] / R if R > 0 else 0)])
    _write(path("delay_by_class.csv"),
           ["net", "trans", "sink", "class", "kind", "delay_ps",
            "delay_share", "reff_ohm", "reff_share"], rows)

    rows = []
    arows = []
    for nr in results:
        ng = nr.graph
        wa = worst_arc(nr)
        w = None
        if wa is not None:
            w = wa.details[wa.worst].contrib_c
        tot = cap_matrix(ng, layers.names)
        dly = cap_matrix(ng, layers.names, w) if w is not None else {}
        for key in sorted(tot, key=lambda k: -tot[k]):
            rows.append([nr.name, key[0], key[1], key[2], _f(tot[key], FF),
                         _f(dly.get(key), PS)])
        for name, pw, c, wd in aggressors(ng, nl, w):
            arows.append([nr.name, name, "power" if pw else "signal",
                          _f(c, FF), _f(wd, PS) if w is not None else ""])
    _write(path("cap_matrix.csv"), ["net", "victim_layer", "aggressor_layer",
                                    "kind", "C_fF", "delay_ps"], rows)
    _write(path("aggressors.csv"), ["net", "aggressor", "type", "C_fF",
                                    "delay_ps"], arows)

    rows = []
    for nr in results:
        ng = nr.graph
        for a in nr.arcs:
            k = a.worst
            if k not in a.details:
                continue
            d = a.details[k]
            cum = 0.0
            for rank, e in enumerate(top_elements(ng, d, 50)):
                g = ng.e_glob[e]
                share = d.contrib_r[e] / d.T if d.T > 0 else 0
                cum += share
                rows.append([nr.name, a.trans, d.name, rank + 1,
                             nl.r_name[g], rc.names[ng.e_cls[e]],
                             _f(nl.node_x[nl.r_a[g]]), _f(nl.node_y[nl.r_a[g]]),
                             _f(nl.node_x[nl.r_b[g]]), _f(nl.node_y[nl.r_b[g]]),
                             _f(ng.e_r[e]), _f(d.contrib_r[e], PS), _f(share),
                             _f(cum), _f(d.reff_r[e] / d.reff if d.reff > 0
                                         else 0), _f(d.cur[e])])
    _write(path("top_elements.csv"),
           ["net", "trans", "sink", "rank", "element", "class", "x1", "y1",
            "x2", "y2", "R_ohm", "delay_ps", "delay_share", "cum_share",
            "reff_share", "current_share"], rows)

    rows = []
    for nr in results:
        for n in nr.necks:
            rows.append([nr.name, getattr(nr, "neck_arc", ""), n["name"],
                         n["class"], n["kind"], _f(n["R"]), _f(n["length"]),
                         _f(n["ratio"]), _f(n.get("width")),
                         _f(n["delay_share"]), _f(n["reff_share"]),
                         _f(n["current_share"]), _f(n["x1"]), _f(n["y1"]),
                         _f(n["x2"]), _f(n["y2"])])
    _write(path("necks.csv"),
           ["net", "trans", "element", "class", "kind", "R_ohm", "length_um",
            "ratio_to_median", "width_um", "delay_share", "reff_share",
            "current_share", "x1", "y1", "x2", "y2"], rows)

    rows = []
    for nr in results:
        for trans, prow in nr.process.items():
            for r in prow:
                rows.append([nr.name, trans, r["knob"], r["what"],
                             r.get("kind", "layer"),
                             " ".join(r.get("members", [])),
                             _f(r["elasticity"]), _f(r["sigma"]),
                             _f(r["dT_lin_pct"]), _f(r["dT_exact_pct"])])
    _write(path("process.csv"),
           ["net", "trans", "layer", "R_or_C", "kind", "members",
            "elasticity", "sigma", "dT_linear_pct", "dT_exact_pct"], rows)

    keys = ["T_ps", "d2m_ps", "reff_ohm", "ctot_fF", "nodes", "res", "caps",
            "loops", "sinks", "layers", "eff_layers", "wire_len_um", "vias",
            "path_vias", "cc_ratio", "aggressors", "eff_aggressors",
            "top3_share", "coupling_delay_share", "miller_swing"]
    rows = []
    for nr in results:
        if not nr.metrics:
            continue
        rows.append([nr.name] + [_f(nr.metrics.get(k)) for k in keys] +
                    [len(nr.necks)])
    rows.sort(key=lambda r: -(float(r[1]) if r[1] else 0))
    _write(path("complexity.csv"), ["net"] + keys + ["necks"], rows)

    rows = []
    for nr in results:
        p = nr.power
        if p is None or not p.ok:
            continue
        for k in np.argsort(-np.nan_to_num(p.reff, nan=-1)):
            if np.isfinite(p.reff[k]):
                rows.append([nr.name, p.sink_names[k], _f(p.reff[k]),
                             _f(p.ir_v[p.sink_nodes[k]])])
    _write(path("power_pins.csv"), ["net", "pin", "reff_ohm",
                                    "ir_drop_per_amp_ohm"], rows)
    return files


def write_diff(outdir, diff):
    files = []
    rows = []
    for d in diff["arcs"]:
        for s in d.sinks:
            dt = s["T_b"] - s["T_a"]
            rows.append([d.net, d.trans, s["sink"], _f(s["T_a"], PS),
                         _f(s["T_b"], PS), _f(dt, PS),
                         _f(100.0 * dt / s["T_a"] if s["T_a"] > 0 else None),
                         _f(s["d2m_a"], PS), _f(s["d2m_b"], PS)])
    rows.sort(key=lambda r: -abs(float(r[5]) if r[5] else 0))
    p = os.path.join(outdir, "diff_arcs.csv")
    _write(p, ["net", "trans", "sink", "elmore_a_ps", "elmore_b_ps",
               "diff_ps", "diff_pct", "d2m_a_ps", "d2m_b_ps"], rows)
    files.append(p)
    rows = []
    for d in diff["arcs"]:
        for k, va, vb, dv in d.by_rclass:
            rows.append([d.net, d.trans, d.sink, "R", k, _f(va, PS),
                         _f(vb, PS), _f(dv, PS)])
        for k, va, vb, dv in d.by_cap:
            rows.append([d.net, d.trans, d.sink, "C", k, _f(va, PS),
                         _f(vb, PS), _f(dv, PS)])
    p = os.path.join(outdir, "diff_split.csv")
    _write(p, ["net", "trans", "sink", "view", "category", "delay_a_ps",
               "delay_b_ps", "diff_ps"], rows)
    files.append(p)
    rows = []
    for n in diff["nets"]:
        rows.append([n["net"], _f(n["ctot_a"], FF), _f(n["ctot_b"], FF),
                     _f(n["cg_a"], FF), _f(n["cg_b"], FF), _f(n["cc_a"], FF),
                     _f(n["cc_b"], FF), n["res_a"], n["res_b"]])
    p = os.path.join(outdir, "diff_nets.csv")
    _write(p, ["net", "ctot_a_fF", "ctot_b_fF", "cg_a_fF", "cg_b_fF",
               "cc_a_fF", "cc_b_fF", "res_a", "res_b"], rows)
    files.append(p)
    return files


# ---------------------------------------------------------------------------

def _table(rows, header):
    if not rows:
        return "  (none)"
    cols = [header] + [[str(c) for c in r] for r in rows]
    w = [max(len(r[i]) for r in cols) for i in range(len(header))]
    out = []
    for j, r in enumerate(cols):
        out.append("  " + "  ".join(c.ljust(w[i]) for i, c in enumerate(r)))
        if j == 0:
            out.append("  " + "  ".join("-" * x for x in w))
    return "\n".join(out)


def summary_text(runs, cfg, diff=None, extra=None, checks=None):
    out = []
    add = out.append
    add("NETLIST VIEWER - ANALYSIS SUMMARY")
    add("=" * 70)
    add("Units: R ohm, C fF, delay ps.  Elmore is the wire (RC) part of the")
    add("delay; contributions are exact splits of it (they add up to it).")
    add("miller_factor = %g, driver_res = %g ohm" % (
        cfg["miller_factor"], cfg["driver_res"]))
    for line in (extra or []):
        add(line)
    if checks:
        from .quality import text_lines
        add("")
        add("DATA CHECK (OK / CHECK / FAIL)")
        add("-" * 70)
        for q in checks:
            out.extend(text_lines(q["rows"]))
    for label, run in runs:
        nl = run["nl"]
        res = run["results"]
        add("")
        add("[%s] %s" % (label, nl.summary()))
        for w in nl.warnings[:20]:
            add("  warning: " + w)
        add("")
        add("SLOWEST ARCS (worst sink per arc)")
        add("-" * 70)
        rows = []
        for nr in res:
            for a in nr.arcs:
                if a.worst < 0:
                    continue
                k = a.worst
                rows.append((a.T[k], [nr.name, a.trans, a.sink_names[k],
                                      _f(a.T[k], PS), _f(a.d2m[k], PS),
                                      _f(a.reff[k]), _f(a.ctot, FF)]))
        rows.sort(key=lambda r: -r[0])
        add(_table([r[1] for r in rows[:20]],
                   ["net", "trans", "worst sink", "elmore", "d2m", "reff",
                    "ctot"]))
        add("")
        add("WHERE THE DELAY BUILDS UP (slowest arc, top classes)")
        add("-" * 70)
        rows = []
        for nr in sorted(res, key=lambda n: -n.metrics.get("T_ps", 0))[:8]:
            a = worst_arc(nr)
            if a is None:
                continue
            k = a.worst
            T = a.T[k]
            cd = a.cls_delay[k]
            top = np.argsort(-cd)[:4]
            rows.append([nr.name, a.trans, _f(T, PS)] +
                        ["; ".join("%s %.0f%%" % (run["rc"].names[c],
                                                   100 * cd[c] / T)
                                   for c in top if cd[c] > 0)])
        add(_table(rows, ["net", "trans", "elmore", "delay share by class"]))
        add("")
        add("NECK / SINGLE-VIA CANDIDATES (largest delay share first)")
        add("-" * 70)
        rows = []
        for nr in res:
            for n in nr.necks[:5]:
                rows.append((max(n["delay_share"], n["reff_share"]), [
                    nr.name, n["name"], n["class"], n["kind"],
                    _f(n["ratio"], 1, "%.2f"),
                    "%.1f%%" % (100 * n["delay_share"]),
                    "%.1f%%" % (100 * n["reff_share"]),
                    "(%s,%s)" % (_f(n["x1"]), _f(n["y1"]))]))
        rows.sort(key=lambda r: -r[0])
        add(_table([r[1] for r in rows[:20]],
                   ["net", "element", "class", "kind", "ratio", "delay",
                    "reff", "at"]))
        add("")
        add("PROCESS SENSITIVITY (slowest arc; delay change at +sigma)")
        add("-" * 70)
        rows = []
        for nr in sorted(res, key=lambda n: -n.metrics.get("T_ps", 0))[:5]:
            a = worst_arc(nr)
            if a is None:
                continue
            for r in nr.process.get(a.trans, [])[:5]:
                rows.append([nr.name, a.trans, r["knob"], r["what"],
                             "%.3f" % r["elasticity"], "%g" % r["sigma"],
                             "%+.2f%%" % r["dT_lin_pct"],
                             "" if r["dT_exact_pct"] is None else
                             "%+.2f%%" % r["dT_exact_pct"]])
        add(_table(rows, ["net", "trans", "layer", "R/C", "elasticity",
                          "sigma", "dT lin", "dT exact"]))
        add("")
        add("POWER NETS (port -> device pin effective resistance)")
        add("-" * 70)
        rows = []
        for nr in res:
            p = nr.power
            if p is None:
                continue
            if not p.ok:
                rows.append([nr.name, "no port or no pins", "", ""])
                continue
            rows.append([nr.name, len(p.sink_names),
                         _f(np.nanmax(p.reff)) if np.isfinite(p.reff).any()
                         else "", p.sink_names[p.worst] if p.worst >= 0
                         else ""])
        add(_table(rows, ["net", "pins", "max reff", "worst pin"]))
    if diff is not None:
        add("")
        add("VERSION DIFF (B - A), largest |diff| first")
        add("-" * 70)
        rows = []
        for d in diff["arcs"][:20]:
            top_r = "; ".join("%s %+.3g" % (k, dv * PS)
                              for k, _, _, dv in d.by_rclass[:3])
            top_c = "; ".join("%s %+.3g" % (k, dv * PS)
                              for k, _, _, dv in d.by_cap[:3])
            rows.append([d.net, d.trans, d.sink, _f(d.T_a, PS),
                         _f(d.T_b, PS), "%+.4g" % (d.dT * PS),
                         "%+.2f%%" % (100 * d.dT / d.T_a if d.T_a > 0 else 0),
                         top_r, top_c])
        add(_table(rows, ["net", "trans", "sink", "A", "B", "diff", "pct",
                          "by R class", "by capacitance"]))
    return "\n".join(out) + "\n"
