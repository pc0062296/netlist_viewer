"""Comparison of several netlists: versions of one layout (other
extraction settings, values or tools) or one design in other processes.

Every netlist is analyzed on its own with its own settings (layer names,
merged layers, cap groups, ground layers ...).  Nets are matched by name
after the net_map rules of a netlist, sinks by instance:pin after its
pin_map rules.  Rows of the tables are merged layer names and cap group
names, so that the rows of different netlists meet by name; give the
layers of another process the names of the base with layer_merge (or
layer_map) in the settings of that netlist.

Index tables: base against every other netlist (value, difference,
relative difference) for one net or summed / averaged over the nets found
in every netlist: delay, capacitance, resistance, delay by layer,
sensitivity and the size of the net.

Capacitance terms (merged layer names, cap groups of every netlist):

  Ctotal     every capacitor of the net; by layer (a capacitor between
             two layers half to each, ground or unknown other end and one
             layer whole to the own layer) or by net
  Ccoupling  the capacitors to other nets (signal or power); by coupling
             group (the cap group of the layer pair, else the pair)
  Cground    Ctotal - Ccoupling: the capacitors to ground; by own layer

Delay attribution (why the Elmore delay T of the slowest sink changed):
with the split of T by resistor layer r and capacitance key p (Ccoupling
of a coupling group or Cground of a layer), T = sum M[r, p], and the
ratios of the other netlist B to the base A

  rho_r   = Reff_B[r] / Reff_A[r]   resistance of layer r on the path
  gamma_p = C_B[p] / C_A[p]         capacitance of key p on the net (with
                                    the Miller factor, as in T)

the change T_B - T_A is split into

  C key p:   0.5 [(gamma_p - 1) mA[p] + (1 - 1 / gamma_p) mB[p]]
  R layer r: 0.5 [(rho_r - 1) mA[r] + (1 - 1 / rho_r) mB[r]]
  rest:      T_B - T_A minus the terms above

mA[p] = sum_r M_A[r, p] is the delay cost of key p in A, mA[r] = sum_p
M_A[r, p] the delay contribution of layer r.  A key only in A gives -mA,
only in B +mB.  When B is A with the resistance of every layer, the
Ccoupling of every coupling group and the Cground of every layer scaled
by one factor each, the split is exact (the rest is 0) on trees, and for
capacitance changes on any net; the rest is what the ratios do not
explain: capacitance or resistance moved along the net, other topology,
R changes on meshes.
The page computes the same (viewer_app_js.txt: cmpAttrib) and can change
the merged layers and cap groups of every netlist.
"""

import math
import os
import re
from collections import OrderedDict

import numpy as np

from .analysis import cap_pairs
from .rcnet import CAP_GND, CAP_POW, CAP_SELF

PS, FF = 1e12, 1e15
MAX_SINKS = 100
MAX_AGGR = 4000          # (aggressor, layer pair) entries kept per net

# (metrics key, row label, kind): ext rows add up over nets, int rows are
# averaged
NET_ROWS = [("nodes", "nodes", "ext"), ("res", "resistors", "ext"),
            ("caps", "capacitors", "ext"), ("loops", "loops", "ext"),
            ("sinks", "sinks", "ext"), ("vias", "vias", "ext"),
            ("wire_len_um", "wire length (um)", "ext"),
            ("layers", "wire layers", "int"),
            ("eff_layers", "effective wire layers", "int"),
            ("aggressors", "aggressor nets", "int"),
            ("eff_aggressors", "effective aggressor nets", "int")]

# tables of the page and of compare_tables.csv: id, title, unit
TABLES = [("delay", "Delay", "ps"),
          ("cap", "Capacitance", "fF"),
          ("res", "Resistance", ""),
          ("tdel", "Delay by layer", "ps"),
          ("sens", "Sensitivity (elasticity of the Elmore delay)", ""),
          ("net", "Net size", "")]



class CompareError(Exception):
    pass


def _num(v, nd=6):
    if v is None:
        return None
    v = float(v)
    if not math.isfinite(v):
        return None
    if v == 0:
        return 0.0
    return float("%.*g" % (nd, v))


# ---------------------------------------------------------------- inputs
def read_manifest(path):
    """The comparison file (TOML, the layout of a run file, see
    runfile.py):

        title = "..."            base = "NAME"      mode = "version"
        config = "common.toml"   (settings of every netlist)
        [settings]               (settings of every netlist, inline)
        [[dataset]]
        name = "A"               netlist = "a.spf"  (pos, format,
        structure, config, z_map: optional)
        net_map = ['REGEX REPLACEMENT', ...]   pin_map = [...]
        settings = { miller_factor = 1.0 }     (own settings, inline)

    Paths are relative to the file.  Returns the dict of runfile.read."""
    from .runfile import RunFileError, read
    try:
        m = read(path)
    except RunFileError as e:
        raise CompareError(str(e))
    if m["command"] not in (None, "compare"):
        raise CompareError("%s: a run file of %s, not a comparison (use: "
                           "netlist_viewer run %s)" % (path, m["command"],
                                                       path))
    if len(m["datasets"]) < 2:
        raise CompareError("%s: needs at least two [[dataset]] tables" % path)
    mode = str(m["mode"] or "version")
    if mode not in ("version", "process"):
        raise CompareError("%s: mode must be 'version' or 'process'" % path)
    m["mode"] = mode
    return m


