"""Delay, effective resistance and sensitivities on RC meshes.

With the drivers held at 0 and G the conductance matrix of the other
nodes, c the node capacitances:

    G v = c          v_k   = Elmore delay at sink k
    G u = e_k        u_j   = R_kj, transfer resistance sink k <-> node j
    i_e(k) = (u_a - u_b) / R_e      current in e for 1 A into sink k
    i_e(C) = (v_a - v_b) / R_e      capacitor charging current in e

    T_k  = sum_e R_e i_e(k) i_e(C)  = sum_j c_j R_kj     (exact on meshes)
    dT_k / dR_e = i_e(k) i_e(C),    dT_k / dc_j = R_kj
    Reff_k = u_k = sum_e R_e i_e(k)^2,  dReff_k / dR_e = i_e(k)^2
    D2M_k = ln2 * m1^2 / sqrt(m2),  G m2 = c * v

Split of T_k by resistor class r and capacitor layer pair p (what-if,
sensitivity):  G V_p = c_p (the capacitance of pair p only),
    M[r, p] = sum_{e in r} i_e(k) (V_p(a) - V_p(b)),   sum M = T_k.
T is bilinear in (R of a class, C of a pair) on trees, so scaling R and C
by factors gives T' = sum sR[r] sC[p] M[r, p] exactly there; on meshes
the R part is first order.

Units inside: ohm, farad, second.
"""

import math

import numpy as np
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.linalg import splu

from .rcnet import CAP_GND, CAP_SIG, CAP_SELF, NetGraph, NetIndex, power_regex

try:                                    # optional fast path
    from sksparse.cholmod import cholesky as _cholesky
except Exception:                       # pragma: no cover
    _cholesky = None

LN2 = math.log(2.0)


def factorize(G):
    """Solver for the SPD matrix G (CHOLMOD when installed)."""
    G = G.tocsc()
    if _cholesky is not None:
        f = _cholesky(G)
        return lambda b: f(b)
    lu = splu(G, permc_spec="MMD_AT_PLUS_A")
    return lambda b: lu.solve(np.asarray(b, dtype=float))


class Solved(object):
    """Grounded conductance system of a net for a set of drivers."""

    def __init__(self, ng, drivers, r_scale=None):
        n = ng.n
        nc, lab = ng.components()
        drv = np.zeros(n, dtype=bool)
        drv[drivers] = True
        ok_comp = np.zeros(nc, dtype=bool)
        ok_comp[lab[drivers]] = True
        solvable = ok_comp[lab]
        unknown = solvable & ~drv
        self.open = ~solvable
        uidx = np.full(n, -1, dtype=np.int64)
        uidx[unknown] = np.arange(int(unknown.sum()))
        self.uidx = uidx
        self.nu = int(unknown.sum())
        self.n = n
        g = ng.e_g if r_scale is None else ng.e_g / r_scale
        self.g = g
        a, b = ng.e_a, ng.e_b
        ua, ub = uidx[a], uidx[b]
        rows = []
        cols = []
        vals = []
        m = ua >= 0
        rows.append(ua[m]); cols.append(ua[m]); vals.append(g[m])
        m = ub >= 0
        rows.append(ub[m]); cols.append(ub[m]); vals.append(g[m])
        m = (ua >= 0) & (ub >= 0)
        rows.append(ua[m]); cols.append(ub[m]); vals.append(-g[m])
        rows.append(ub[m]); cols.append(ua[m]); vals.append(-g[m])
        self.solve = None
        if self.nu:
            G = coo_matrix((np.concatenate(vals),
                            (np.concatenate(rows), np.concatenate(cols))),
                           shape=(self.nu, self.nu))
            self.solve = factorize(G)
        self.ea, self.eb = a, b
        # edges inside open components carry no current
        self.e_live = solvable[a] & solvable[b]

    def full(self, x_u):
        """Vector on all compressed nodes (drivers 0, open nan)."""
        out = np.zeros(self.n) if x_u.ndim == 1 else \
            np.zeros((self.n, x_u.shape[1]))
        out[self.uidx >= 0] = x_u
        out[self.open] = np.nan
        return out

    def potentials(self, rhs_nodes):
        """Solve G x = rhs (rhs given on all nodes)."""
        if not self.nu:
            return np.where(self.open, np.nan, 0.0)
        return self.full(self.solve(rhs_nodes[self.uidx >= 0]))

    def unit_solves(self, nodes):
        """Columns u for unit injections at the given nodes."""
        k = len(nodes)
        if not self.nu or k == 0:
            return np.zeros((self.n, k))
        rhs = np.zeros((self.nu, k))
        ui = self.uidx[nodes]
        has = ui >= 0
        rhs[ui[has], np.nonzero(has)[0]] = 1.0
        x = self.solve(rhs)
        if x.ndim == 1:
            x = x.reshape(-1, 1)
        return self.full(x)

    def edge_drop(self, x):
        d = x[self.ea] - x[self.eb]
        d = np.where(self.e_live if d.ndim == 1 else self.e_live[:, None],
                     d, 0.0)
        return np.nan_to_num(d)


