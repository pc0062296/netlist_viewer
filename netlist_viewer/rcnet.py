"""Per-net RC graph: shorts merged, resistor edges, node capacitances,
device pins, drivers and sinks (arcs)."""

import re

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

CAP_GND, CAP_SIG, CAP_POW, CAP_SELF = 0, 1, 2, 3
CAP_KIND_NAMES = ("gnd", "cc", "cc_pwr", "self")


class Arc(object):
    """drivers: compressed node ids held at 0; sinks: list of
    (compressed node, name)."""

    def __init__(self, trans, drivers, driver_names, sinks):
        self.trans = trans
        self.drivers = drivers
        self.driver_names = driver_names
        self.sinks = sinks


class NetIndex(object):
    """Grouping of nodes, resistors, capacitors and pins by net."""

    def __init__(self, nl, rc):
        self.nl = nl
        self.rc = rc
        nn = len(nl.nets)
        self.node_order = np.argsort(nl.node_net, kind="stable")
        self.node_start = np.searchsorted(nl.node_net[self.node_order],
                                          np.arange(nn + 1))
        rnet = nl.node_net[nl.r_a] if len(nl.r_a) else np.zeros(0, np.int64)
        rnet_b = nl.node_net[nl.r_b] if len(nl.r_b) else rnet
        self.cross_r = int((rnet != rnet_b).sum())
        self.r_order = np.argsort(rnet, kind="stable")
        self.r_start = np.searchsorted(rnet[self.r_order], np.arange(nn + 1))
        self.r_net = rnet
        self.r_net_b = rnet_b
        # capacitor sides: (cap, own node, other node, own layer, other)
        ca, cb = nl.c_a, nl.c_b
        na = nl.node_net[ca] if len(ca) else np.zeros(0, np.int64)
        nb = np.where(cb >= 0, nl.node_net[np.where(cb >= 0, cb, 0)], -1) \
            if len(cb) else np.zeros(0, np.int64)
        idx = np.arange(len(ca))
        two = (cb >= 0) & (na != nb)
        self.cs_cap = np.concatenate([idx, idx[two]])
        self.cs_node = np.concatenate([ca, cb[two]])
        self.cs_other = np.concatenate([cb, ca[two]])
        self.cs_net = np.concatenate([na, nb[two]])
        self.cs_lown = np.concatenate([rc.cap_la, rc.cap_lb[two]])
        self.cs_loth = np.concatenate([rc.cap_lb, rc.cap_la[two]])
        self.cs_ground = np.zeros(len(self.cs_cap), dtype=bool)
        self.c_order = np.argsort(self.cs_net, kind="stable")
        self.c_start = np.searchsorted(self.cs_net[self.c_order],
                                       np.arange(nn + 1))
        self.pins = [[] for _ in range(nn)]
        for inst in nl.instances:
            for term, node in inst.pins:
                self.pins[nl.node_net[node]].append((node, inst, term))

    def set_ground(self, gnode, glayer):
        """Capacitor sides whose other end is ground: a node on a ground
        layer (gnode per node) or a ground layer attribute (glayer per
        canonical layer).  They count as ground capacitors."""
        oth = self.cs_other
        has = oth >= 0
        g = has & gnode[np.where(has, oth, 0)]
        lo = self.cs_loth
        g |= has & (lo >= 0) & np.append(glayer, False)[lo]
        self.cs_ground = g

    def nodes(self, net):
        return self.node_order[self.node_start[net]:self.node_start[net + 1]]

    def res(self, net):
        return self.r_order[self.r_start[net]:self.r_start[net + 1]]

    def cap_sides(self, net):
        return self.c_order[self.c_start[net]:self.c_start[net + 1]]