def renamer(rules, what):
    """Rename function from rules 'REGEX REPLACEMENT' (whole name, the
    first rule that matches; \\1 refers to a group), or None."""
    comp = []
    for r in rules or []:
        t = str(r).strip().split(None, 1)
        if not t:
            continue
        if len(t) < 2:
            raise CompareError("%s rule %r: expected 'REGEX REPLACEMENT'"
                               % (what, r))
        try:
            rx = re.compile(t[0])
        except re.error as e:
            raise CompareError("%s rule %r: %s" % (what, r, e))
        comp.append((rx, t[1].strip()))
    if not comp:
        return None

    def f(name):
        for rx, rep in comp:
            m = rx.fullmatch(name)
            if m:
                try:
                    return m.expand(rep)
                except (re.error, IndexError) as e:
                    raise CompareError("%s rule '%s %s': %s" % (
                        what, rx.pattern, rep, e))
        return name
    return f


# ------------------------------------------------------- per-net records
def net_record(run, nr, cfg, detail, pin=None, prefer=None):
    """Compact record of a signal net for the comparison (JSON-ready):
    c [ground, signal coupling, power coupling] fF; cp [[pair code, C fF,
    C with the Miller factor fF]]; rl [[resistor class, R sum ohm, length
    um, count]]; m (NET_ROWS); a: per arc the slowest sink: T, d2m, reff,
    load, ns (sinks), s (sink), R [[class, Reff part]], M [[class, pair
    code, ps]] (detail only, else None), sk [[sink, T ps, Reff]], w [own
    slowest sink, T ps] when the sink s is another one; ks (input arcs
    'in', detail only): every kept sink {s, T, d2m, reff, R, M}.
    prefer: transition -> sink name of the base; that sink is taken where
    it is one of the kept sinks (max_sinks), so that every netlist splits
    the same arc."""
    ng = nr.graph
    rc = run["rc"]
    L = len(run["layers"].names)
    pin = pin or (lambda s: s)
    cg, cs, cp, _ = ng.cap_totals()
    rec = {"c": [_num(cg * FF), _num(cs * FF), _num(cp * FF)]}
    m = ng.cap_kind != CAP_SELF
    rec["cp"] = []
    if m.any():
        codes = cap_pairs(ng, L)[m]
        w = (ng.cap_weight(cfg["miller_factor"]) * ng.cap_val)[m]
        u, inv = np.unique(codes, return_inverse=True)
        cv = np.bincount(inv, weights=ng.cap_val[m], minlength=len(u))
        cw = np.bincount(inv, weights=w, minlength=len(u))
        rec["cp"] = [[int(c), _num(a * FF), _num(b * FF)]
                     for c, a, b in zip(u, cv, cw) if a != 0 or b != 0]
    rec["rl"] = []
    if len(ng.e_r):
        ncls = len(rc.names)
        rs = np.bincount(ng.e_cls, weights=ng.e_r, minlength=ncls)
        ln = np.bincount(ng.e_cls, weights=np.nan_to_num(
            rc.length[ng.e_glob]), minlength=ncls)
        nn = np.bincount(ng.e_cls, minlength=ncls)
        rec["rl"] = [[int(c), _num(rs[c]), _num(ln[c]), int(nn[c])]
                     for c in np.nonzero(nn)[0]]
    rec["m"] = [_num(nr.metrics.get(k, 0.0)) for k, _, _ in NET_ROWS]
    arcs = []
    for a in nr.arcs:
        k = a.worst
        if k < 0:
            continue
        kw = k
        want = (prefer or {}).get(a.trans)
        if want is not None and pin(a.sink_names[k]) != want:
            for j in a.details:
                if pin(a.sink_names[j]) == want and not a.open[j]:
                    k = j
                    break
        e = {"t": a.trans, "T": _num(a.T[k] * PS), "d2m": _num(a.d2m[k] * PS),
             "reff": _num(a.reff[k]), "load": _num(a.load * PS),
             "ns": len(a.sink_names), "s": pin(a.sink_names[k])}
        cr = a.cls_reff.get(k)
        e["R"] = [] if cr is None else [[int(c), _num(v)]
                                        for c, v in enumerate(cr) if v != 0]
        d = a.details.get(k)
        M = getattr(d, "M", None) if d is not None else None
        if detail and M is not None and hasattr(a, "pairs"):
            r, g = np.nonzero(M)
            e["M"] = [[int(ri), int(a.pairs[gi]), _num(M[ri, gi] * PS, 7)]
                      for ri, gi in zip(r, g)]
        else:
            e["M"] = None
        # input nets: every kept gate with its own split (the page can
        # compare any of them instead of the slowest)
        if detail and a.trans == "in" and hasattr(a, "pairs"):
            ks = []
            for j in a.detail_order:
                dj = a.details.get(j)
                Mj = getattr(dj, "M", None) if dj is not None else None
                if Mj is None or a.open[j]:
                    continue
                r, g = np.nonzero(Mj)
                cj = a.cls_reff.get(j)
                ks.append({"s": pin(a.sink_names[j]), "T": _num(a.T[j] * PS),
                           "d2m": _num(a.d2m[j] * PS),
                           "reff": _num(a.reff[j]),
                           "R": [] if cj is None else
                           [[int(c), _num(v)] for c, v in enumerate(cj)
                            if v != 0],
                           "M": [[int(ri), int(a.pairs[gi]),
                                  _num(Mj[ri, gi] * PS, 7)]
                                 for ri, gi in zip(r, g)]})
            e["ks"] = ks
        order = np.argsort(-np.nan_to_num(a.T, nan=-1.0))
        sk = []
        for j in order:
            if a.open[j]:
                continue
            sk.append([pin(a.sink_names[j]), _num(a.T[j] * PS),
                       _num(a.reff[j])])
            if len(sk) >= MAX_SINKS:
                break
        e["sk"] = sk
        if kw != k:
            e["w"] = [pin(a.sink_names[kw]), _num(a.T[kw] * PS)]
        arcs.append(e)
    rec["a"] = arcs
    return rec