class SinkDetail(object):
    """Per-element decomposition for one sink (arrays over the net's
    edges / capacitor sides)."""
    __slots__ = ("index", "name", "T", "reff", "contrib_r", "reff_r",
                 "cur", "contrib_c", "R_kj", "M")


class ArcResult(object):
    pass


class NetResult(object):
    pass


def _cls_sum(cls, w, n):
    return np.bincount(cls, weights=w, minlength=n)


def cap_pairs(ng, nlayers):
    """Layer pair code per capacitor side: own * (nlayers + 2) + other.
    own: the side's layer (nlayers: unknown); other: the layer at the
    other end (nlayers: unknown, nlayers + 1: ground, also for ground
    layer nodes and ground_z)."""
    own = np.where(ng.cap_lown >= 0, ng.cap_lown, nlayers)
    oth = np.where(ng.cap_kind == CAP_GND, nlayers + 1,
                   np.where(ng.cap_loth >= 0, ng.cap_loth, nlayers))
    return own * (nlayers + 2) + oth


def layer_cap_groups(ng, w, nlayers):
    """Capacitor side weights w split into layer groups: ground and
    same-layer coupling to their layer, coupling between two layers half
    to each, unknown layer to group nlayers.  Returns the node x group
    matrix."""
    own = np.where(ng.cap_lown >= 0, ng.cap_lown, nlayers)
    oth = np.where((ng.cap_kind != 0) & (ng.cap_loth >= 0), ng.cap_loth, own)
    two = oth != own
    out = np.zeros((ng.n, nlayers + 1))
    np.add.at(out, (ng.cap_node, own), w * np.where(two, 0.5, 1.0))
    np.add.at(out, (ng.cap_node[two], oth[two]), 0.5 * w[two])
    return out