class NetGraph(object):
    """Compressed RC graph of one net.

    n            number of compressed nodes
    comp[l]      compressed id of local node l (local = index in gnodes)
    e_glob       global resistor ids of the edges; e_a, e_b, e_r, e_g
    e_cls        resistor class per edge
    cap_*        capacitor sides of this net
    node_c       capacitance per compressed node for a Miller factor
    """

    def __init__(self, idx, net, cfg, layers, power_re):
        nl = idx.nl
        rc = idx.rc
        self.net = net
        self.name = nl.nets[net]
        self.is_power = bool(power_re.search(self.name))
        gnodes = idx.nodes(net)
        self.gnodes = gnodes
        nloc = len(gnodes)
        gidx = {}
        # global -> local via sorted search
        srt = np.argsort(gnodes)
        gs = gnodes[srt]

        def loc(g):
            p = np.searchsorted(gs, g)
            p = np.minimum(p, len(gs) - 1) if len(gs) else p
            ok = (gs[p] == g) if len(gs) else np.zeros(len(g), bool)
            return np.where(ok, srt[p], -1)
        self._loc = loc
        ridx = idx.res(net)
        same = idx.r_net_b[ridx] == net
        ridx = ridx[same]
        la = loc(nl.r_a[ridx])
        lb = loc(nl.r_b[ridx])
        rv = nl.r_val[ridx]
        short = rv <= cfg["short_threshold"]
        # merge shorts
        if short.any() and nloc:
            m = coo_matrix((np.ones(int(short.sum())),
                            (la[short], lb[short])), shape=(nloc, nloc))
            _, lab = connected_components(m, directed=False)
        else:
            lab = np.arange(nloc)
        # compress labels to 0..n-1
        uniq, comp = np.unique(lab, return_inverse=True)
        self.n = len(uniq)
        self.comp = comp
        keep = ~short
        ea = comp[la[keep]] if nloc else np.zeros(0, np.int64)
        eb = comp[lb[keep]] if nloc else np.zeros(0, np.int64)
        loop = ea == eb
        sel = np.nonzero(keep)[0][~loop]
        self.e_glob = ridx[sel]
        self.e_a = ea[~loop]
        self.e_b = eb[~loop]
        self.e_r = rv[sel]
        self.e_g = 1.0 / self.e_r
        self.e_cls = rc.cls[self.e_glob]
        self.n_short = int(short.sum())
        # coordinates of compressed nodes: first member with coordinates
        x = nl.node_x[gnodes]
        y = nl.node_y[gnodes]
        lay = rc.node_canon[gnodes]
        ok = np.isfinite(x) & np.isfinite(y)
        cx = np.full(self.n, np.nan)
        cy = np.full(self.n, np.nan)
        cl = np.full(self.n, -1, dtype=np.int64)
        order = np.nonzero(ok)[0][::-1]
        cx[comp[order]] = x[order]
        cy[comp[order]] = y[order]
        cl[comp[order]] = lay[order]
        nolay = cl < 0
        if nolay.any():
            order2 = np.nonzero(lay >= 0)[0][::-1]
            tmp = np.full(self.n, -1, dtype=np.int64)
            tmp[comp[order2]] = lay[order2]
            cl[nolay] = tmp[nolay]
        self.cx, self.cy, self.clayer = cx, cy, cl
        # names: one representative per compressed node
        rep = np.zeros(self.n, dtype=np.int64)
        rep[comp[::-1]] = np.arange(nloc)[::-1]
        self.rep_global = gnodes[rep] if nloc else rep
        # capacitors
        cs = idx.cap_sides(net)
        self.cap_glob = idx.cs_cap[cs]
        self.cap_node = comp[loc(idx.cs_node[cs])] if len(cs) else \
            np.zeros(0, np.int64)
        other = np.where(idx.cs_ground[cs], -1, idx.cs_other[cs])
        self.cap_gl = idx.cs_ground[cs]
        self.cap_val = nl.c_val[self.cap_glob]
        self.cap_lown = idx.cs_lown[cs]
        self.cap_loth = idx.cs_loth[cs]
        aggr = np.where(other >= 0, nl.node_net[np.where(other >= 0, other,
                                                         0)], -1)
        self.cap_aggr = aggr
        self.cap_other = other
        kind = np.full(len(cs), CAP_GND, dtype=np.int64)
        if len(cs):
            pw = np.array([bool(power_re.search(nl.nets[a])) if a >= 0
                           else False for a in aggr], dtype=bool)
            kind[(aggr >= 0) & pw] = CAP_POW
            kind[(aggr >= 0) & ~pw] = CAP_SIG
            kind[aggr == net] = CAP_SELF
        self.cap_kind = kind
        # pins
        self.pins = []
        for node, inst, term in idx.pins[net]:
            p = loc(np.array([node]))[0]
            if p >= 0:
                self.pins.append((int(comp[p]), inst, term))
        ports = [int(comp[p]) for p in loc(np.asarray(
            [g for g in nl.port_nodes if nl.node_net[g] == net],
            dtype=np.int64)) if p >= 0] if len(nl.port_nodes) else []
        self.ports = sorted(set(ports))
        self.port_names = dict((c, nl.node_names[self.rep_global[c]])
                               for c in self.ports)
        self.cfg = cfg

    # ---- capacitance ----------------------------------------------------
    def cap_weight(self, mf):
        """Weight per capacitor side in the Elmore sum."""
        w = np.ones(len(self.cap_val))
        w[self.cap_kind == CAP_SIG] = mf
        w[self.cap_kind == CAP_SELF] = 0.0
        return w

    def node_cap(self, mf):
        return np.bincount(self.cap_node, weights=self.cap_val *
                           self.cap_weight(mf), minlength=self.n)

    def cap_totals(self):
        k = self.cap_kind
        v = self.cap_val
        cg = float(v[k == CAP_GND].sum())
        cs = float(v[k == CAP_SIG].sum())
        cp = float(v[k == CAP_POW].sum())
        cself = float(v[k == CAP_SELF].sum())
        return cg, cs, cp, cself

    # ---- topology -------------------------------------------------------
    def components(self):
        if self.n == 0:
            return 0, np.zeros(0, np.int64)
        m = coo_matrix((np.ones(len(self.e_a)), (self.e_a, self.e_b)),
                       shape=(self.n, self.n))
        return connected_components(m, directed=False)

    def loops(self):
        nc, _ = self.components()
        return int(len(self.e_a) - self.n + nc)

    # ---- arcs -----------------------------------------------------------
    def arcs(self):
        """Driver -> sink arcs following netlist_cmp rc:
        nets with P/N diffusion pins: rise (P pins) / fall (N pins) to
        gate pins, other device pins and ports; input nets (port, gates
        only): port -> gate pins.  Power nets: see power_pins()."""
        diff = ("d", "s")
        p_d = sorted(set(c for c, inst, t in self.pins
                         if inst.dtype == "p" and t in diff))
        n_d = sorted(set(c for c, inst, t in self.pins
                         if inst.dtype == "n" and t in diff))
        loads = []
        for c, inst, t in self.pins:
            if inst.dtype in "pn" and t == "g":
                loads.append((c, "%s:%s" % (inst.name, t)))
            elif inst.dtype == "o":
                loads.append((c, "%s:%s" % (inst.name, t)))
        arcs = []

        def names(nodes):
            out = []
            for c, inst, t in self.pins:
                if c in nodes:
                    out.append("%s:%s" % (inst.name, t))
            return out

        port_sinks = [(c, "port:" + self.port_names[c]) for c in self.ports]
        if p_d or n_d:
            for trans, drv in (("rise", p_d), ("fall", n_d)):
                if not drv:
                    continue
                ds = set(drv)
                sinks = [s for s in loads + port_sinks if s[0] not in ds]
                if sinks:
                    arcs.append(Arc(trans, np.array(drv, dtype=np.int64),
                                    names(ds), _uniq(sinks)))
        elif self.ports:
            ds = set(self.ports)
            sinks = [s for s in loads if s[0] not in ds]
            if sinks:
                arcs.append(Arc("in", np.array(self.ports, dtype=np.int64),
                                ["port:" + self.port_names[c]
                                 for c in self.ports], _uniq(sinks)))
        return arcs

    def power_pins(self):
        out = []
        seen = set()
        for c, inst, t in self.pins:
            nm = "%s:%s" % (inst.name, t)
            if nm not in seen:
                seen.add(nm)
                out.append((c, nm))
        return out


def _uniq(sinks):
    seen = set()
    out = []
    for c, nm in sinks:
        if nm in seen:
            continue
        seen.add(nm)
        out.append((c, nm))
    return out


class _PowerNets(object):
    """Power net test: power_nets, vdd_nets or vss_nets match and
    signal_nets does not."""

    def __init__(self, cfg):
        def comp(key):
            v = cfg.get(key) or ""
            return re.compile(v) if v else None
        self.p = comp("power_nets")
        self.v = comp("vdd_nets")
        self.s = comp("vss_nets")
        self.sig = comp("signal_nets")

    def search(self, name):
        if self.sig is not None and self.sig.search(name):
            return None
        for r in (self.v, self.s, self.p):
            if r is not None:
                m = r.search(name)
                if m:
                    return m
        return None


def power_regex(cfg):
    return _PowerNets(cfg)