def aggr_pairs(ng, nl, L, nf, anames, aidx, apw):
    """[[aggressor, pair code, C fF]] of a net: its capacitors to other
    nets (signal or power) by aggressor net and layer pair (codes of
    cap_pairs), without the Miller factor, the largest MAX_AGGR.  The
    aggressor is an index of anames (common names after the net rules
    nf), new names are added; apw[index]: a power net."""
    m = (ng.cap_kind != CAP_SELF) & (ng.cap_kind != CAP_GND) & \
        (ng.cap_aggr >= 0)
    if not m.any():
        return []
    B = (L + 2) * (L + 2)
    key = ng.cap_aggr[m].astype(np.int64) * B + cap_pairs(ng, L)[m]
    u, inv = np.unique(key, return_inverse=True)
    cv = np.bincount(inv, weights=ng.cap_val[m], minlength=len(u))
    pw = np.bincount(inv, weights=(ng.cap_kind[m] == CAP_POW),
                     minlength=len(u)) > 0
    order = np.argsort(-cv)[:MAX_AGGR]
    out = []
    for q in order:
        if cv[q] == 0:
            continue
        a, code = divmod(int(u[q]), B)
        nm = nl.nets[a]
        c = nf(nm) if nf else nm
        i = aidx.get(c)
        if i is None:
            i = aidx[c] = len(anames)
            anames.append(c)
            apw.append(False)
        apw[i] = apw[i] or bool(pw[q])
        out.append([i, int(code), _num(cv[q] * FF, 6)])
    return out


def pick_arc(rec, sel="slowest", ref=None):
    """The arc of a record: the slowest (largest T; on a tie the first
    transition by name) or the one with the transition sel; None if
    missing.  ref: the record of the base, whose slowest transition is
    taken (the same arc in every netlist)."""
    if rec is None:
        return None
    arcs = rec.get("a") or []
    if sel == "slowest" and ref is not None and ref is not rec:
        b = pick_arc(ref, sel)
        if b is not None:
            for a in arcs:
                if a["t"] == b["t"]:
                    return a
    if sel == "slowest":
        tm = max((a["T"] for a in arcs if a["T"] is not None), default=None)
        if tm is None:
            return None
        # ties (rise = fall): the first transition by name, so that every
        # netlist takes the same arc
        tie = [a for a in arcs if a["T"] is not None and
               a["T"] >= tm * (1.0 - 1e-6)]
        return min(tie, key=lambda a: a["t"])
    for a in arcs:
        if a["t"] == sel:
            return a
    return None


# ---------------------------------------------------------- table rows
class Rows(object):
    """Rows of the index tables of one net in one netlist:
    (table, section, key) -> [kind, value, numerator, denominator]."""

    def __init__(self):
        self.v = OrderedDict()

    def put(self, t, s, k, v, kind):
        e = self.v.get((t, s, k))
        if e is None:
            self.v[(t, s, k)] = [kind, v, None, None]
        else:
            e[1] = (e[1] or 0.0) + v

    def ratio(self, t, s, k, num, den, mul=1.0):
        e = self.v.get((t, s, k))
        if e is None:
            e = self.v[(t, s, k)] = ["ratio", None, 0.0, 0.0]
        e[2] += num * mul
        e[3] += den
        e[1] = e[2] / e[3] if e[3] else None