def analyze_arc(ng, arc, cfg, ncls, keep_detail, nlayers=None):
    """Elmore / D2M / Reff for every sink of an arc; per-element
    decomposition for the slowest max_sinks sinks, full arrays kept for
    the slowest keep_detail sinks.  With nlayers, the kept sinks also get
    M[resistor class, capacitor layer pair] (pairs in res.pairs, codes of
    cap_pairs): the Elmore delay split by both (sum = T), for the R / C
    scaling what-if and the sensitivities of layers and groups."""
    mf = cfg["miller_factor"]
    res = ArcResult()
    res.trans = arc.trans
    res.driver_names = arc.driver_names
    res.sink_names = [s[1] for s in arc.sinks]
    sinks = np.array([s[0] for s in arc.sinks], dtype=np.int64)
    res.sink_nodes = sinks
    sol = Solved(ng, arc.drivers)
    c = ng.node_cap(mf)
    v = sol.potentials(c)
    m2 = sol.potentials(np.nan_to_num(c * v))
    T = v[sinks]
    M2 = m2[sinks]
    with np.errstate(divide="ignore", invalid="ignore"):
        d2m = np.where((M2 > 0) & (T > 0), LN2 * T * T / np.sqrt(M2), 0.0)
    res.T = T
    res.d2m = d2m
    res.open = np.isnan(T)
    cg, cs, cp, cself = ng.cap_totals()
    res.ctot = cg + cs + cp
    res.load = cfg["driver_res"] * res.ctot
    res.v = v
    ic = sol.edge_drop(v) * sol.g                  # charging current
    res.ic = ic
    wcap = ng.cap_weight(mf) * ng.cap_val
    gdu = {}                   # kept sink -> g * du (signed), for M
    order = np.argsort(-np.nan_to_num(T, nan=-1.0))
    order = order[~res.open[order]]
    det = order[:max(1, cfg["max_sinks"])]
    res.reff = np.full(len(sinks), np.nan)
    res.cls_delay = {}         # sink index -> per class delay
    res.cls_reff = {}
    res.details = {}
    env = np.zeros(len(ng.e_r))
    # input nets: every gate on its own (input_sinks)
    if arc.trans == "in":
        keep_detail = max(keep_detail, int(cfg.get("input_sinks", 0) or 0))
    keep = set(int(k) for k in order[:max(1, keep_detail)])
    block = 64
    for s0 in range(0, len(det), block):
        ks = det[s0:s0 + block]
        U = sol.unit_solves(sinks[ks])
        dU = sol.edge_drop(U)                      # (E, k)
        for j, k in enumerate(ks):
            u = np.nan_to_num(U[:, j])
            du = dU[:, j]
            ik = du * sol.g
            cr = du * sol.g * (v[ng.e_a] - v[ng.e_b])
            cr = np.where(sol.e_live, np.nan_to_num(cr), 0.0)
            rr = du * du * sol.g
            reff = float(u[sinks[k]])
            res.reff[k] = reff
            res.cls_delay[int(k)] = _cls_sum(ng.e_cls, cr, ncls)
            res.cls_reff[int(k)] = _cls_sum(ng.e_cls, rr, ncls)
            if T[k] > 0:
                env = np.maximum(env, cr / T[k])
            if int(k) in keep:
                d = SinkDetail()
                d.index = int(k)
                d.name = res.sink_names[k]
                d.T = float(T[k])
                d.reff = reff
                d.contrib_r = cr
                d.reff_r = rr
                d.cur = np.abs(ik)
                d.contrib_c = wcap * u[ng.cap_node]
                d.R_kj = u
                if nlayers is not None:
                    gdu[int(k)] = np.where(sol.e_live, sol.g * du, 0.0)
                res.details[int(k)] = d
    res.env = env
    if nlayers is not None:
        _pair_split(ng, res, sol, wcap, nlayers, ncls, gdu)
    res.worst = int(order[0]) if len(order) else -1
    res.detail_order = [int(k) for k in order[:max(1, keep_detail)]]
    res.solved = sol
    return res