SECTIONS = OrderedDict([
    ("delay", [""]),
    ("cap", ["total", "Ctotal by layer", "Ccoupling by coupling group",
             "Ccoupling by layer pair", "Cground by layer"]),
    ("res", ["Reff (ohm)", "Reff by layer (ohm)", "R sum by layer (ohm)",
             "R per length (ohm/um)", "R per via (ohm)",
             "wire length (um)", "via count"]),
    ("tdel", ["R by layer", "Ctotal by layer", "Ccoupling by coupling group",
              "Cground by layer"]),
    ("sens", ["R of layer", "Ctotal of layer", "Ccoupling of coupling group",
              "Cground of layer"]),
    ("net", [""])])


def _desc(d):
    return sorted(d.items(), key=lambda kv: -kv[1])


def cap_split(G, code, v, tot, coup, pair, gnd):
    """v of a pair code into the capacitance terms (merged names):
    tot: Ctotal by layer (half rule), coup: Ccoupling by coupling group
    (cap group, else layer pair), pair: Ccoupling by layer pair, gnd:
    Cground by own layer.  The page: cmpCapAdd."""
    G.split_pair(code, v, tot)
    own, oth = G.decode(code)
    if oth == -2:
        k = G.disp_name(own)
        gnd[k] = gnd.get(k, 0.0) + v
        return
    k = G.pair_label(code)
    coup[k] = coup.get(k, 0.0) + v
    if pair is not None:
        k = G.pair_key(code)
        pair[k] = pair.get(k, 0.0) + v


def net_rows(rec, G, rclasses, rvia, sel="slowest", ref=None):
    """Rows of one net (record rec of a netlist with grouping G, resistor
    class names and via flags; ref: the record of the base).  The page:
    cmpRows."""
    out = Rows()
    if rec is None:
        return out
    a = pick_arc(rec, sel, ref)
    if a is not None:
        out.put("delay", "", "Elmore delay", a["T"], "int")
        out.put("delay", "", "Elmore delay, own slowest sink",
                a["w"][1] if a.get("w") else a["T"], "int")
        out.put("delay", "", "D2M", a["d2m"] or 0.0, "int")
        out.put("delay", "", "driver load term", a["load"] or 0.0, "int")
        out.put("delay", "", "Elmore + load", a["T"] + (a["load"] or 0.0),
                "int")
    # Ctotal = Ccoupling (to other nets, signal or power) + Cground
    cg, cs, cp = [x or 0.0 for x in rec["c"]]
    ct = cg + cs + cp
    s = "total"
    out.put("cap", s, "Ctotal", ct, "ext")
    out.put("cap", s, "Ccoupling", cs + cp, "ext")
    out.put("cap", s, "Ccoupling to signal nets", cs, "ext")
    out.put("cap", s, "Ccoupling to power nets", cp, "ext")
    out.put("cap", s, "Cground", cg, "ext")
    out.ratio("cap", s, "coupling share (%)", cs + cp, ct, 100.0)
    tot, coup, pair, gnd = {}, {}, {}, {}
    for code, c, _ in rec["cp"]:
        cap_split(G, code, c, tot, coup, pair, gnd)
    for s, d in (("Ctotal by layer", tot),
                 ("Ccoupling by coupling group", coup),
                 ("Ccoupling by layer pair", pair),
                 ("Cground by layer", gnd)):
        for k, v in _desc(d):
            out.put("cap", s, k, v, "ext")
    if a is not None:
        out.put("res", "Reff (ohm)", "Reff", a["reff"] or 0.0, "int")
        for c, v in a["R"]:
            out.put("res", "Reff by layer (ohm)", G.disp_of(rclasses[c]), v,
                    "int")
    for c, rs, ln, n in rec["rl"]:
        k = G.disp_of(rclasses[c])
        out.put("res", "R sum by layer (ohm)", k, rs, "ext")
        if rvia[c]:
            out.ratio("res", "R per via (ohm)", k, rs, n)
            out.put("res", "via count", k, n, "ext")
        elif ln and ln > 0:
            out.ratio("res", "R per length (ohm/um)", k, rs, ln)
            out.put("res", "wire length (um)", k, ln, "ext")
    if a is not None and a["M"] is not None:
        # the delay split by the same terms: cost (ps) and elasticity
        T = a["T"]
        rr, tot, coup, gnd = {}, {}, {}, {}
        for c, code, v in a["M"]:
            k = G.disp_of(rclasses[c])
            rr[k] = rr.get(k, 0.0) + v
            cap_split(G, code, v, tot, coup, None, gnd)
        parts = (("R by layer", "R of layer", rr),
                 ("Ctotal by layer", "Ctotal of layer", tot),
                 ("Ccoupling by coupling group", "Ccoupling of coupling group",
                  coup),
                 ("Cground by layer", "Cground of layer", gnd))
        for s, _, d in parts:
            for k, v in _desc(d):
                out.put("tdel", s, k, v, "int")
        if T and T > 0:
            for _, s, d in parts:
                for k, v in _desc(d):
                    out.put("sens", s, k, v / T, "int")
    for (key, label, kind), v in zip(NET_ROWS, rec["m"]):
        out.put("net", "", label, v or 0.0, kind)
    return out


def aggregate(rows_list, how="auto"):
    """Rows of several nets (one netlist) into one: ext rows summed, int
    rows averaged (missing = 0), ratio rows as sum / sum; how: auto, sum,
    mean, median, max."""
    n = len(rows_list)
    keys = OrderedDict()
    for r in rows_list:
        for k, e in r.v.items():
            keys.setdefault(k, e[0])
    out = Rows()
    for k, kind in keys.items():
        if kind == "ratio":
            num = sum(r.v[k][2] for r in rows_list if k in r.v)
            den = sum(r.v[k][3] for r in rows_list if k in r.v)
            out.v[k] = ["ratio", num / den if den else None, num, den]
            continue
        vals = [(r.v[k][1] or 0.0) if k in r.v else 0.0 for r in rows_list]
        h = how if how != "auto" else ("sum" if kind == "ext" else "mean")
        if not n:
            v = None
        elif h == "sum":
            v = sum(vals)
        elif h == "mean":
            v = sum(vals) / n
        elif h == "median":
            v = float(np.median(vals))
        else:
            v = max(vals)
        out.v[k] = [kind, v, None, None]
    return out


# ------------------------------------------------------------ attribution
def attribution(recA, GA, rcA, recB, GB, rcB, sel="slowest"):
    """Split of T_B - T_A of the slowest sink by capacitance key and
    resistor layer (see the module text).  Returns None without the delay
    split, else {"TA", "TB", "rows": [(what, key, ratio, mA, mB, part)],
    "rest"}; what: Ccoupling (key: coupling group), Cground (key: own
    layer) or R (key: resistor layer)."""
    aA, aB = pick_arc(recA, sel), pick_arc(recB, sel, recA)
    if aA is None or aB is None or aA["M"] is None or aB["M"] is None:
        return None

    def ckey(G, code):
        # capacitance key: ("Ccoupling", coupling group) or ("Cground",
        # own layer), the terms of the What-if of the page
        own, oth = G.decode(code)
        if oth == -2:
            return ("Cground", G.disp_name(own))
        return ("Ccoupling", G.pair_label(code))

    def sums(rec, a, G, rcn):
        mr, mp, rf, cp = {}, {}, {}, {}
        for c, code, v in a["M"]:
            k = G.disp_of(rcn[c])
            mr[k] = mr.get(k, 0.0) + v
            k = ckey(G, code)
            mp[k] = mp.get(k, 0.0) + v
        for c, v in a["R"]:
            k = G.disp_of(rcn[c])
            rf[k] = rf.get(k, 0.0) + v
        for code, _, w in rec["cp"]:
            k = ckey(G, code)
            cp[k] = cp.get(k, 0.0) + (w or 0.0)
        return mr, mp, rf, cp
    mrA, mpA, rfA, cpA = sums(recA, aA, GA, rcA)
    mrB, mpB, rfB, cpB = sums(recB, aB, GB, rcB)
    rows = []

    def part(keys, xa, xb, ma, mb):
        for what, k in keys:
            key = (what, k) if what != "R" else k
            qa, qb = xa.get(key, 0.0), xb.get(key, 0.0)
            pa, pb = ma.get(key, 0.0), mb.get(key, 0.0)
            if qa > 0 and qb > 0:
                g = qb / qa
                v = 0.5 * ((g - 1.0) * pa + (1.0 - 1.0 / g) * pb)
            else:
                # only in one netlist: removed (ratio 0) or new (no ratio)
                g = 0.0 if qa > 0 else None
                v = pb - pa
            if v == 0 and pa == 0 and pb == 0:
                continue
            rows.append((what, k, g, pa, pb, v))
    ck = list(OrderedDict.fromkeys(list(mpA) + list(mpB) + list(cpA) +
                                   list(cpB)))
    rk = list(OrderedDict.fromkeys(list(mrA) + list(mrB) + list(rfA) +
                                   list(rfB)))
    part(ck, cpA, cpB, mpA, mpB)
    part([("R", k) for k in rk], rfA, rfB, mrA, mrB)
    dT = aB["T"] - aA["T"]
    rest = dT - sum(r[5] for r in rows)
    rows.sort(key=lambda r: -abs(r[5]))
    return {"TA": aA["T"], "TB": aB["T"], "rows": rows, "rest": rest}


# ---------------------------------------------------------------- build
def match(runs, maps):
    """Common net names.  maps: per run (net rename or None).  Returns
    (names in the order of the base delay, per run {common: NetResult},
    duplicates [(run index, common, own names)])."""
    per, dups = [], []
    for i, run in enumerate(runs):
        nf = maps[i]
        d = OrderedDict()
        seen = {}
        for nr in run["results"]:
            if not nr.metrics and not nr.graph.is_power:
                continue
            c = nf(nr.name) if nf else nr.name
            if c in d:
                seen.setdefault(c, [d[c].name]).append(nr.name)
                continue
            d[c] = nr
        for c, own in seen.items():
            dups.append((i, c, own))
        per.append(d)
    return per, dups