def _pair_split(ng, res, sol, wcap, nlayers, ncls, gdu):
    """d.M[resistor class, layer pair] for the kept sinks.  The pairs are
    solved in blocks so that the edge x pair array stays small."""
    codes = cap_pairs(ng, nlayers)
    live = wcap != 0
    pairs, col = np.unique(codes[live], return_inverse=True)
    res.pairs = pairs
    for k in gdu:
        res.details[k].M = np.zeros((ncls, len(pairs)))
    E = len(ng.e_r)
    if not len(pairs) or not sol.nu or not gdu or not E:
        return
    S = csr_matrix((np.ones(E), (ng.e_cls, np.arange(E))), shape=(ncls, E))
    node = ng.cap_node[live]
    w = wcap[live]
    step = max(1, int(4e6 // E))
    for c0 in range(0, len(pairs), step):
        c1 = min(len(pairs), c0 + step)
        m = (col >= c0) & (col < c1)
        CG = np.zeros((ng.n, c1 - c0))
        np.add.at(CG, (node[m], col[m] - c0), w[m])
        Vg = sol.full(np.atleast_2d(sol.solve(CG[sol.uidx >= 0]))
                      .reshape(sol.nu, -1))
        dV = np.nan_to_num(Vg[ng.e_a] - Vg[ng.e_b])
        for k, g in gdu.items():
            res.details[k].M[:, c0:c1] = S.dot(g[:, None] * dV)


def sink_detail(ng, ares, k, cfg):
    """Per-element decomposition of one sink of an analyzed arc (computed
    on demand, e.g. for the version diff)."""
    k = int(k)
    if k in ares.details:
        return ares.details[k]
    sol = ares.solved
    if ares.open[k]:
        return None
    U = sol.unit_solves(ares.sink_nodes[[k]])
    u = np.nan_to_num(U[:, 0])
    du = sol.edge_drop(U[:, 0])
    v = ares.v
    cr = du * sol.g * (v[ng.e_a] - v[ng.e_b])
    cr = np.where(sol.e_live, np.nan_to_num(cr), 0.0)
    d = SinkDetail()
    d.index = k
    d.name = ares.sink_names[k]
    d.T = float(ares.T[k])
    d.reff = float(u[ares.sink_nodes[k]])
    d.contrib_r = cr
    d.reff_r = du * du * sol.g
    d.cur = np.abs(du * sol.g)
    wcap = ng.cap_weight(cfg["miller_factor"]) * ng.cap_val
    d.contrib_c = wcap * u[ng.cap_node]
    d.R_kj = u
    ares.details[k] = d
    return d


def process_rank(ng, arc, ares, layers_names, cls_names, cfg, grouping=None):
    """Per layer elasticities of the worst sink delay and the delay
    change at +sigma (linear; resistance also exact when enabled).

    R knobs: every resistor class, and every merged layer of grouping
    (its member classes together).  C knobs: every layer, merged layer and
    cap group.  A capacitor between two different layers belongs half to
    each layer (the What-if rule: its factor is the mean of both layer
    factors), so the C elasticities of the layers add up to the share of
    the delay from capacitance (1); a cap group takes its capacitors
    whole.  Rows: knob, what (R / C), kind (layer / merged / group),
    members, elasticity, sigma, dT_lin_pct, dT_exact_pct."""
    k = ares.worst
    if k < 0 or k not in ares.details:
        return []
    d = ares.details[k]
    T = d.T
    if T <= 0:
        return []
    sig = cfg["process_sigma"]
    rows = []
    cd = ares.cls_delay[k]
    # a layer named like a merged layer is inside the merged knob only
    mnames = set(m.lower() for m in grouping.members) if grouping else set()
    rknobs = [(nm, "layer", [ci]) for ci, nm in enumerate(cls_names)
              if nm.lower() not in mnames]
    cidx = dict((nm.lower(), ci) for ci, nm in enumerate(cls_names))
    if grouping is not None:
        for m, mem in grouping.members.items():
            idx = [cidx[x.lower()] for x in mem if x.lower() in cidx]
            if idx:
                rknobs.append((m, "merged", idx))
    for nm, kind, idx in rknobs:
        e = float(cd[idx].sum()) / T
        if abs(e) < 1e-6:
            continue
        s = _sigma(sig, nm, "r", cfg["process_sigma_r"])
        rows.append({"knob": nm, "what": "R", "kind": kind,
                     "members": [cls_names[i] for i in idx],
                     "elasticity": e, "sigma": s,
                     "dT_lin_pct": 100.0 * e * s, "dT_exact_pct": None})
    # capacitance: half of a two-layer capacitor to each layer
    nL = len(layers_names)
    cc = np.where(ng.cap_kind == CAP_SELF, 0.0, d.contrib_c)
    codes = cap_pairs(ng, nL)
    own, oth = codes // (nL + 2), codes % (nL + 2)
    two = (oth < nL) & (oth != own)
    lay = np.bincount(own, weights=np.where(two, 0.5, 1.0) * cc,
                      minlength=nL + 1)
    lay += np.bincount(np.where(two, oth, 0), weights=np.where(
        two, 0.5 * cc, 0.0), minlength=nL + 1)
    cknobs = [(nm, "layer", [li], lay[li]) for li, nm in
              enumerate(layers_names) if nm.lower() not in mnames]
    if lay[nL] != 0:
        # capacitors without a layer (the page shows them as '?' too)
        cknobs.append(("?", "layer", [], float(lay[nL])))
    if grouping is not None:
        lidx = dict((nm.lower(), li) for li, nm in enumerate(layers_names))
        for m, mem in grouping.members.items():
            idx = [lidx[x.lower()] for x in mem if x.lower() in lidx]
            if idx:
                cknobs.append((m, "merged", idx, float(lay[idx].sum())))
        if grouping.groups:
            uc, inv = np.unique(codes, return_inverse=True)
            per = np.bincount(inv, weights=cc, minlength=len(uc))
            gsum = {}
            for j, c in enumerate(uc):
                gs = grouping.pair_groups(*grouping.decode(c))
                if gs:
                    gsum[gs[0]] = gsum.get(gs[0], 0.0) + float(per[j])
            for g, _ in grouping.groups:
                if g in gsum:
                    cknobs.append((g, "group", [], gsum[g]))
    for nm, kind, idx, val in cknobs:
        e = float(val) / T
        if abs(e) < 1e-6:
            continue
        s = _sigma(sig, nm, "c", cfg["process_sigma_c"])
        rows.append({"knob": nm, "what": "C", "kind": kind,
                     "members": [layers_names[i] for i in idx],
                     "elasticity": e, "sigma": s,
                     "dT_lin_pct": 100.0 * e * s,
                     "dT_exact_pct": 100.0 * e * s})
    if cfg["process_exact"]:
        rs = sorted([r for r in rows if r["what"] == "R"],
                    key=lambda r: -abs(r["elasticity"]))[:12]
        c = ng.node_cap(cfg["miller_factor"])
        for r in rs:
            idx = [cidx[x.lower()] for x in r["members"]]
            scale = np.where(np.isin(ng.e_cls, idx), 1.0 + r["sigma"], 1.0)
            sol = Solved(ng, arc.drivers, r_scale=scale)
            v = sol.potentials(c)
            t2 = float(v[ares.sink_nodes[k]])
            r["dT_exact_pct"] = 100.0 * (t2 - T) / T
    rows.sort(key=lambda r: -abs(r["dT_lin_pct"]))
    return rows


def _sigma(table, name, key, default):
    """process_sigma entry of a layer, merged layer or cap group (name
    case-insensitive), else the default."""
    ent = table.get(name)
    if ent is None:
        low = str(name).lower()
        for k, v in table.items():
            if str(k).lower() == low:
                ent = v
                break
    if isinstance(ent, dict) and key in ent:
        return float(ent[key])
    return default


def find_necks(ng, ares, rc, nl, cfg):
    """Wires with high resistance per length and vias with high resistance
    or carrying the whole sink current, ranked by their delay share."""
    k = ares.worst
    if k < 0 or k not in ares.details:
        return []
    d = ares.details[k]
    T, Reff = d.T, d.reff
    if not T > 0:
        return []
    med = rc.medians(nl)
    out = []
    L = rc.length[ng.e_glob]
    cls = ng.e_cls
    via = rc.is_via[cls]
    with np.errstate(divide="ignore", invalid="ignore"):
        rpl = np.where(via, ng.e_r, ng.e_r / L)
        ratio = rpl / med[cls]
    dshare = d.contrib_r / T
    rshare = d.reff_r / Reff if Reff > 0 else np.zeros(len(ng.e_r))
    share = np.maximum(dshare, rshare)
    big = share >= cfg["neck_min_share"]
    neck = big & np.isfinite(ratio) & (ratio >= cfg["neck_factor"]) & \
        (via | (L > 1e-4))
    single = big & via & (d.cur >= cfg["single_via_share"])
    for e in np.nonzero(neck | single)[0]:
        kinds = []
        if neck[e]:
            kinds.append("via_high_R" if via[e] else "narrow_wire")
        if single[e]:
            kinds.append("single_via")
        g = ng.e_glob[e]
        out.append({
            "edge": int(e), "name": nl.r_name[g], "class": rc.names[cls[e]],
            "kind": "+".join(kinds), "R": float(ng.e_r[e]),
            "length": float(L[e]) if not via[e] else 0.0,
            "ratio": float(ratio[e]) if np.isfinite(ratio[e]) else None,
            "delay_share": float(dshare[e]), "reff_share": float(rshare[e]),
            "current_share": float(d.cur[e]),
            "x1": float(nl.node_x[nl.r_a[g]]), "y1": float(nl.node_y[nl.r_a[g]]),
            "x2": float(nl.node_x[nl.r_b[g]]), "y2": float(nl.node_y[nl.r_b[g]]),
        })
    out.sort(key=lambda r: -max(r["delay_share"], r["reff_share"]))
    return out


def analyze_power(ng, cfg, ncls, rng):
    """Port -> device pin effective resistance and an IR map with equal
    currents into all pins."""
    res = ArcResult()
    res.trans = "power"
    pins = ng.power_pins()
    res.sink_names = [p[1] for p in pins]
    res.sink_nodes = np.array([p[0] for p in pins], dtype=np.int64)
    res.driver_names = ["port:" + ng.port_names[c] for c in ng.ports]
    if not ng.ports or not pins:
        res.ok = False
        return res
    res.ok = True
    sol = Solved(ng, np.array(ng.ports, dtype=np.int64))
    nodes = res.sink_nodes
    rhs = np.bincount(nodes, minlength=ng.n) / float(len(nodes))
    V = sol.potentials(rhs)
    i = sol.edge_drop(V) * sol.g
    p = i * i * ng.e_r
    res.ir_v = V
    res.ir_cur = np.abs(i)
    res.ir_share = p / p.sum() if p.sum() > 0 else p
    res.cls_ir = _cls_sum(ng.e_cls, res.ir_share, ncls)
    sel = np.arange(len(nodes))
    if len(sel) > cfg["max_power_pins"]:
        sel = np.sort(rng.choice(len(sel), cfg["max_power_pins"],
                                 replace=False))
    res.reff = np.full(len(nodes), np.nan)
    worst = (-1.0, -1)
    for s0 in range(0, len(sel), 64):
        ks = sel[s0:s0 + 64]
        U = sol.unit_solves(nodes[ks])
        for j, k in enumerate(ks):
            r = U[nodes[k], j]
            res.reff[k] = r
            if np.isfinite(r) and r > worst[0]:
                worst = (r, k)
    res.worst = int(worst[1])
    res.open = np.isnan(res.reff) & np.isin(np.arange(len(nodes)), sel)
    res.cls_reff = {}
    res.details = {}
    if res.worst >= 0:
        U = sol.unit_solves(nodes[[res.worst]])
        du = sol.edge_drop(U[:, 0])
        rr = du * du * sol.g
        res.cls_reff[res.worst] = _cls_sum(ng.e_cls, rr, ncls)
        d = SinkDetail()
        d.index = res.worst
        d.name = res.sink_names[res.worst]
        d.T = 0.0
        d.reff = float(res.reff[res.worst])
        d.contrib_r = np.zeros(len(rr))
        d.reff_r = rr
        d.cur = np.abs(du * sol.g)
        d.contrib_c = np.zeros(len(ng.cap_val))
        d.R_kj = np.nan_to_num(U[:, 0])
        res.details[res.worst] = d
    res.detail_order = [res.worst] if res.worst >= 0 else []
    res.solved = sol
    return res


def complexity(ng, nres, rc, nl):
    """Layer / topology / coupling complexity and coupling sensitivity of
    a signal net (uses the slowest arc's worst sink)."""
    m = {}
    m["nodes"] = int(ng.n)
    m["res"] = int(len(ng.e_r))
    m["caps"] = int(len(ng.cap_val))
    m["loops"] = ng.loops()
    cls = ng.e_cls
    via = rc.is_via[cls] if len(cls) else np.zeros(0, bool)
    L = rc.length[ng.e_glob]
    wire_len = {}
    for ci in np.unique(cls[~via]) if len(cls) else []:
        mm = (cls == ci) & ~via & np.isfinite(L)
        wire_len[rc.names[ci]] = float(L[mm].sum())
    m["layers"] = len(wire_len)
    tot = sum(wire_len.values())
    if tot > 0:
        p = np.array([v / tot for v in wire_len.values() if v > 0])
        m["eff_layers"] = float(math.exp(-(p * np.log(p)).sum()))
    else:
        m["eff_layers"] = float(len(wire_len))
    m["wire_len_um"] = tot
    m["vias"] = int(via.sum())
    cg, cs, cp, cself = ng.cap_totals()
    ctot = cg + cs + cp
    m["ctot_fF"] = ctot * 1e15
    m["cc_ratio"] = (cs + cp) / ctot if ctot > 0 else 0.0
    agg = {}
    mm = (ng.cap_aggr >= 0) & (ng.cap_kind != CAP_SELF)
    for a, v in zip(ng.cap_aggr[mm], ng.cap_val[mm]):
        agg[a] = agg.get(a, 0.0) + v
    m["aggressors"] = len(agg)
    if agg:
        vals = np.array(sorted(agg.values(), reverse=True))
        p = vals / vals.sum()
        m["eff_aggressors"] = float(1.0 / (p * p).sum())
        m["top3_share"] = float(p[:3].sum())
    else:
        m["eff_aggressors"] = 0.0
        m["top3_share"] = 0.0
    m["sinks"] = 0
    m["T_ps"] = 0.0
    m["reff_ohm"] = 0.0
    m["coupling_delay_share"] = 0.0
    m["miller_swing"] = 0.0
    m["path_vias"] = 0
    best = None
    for a in nres.arcs:
        if a.worst >= 0 and a.worst in a.details:
            if best is None or a.T[a.worst] > best.T[best.worst]:
                best = a
    if best is not None:
        d = best.details[best.worst]
        m["sinks"] = max(len(a.sink_names) for a in nres.arcs)
        m["T_ps"] = d.T * 1e12
        m["reff_ohm"] = d.reff
        m["d2m_ps"] = float(best.d2m[best.worst]) * 1e12
        sig = ng.cap_kind == CAP_SIG
        tsig = float(d.contrib_c[sig].sum())
        mf = nres.mf
        if d.T > 0:
            m["coupling_delay_share"] = tsig / d.T
            unit = tsig / mf if mf > 0 else float(
                (ng.cap_val[sig] * d.R_kj[ng.cap_node[sig]]).sum())
            m["miller_swing"] = 2.0 * unit / d.T
        m["path_vias"] = int(((d.cur >= 0.5) & via).sum())
        m["worst_arc"] = best.trans
        m["worst_sink"] = d.name
    return m


def analyze_netlist(nl, layers, rc, cfg, nets=None, keep_detail=None,
                    progress=None):
    """Analyze the given net ids (default: all detailed nets with
    resistors).  Returns a list of NetResult."""
    preg = power_regex(cfg)
    idx = NetIndex(nl, rc)
    if hasattr(layers, "ground_nodes"):
        idx.set_ground(layers.ground_nodes(nl, rc), layers.is_ground)
    if nets is None:
        nets = sorted(nl.detailed_nets)
    if keep_detail is None:
        keep_detail = cfg["view_sinks"]
    ncls = len(rc.names)
    rng = np.random.RandomState(1)
    from .groups import Grouping
    grouping = Grouping.from_cfg(layers.names, cfg)
    pw_net = np.array([bool(preg.search(n)) for n in nl.nets], dtype=bool)
    rc.medians(nl, ~pw_net[idx.r_net] if len(idx.r_net) else None)
    out = []
    for k, net in enumerate(nets):
        ng = NetGraph(idx, net, cfg, layers, preg)
        nr = NetResult()
        nr.net = net
        nr.name = ng.name
        nr.graph = ng
        nr.mf = cfg["miller_factor"]
        nr.arcs = []
        nr.power = None
        nr.necks = []
        nr.process = {}
        nr.metrics = {}
        if ng.n == 0:
            continue
        if ng.is_power:
            if len(ng.e_r):
                nr.power = analyze_power(ng, cfg, ncls, rng)
        else:
            for arc in ng.arcs():
                a = analyze_arc(ng, arc, cfg, ncls, keep_detail,
                                len(layers.names))
                a.arc = arc
                nr.arcs.append(a)
                nr.process[arc.trans] = process_rank(
                    ng, arc, a, layers.names, rc.names, cfg, grouping)
            worst = None
            for a in nr.arcs:
                if a.worst >= 0 and (worst is None or
                                     a.T[a.worst] > worst.T[worst.worst]):
                    worst = a
            if worst is not None:
                nr.necks = find_necks(ng, worst, rc, nl, cfg)
                nr.neck_arc = worst.trans
            nr.metrics = complexity(ng, nr, rc, nl)
        out.append(nr)
        if progress:
            progress(k + 1, len(nets), nr)
    return out, idx


def main_path(ng, u, sink, drivers):
    """Dominant current path driver -> sink: from the sink, follow the
    resistor that carries the largest part of the current (1 A injected at
    the sink, potentials u) towards lower potential until a driver.
    Returns (nodes, edges) in driver -> sink order."""
    adj = getattr(ng, "_adj", None)
    if adj is None:
        E = len(ng.e_a)
        ends = np.concatenate([ng.e_a, ng.e_b])
        other = np.concatenate([ng.e_b, ng.e_a])
        eid = np.concatenate([np.arange(E), np.arange(E)])
        order = np.argsort(ends, kind="stable")
        ptr = np.searchsorted(ends[order], np.arange(ng.n + 1))
        adj = (ptr, other[order], eid[order])
        ng._adj = adj
    ptr, nbr, eid = adj
    drv = set(int(d) for d in drivers)
    cur = int(sink)
    nodes = [cur]
    edges = []
    seen = set([cur])
    while cur not in drv:
        a, b = ptr[cur], ptr[cur + 1]
        if a == b:
            break
        nb = nbr[a:b]
        es = eid[a:b]
        flow = (u[cur] - u[nb]) * ng.e_g[es]
        j = int(np.argmax(flow))
        if not flow[j] > 0:
            break
        cur = int(nb[j])
        if cur in seen:
            break
        seen.add(cur)
        edges.append(int(es[j]))
        nodes.append(cur)
    nodes.reverse()
    edges.reverse()
    return nodes, edges