def build(runs, labels, base, mode, cfgs, net_maps, pin_maps,
          detail_nets=400):
    """Data of the Compare tab (JSON-ready) and the tables for the CSV
    files.  runs: analyzed netlists; cfgs: their settings."""
    from .groups import Grouping
    n = len(runs)
    per, dups = match(runs, net_maps)

    def tmax(c):
        return max((per[i][c].metrics.get("T_ps", 0.0) for i in range(n)
                    if c in per[i]), default=0.0)
    allnames = list(OrderedDict.fromkeys(
        [c for i in [base] + [j for j in range(n) if j != base]
         for c in per[i]]))
    inb = [c for c in allnames if c in per[base]]
    inb.sort(key=lambda c: -per[base][c].metrics.get("T_ps", 0.0))
    rest = [c for c in allnames if c not in per[base]]
    rest.sort(key=lambda c: -tmax(c))
    names = inb + rest
    # power nets (power_nets) are records too, flagged pw; the tables and
    # CSV totals are of the signal nets (matched)
    pwr = set(c for c in names if any(
        c in p and p[c].graph.is_power for p in per))
    matched = [c for c in names if all(c in p for p in per) and
               c not in pwr]
    rank = sorted(names, key=lambda c: -tmax(c))
    det = set(rank if not detail_nets or detail_nets <= 0
              else rank[:int(detail_nets)]) | pwr
    anames, aidx, apw = [], {}, []
    recs, own = [None] * n, [None] * n
    for i in [base] + [j for j in range(n) if j != base]:
        run = runs[i]
        pf = pin_maps[i]
        rr, oo = [], []
        for x, c in enumerate(names):
            nr = per[i].get(c)
            if nr is None:
                rr.append(None)
                oo.append("")
                continue
            rb = recs[base][x] if i != base else None
            pref = dict((a["t"], a["s"]) for a in rb["a"]) if rb else None
            rec = net_record(run, nr, cfgs[i], c in det, pf, pref)
            if nr.graph.is_power:
                rec["pw"] = 1
            if c in det:
                rec["ag"] = aggr_pairs(nr.graph, run["nl"],
                                       len(run["layers"].names),
                                       net_maps[i], anames, aidx, apw)
            rr.append(rec)
            oo.append(nr.name)
        recs[i] = rr
        own[i] = oo
    groupings = [Grouping.from_cfg(run["layers"].names, cfgs[i])
                 for i, run in enumerate(runs)]
    data = {"base": base, "mode": mode, "labels": list(labels),
            "nets": names, "own": own, "recs": recs,
            "net_rows": [[lab, kind] for _, lab, kind in NET_ROWS],
            "detail_nets": len(det), "nmatched": len(matched),
            "unmatched": [[c for c in names if c in per[base] and
                           c not in per[i]][:200] for i in range(n)],
            "extra": [[c for c in names if c in per[i] and
                       c not in per[base]][:200] for i in range(n)],
            "dups": [[i, c, o] for i, c, o in dups],
            "power": sorted(pwr), "anames": anames,
            "apower": [bool(p or a in pwr) for a, p in zip(anames, apw)],
            "settings": settings_diff(cfgs),
            "checks": consistency(runs, cfgs, labels)}
    return data, {"names": names, "matched": matched, "recs": recs,
                  "groupings": groupings, "runs": runs, "labels": labels,
                  "base": base, "own": own}


def settings_diff(cfgs):
    """[[setting, [value per netlist]]] for the settings that differ."""
    from .config import SETTINGS, fmt_value
    out = []
    for k, _, _ in SETTINGS:
        vals = [fmt_value(c.get(k), k) for c in cfgs]
        if len(set(vals)) > 1:
            out.append([k, vals])
    return out


def consistency(runs, cfgs, labels):
    """Warnings about settings that make the numbers of the netlists
    differ for other reasons than the netlists themselves."""
    out = []
    # ground layers: compare the flag of every layer found in two or more
    # netlists (by name rule or below the ground plane)
    lays = [r["layers"] for r in runs]
    diff = []
    for c in lays[0].names:
        flags = [(l, bool(L.is_ground[L.index[c]]))
                 for l, L in zip(labels, lays)
                 if c in getattr(L, "present", L.index)]
        if len(flags) > 1 and len(set(f for _, f in flags)) > 1:
            diff.append("%s (ground in %s)" % (c, ", ".join(
                l for l, f in flags if f)))
    if diff:
        out.append("ground layers differ: %s; their capacitors are ground "
                   "in one netlist and coupling or unknown in another; set "
                   "ground_layers or ground_z the same for all" %
                   "; ".join(diff))
    gz = [L.ground_z for L in lays]
    if len(set(g is None for g in gz)) > 1:
        out.append("info: ground plane (ground_z) only for %s; nodes "
                   "without a layer below it are ground only there" %
                   ", ".join(l for l, g in zip(labels, gz) if g is not None))
    for key, what in (("miller_factor", "Miller factor"),
                      ("driver_res", "driver resistance"),
                      ("short_threshold", "short threshold"),
                      ("power_nets", "power nets")):
        vals = [c.get(key) for c in cfgs]
        if len(set(str(v) for v in vals)) > 1:
            out.append("%s (%s) differs: %s" % (what, key, ", ".join(
                "%s %s" % (l, v) for l, v in zip(labels, vals))))
    return out


def tables(cmp, scope="all", net=None, sel="slowest", how="auto"):
    """Index tables of the comparison (the settings' groups):
    [(table, section, key, kind, [value per netlist])].  scope 'all': the
    nets found in every netlist (rows of the delay split: those with the
    split in every netlist); 'net': one common net name."""
    runs, G = cmp["runs"], cmp["groupings"]
    n = len(runs)
    idx = dict((c, k) for k, c in enumerate(cmp["names"]))
    rcl = [r["rc"].names for r in runs]
    rvia = [r["rc"].is_via for r in runs]
    R = cmp["recs"]
    b = cmp["base"]
    if scope == "net":
        k = idx[net]
        per = [net_rows(R[i][k], G[i], rcl[i], rvia[i], sel, R[b][k])
               for i in range(n)]
    else:
        nets = [idx[c] for c in cmp["matched"]]
        withM = [k for k in nets if all(
            (pick_arc(R[i][k], sel, R[b][k]) or {}).get("M") is not None
            for i in range(n))]
        per = []
        for i in range(n):
            full = aggregate([net_rows(R[i][k], G[i], rcl[i], rvia[i], sel,
                                       R[b][k]) for k in nets], how)
            dm = aggregate([net_rows(R[i][k], G[i], rcl[i], rvia[i], sel,
                                     R[b][k]) for k in withM], how)
            for key, e in dm.v.items():
                if key[0] in ("tdel", "sens"):
                    full.v[key] = e
            for key in list(full.v):
                if key[0] in ("tdel", "sens") and key not in dm.v:
                    del full.v[key]
            per.append(full)
    keys = OrderedDict()
    order = [cmp["base"]] + [i for i in range(n) if i != cmp["base"]]
    for t in SECTIONS:
        for s in SECTIONS[t]:
            for r in [per[i] for i in order]:
                for key, e in r.v.items():
                    if key[0] == t and key[1] == s:
                        keys.setdefault(key, e[0])
    return [(t, s, k, kind, [r.v[(t, s, k)][1] if (t, s, k) in r.v else
                             None for r in per])
            for (t, s, k), kind in keys.items()]


def rel(a, b):
    """Relative difference (b - a) / |a| in %, None when undefined."""
    if a is None or b is None or a == 0:
        return None
    return 100.0 * (b - a) / abs(a)


def write_csv(out, cmp):
    """compare_tables.csv (all matched nets), compare_nets.csv (every
    net: main values and differences to the base), compare_attribution.csv
    (per net: the delay change split by R of layer, Ccoupling of coupling
    group and Cground of layer).  Returns the file names."""
    import csv
    labels, base = cmp["labels"], cmp["base"]
    others = [i for i in range(len(labels)) if i != base]
    files = []
    p = os.path.join(out, "compare_tables.csv")
    hdr = ["table", "section", "index", labels[base]]
    for i in others:
        hdr += [labels[i], "diff_" + labels[i], "rel_pct_" + labels[i]]
    with open(p, "w") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(hdr)
        for t, s, k, kind, vals in tables(cmp):
            b = vals[base]
            row = [t, s, k, _fmt(b)]
            for i in others:
                v = vals[i]
                row += [_fmt(v), _fmt(None if v is None or b is None
                                      else v - b), _fmt(rel(b, v))]
            w.writerow(row)
    files.append(p)
    p = os.path.join(out, "compare_nets.csv")
    keys = [("T_ps", lambda r, a: a["T"] if a else None),
            ("d2m_ps", lambda r, a: a["d2m"] if a else None),
            ("reff_ohm", lambda r, a: a["reff"] if a else None),
            ("ctot_fF", lambda r, a: sum(x or 0 for x in r["c"])),
            ("cg_fF", lambda r, a: r["c"][0]),
            ("cc_fF", lambda r, a: (r["c"][1] or 0) + (r["c"][2] or 0)),
            ("wire_len_um", lambda r, a: r["m"][6])]
    with open(p, "w") as f:
        w = csv.writer(f, lineterminator="\n")
        hdr = ["net"] + ["own_" + l for l in labels]
        for k, _ in keys:
            hdr += ["%s_%s" % (k, l) for l in labels]
            hdr += ["%s_rel_pct_%s" % (k, labels[i]) for i in others]
        w.writerow(hdr)
        recs = cmp["recs"]
        for j, c in enumerate(cmp["names"]):
            row = [c] + [cmp["own"][i][j] for i in range(len(labels))]
            for k, fn in keys:
                vals = []
                for i in range(len(labels)):
                    r = recs[i][j]
                    vals.append(None if r is None else
                                fn(r, pick_arc(r, ref=recs[base][j])))
                row += [_fmt(v) for v in vals]
                row += [_fmt(rel(vals[base], vals[i])) for i in others]
            w.writerow(row)
    files.append(p)
    p = os.path.join(out, "compare_attribution.csv")
    G = cmp["groupings"]
    rcl = [r["rc"].names for r in cmp["runs"]]
    with open(p, "w") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["net", "netlist", "T_base_ps", "T_ps", "what", "key",
                    "ratio", "base_part_ps", "part_ps", "attributed_ps"])
        for c in cmp["matched"]:
            j = cmp["names"].index(c)
            for i in others:
                at = attribution(cmp["recs"][base][j], G[base], rcl[base],
                                 cmp["recs"][i][j], G[i], rcl[i])
                if at is None:
                    continue
                for what, k, g, pa, pb, v in at["rows"]:
                    w.writerow([c, labels[i], _fmt(at["TA"]), _fmt(at["TB"]),
                                what, k, _fmt(g), _fmt(pa), _fmt(pb),
                                _fmt(v)])
                w.writerow([c, labels[i], _fmt(at["TA"]), _fmt(at["TB"]),
                            "rest", "not explained by the ratios", "",
                            "", "", _fmt(at["rest"])])
    files.append(p)
    return files


def _fmt(v):
    if v is None:
        return ""
    return "%.6g" % v


def summary_lines(cmp, data):
    """Text for summary.txt."""
    labels, base = cmp["labels"], cmp["base"]
    others = [i for i in range(len(labels)) if i != base]
    out = ["COMPARISON (base %s; %d nets in every netlist)" % (
        labels[base], len(cmp["matched"])), "-" * 70]
    for i in range(len(labels)):
        if i == base:
            continue
        um = data["unmatched"][i]
        ex = data["extra"][i]
        if um or ex:
            out.append("%s: %d nets of the base missing%s; %d nets not in the "
                       "base%s" % (labels[i], len(um), (" (" + ", ".join(
                           um[:8]) + ")") if um else "", len(ex),
                           (" (" + ", ".join(ex[:8]) + ")") if ex else ""))
    for c in data["checks"]:
        out.append(c if c.startswith("info:") else "CHECK: " + c)
    for k, vals in data["settings"]:
        out.append("setting %s: %s" % (k, ", ".join(
            "%s %s" % (l, v) for l, v in zip(labels, vals))))
    out.append("")
    out.append("All nets in every netlist (sum of extensive rows, mean of "
               "the others):")
    hdr = "%-46s %12s" % ("index", labels[base][:12]) + "".join(
        " %12s %8s" % (labels[i][:12], "rel%") for i in others)
    out.append(hdr)
    last = None
    for t, s, k, kind, vals in tables(cmp):
        if t in ("res",) and s not in ("Reff (ohm)", "Reff by layer (ohm)"):
            continue
        if s == "Ccoupling by layer pair":
            continue
        if (t, s) != last:
            title = dict((a, b) for a, b, _ in TABLES)[t]
            out.append("[%s%s]" % (title, (": " + s) if s else ""))
            last = (t, s)
        b = vals[base]
        line = "  %-44s %12s" % (k[:44], _fmt(b))
        for i in others:
            r = rel(b, vals[i])
            line += " %12s %8s" % (_fmt(vals[i]), "" if r is None else
                                   "%+.2f" % r)
        out.append(line)
    # where the delay change comes from: the nets with the largest change
    G = cmp["groupings"]
    rcl = [r["rc"].names for r in cmp["runs"]]
    for i in others:
        rows = []
        for c in cmp["matched"]:
            j = cmp["names"].index(c)
            at = attribution(cmp["recs"][base][j], G[base], rcl[base],
                             cmp["recs"][i][j], G[i], rcl[i])
            if at is None or not at["TA"]:
                continue
            rows.append((c, at))
        if not rows:
            continue
        rows.sort(key=lambda r: -abs(r[1]["TB"] / r[1]["TA"] - 1.0))
        out.append("")
        out.append("DELAY CHANGE %s vs %s (slowest arc; parts from the ratio "
                   "of R per layer, Ccoupling per coupling group, Cground "
                   "per layer; rest: not explained)" % (
                       labels[i], labels[base]))
        out.append("  %-12s %10s %10s %8s  %s" % (
            "net", "T " + labels[base][:8], "T " + labels[i][:8], "rel%",
            "largest parts (ps)"))
        for c, at in rows[:12]:
            d = at["TB"] - at["TA"]
            parts = sorted([r for r in at["rows"] if r[5]],
                           key=lambda r: -abs(r[5]))[:4]
            txt = "; ".join("%s %s %+.3g" % (r[0], r[1], r[5])
                            for r in parts)
            if abs(at["rest"]) > 0.05 * abs(d) and at["rest"]:
                txt += "; rest %+.3g" % at["rest"]
            out.append("  %-12s %10.4g %10.4g %+8.2f  %s" % (
                c[:12], at["TA"], at["TB"], 100.0 * d / at["TA"], txt))
    return out
