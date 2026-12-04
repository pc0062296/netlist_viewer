"""Signal paths through the devices of a cell.

From an input port net through the gates of the devices it drives,
across their channels to the output net (and on through further stages),
with the supply current from the VDD / VSS rails.  No device model is
needed; the model is static CMOS switching:

* net roles: vdd, vss (rails) or signal.  vdd_nets / vss_nets /
  signal_nets decide when set; otherwise a power net (power_nets) fed
  mostly by P devices is VDD, mostly by N devices VSS (or by its name).
* a stage X -> Y: for an output rise the pull-up network (P devices)
  between Y and a VDD rail, for a fall the pull-down network (N devices)
  to a VSS rail.  Channel paths may pass internal nets (series stacks:
  no port, no gate pin).  A channel path conducts if one of its devices
  is gated by X; its other devices are taken as on (series), parallel
  paths without a device gated by X as off.  Stages invert: a chain
  X -> Y -> Z alternates rise and fall.
* charge per volt of each net (capacitor charging current of the Elmore
  model, i_e = (v_a - v_b) / R_e with G v = c and the drivers held at 0):
  the input net from its port(s); a stage output from the channel pins
  of the conducting devices; c is the net capacitance plus path_pin_cap
  at every gate pin and path_port_load at the port(s) of the output.
* supply: the charge of a stage output enters at the rail port(s) and
  leaves at the rail side pins of the conducting devices (split equally
  between the parallel channel paths); through an internal net it goes
  from the device on the output side to the device on the rail side.

Edge currents are charge per volt (F); times path_vdd the charge per
transition.  The page turns that into an average current over a
transition time and a current density per wire width.
"""

import re
from collections import deque

import numpy as np

from .analysis import Solved

VDD, VSS, SIG = "vdd", "vss", "signal"


class Device(object):
    __slots__ = ("name", "type", "node", "net")

    def __init__(self, name, typ, node, net):
        self.name = name
        self.type = typ          # 'p' or 'n'
        self.node = node         # term -> global node id
        self.net = net           # term -> net id

    def other(self, side):
        return self.net["s"] if side == "d" else self.net["d"]


def _rx(cfg, key):
    v = cfg.get(key) or ""
    return re.compile(v) if v else None


def net_roles(nl, cfg, devices):
    """Role of every net: VDD, VSS or SIG."""
    from .rcnet import power_regex
    preg = power_regex(cfg)
    rv, rs, rsig = _rx(cfg, "vdd_nets"), _rx(cfg, "vss_nets"), \
        _rx(cfg, "signal_nets")
    cnt = {}
    for d in devices:
        for t in ("d", "s"):
            c = cnt.setdefault(d.net[t], [0, 0])
            c[0 if d.type == "p" else 1] += 1
    roles = []
    for n, name in enumerate(nl.nets):
        if rsig is not None and rsig.search(name):
            roles.append(SIG)
        elif rv is not None and rv.search(name):
            roles.append(VDD)
        elif rs is not None and rs.search(name):
            roles.append(VSS)
        elif preg.search(name):
            p, q = cnt.get(n, (0, 0))
            if p != q:
                roles.append(VDD if p > q else VSS)
            else:
                roles.append(VSS if re.search(r"(?i)vss|gnd|vbb|vpw",
                                              name) else VDD)
        else:
            roles.append(SIG)
    return roles


def devices_of(nl):
    out = []
    for inst in nl.instances:
        if inst.dtype not in ("p", "n"):
            continue
        t = dict(inst.pins)
        if not all(k in t for k in ("d", "g", "s")):
            continue
        node = dict((k, t[k]) for k in ("d", "g", "s"))
        net = dict((k, int(nl.node_net[v])) for k, v in node.items())
        out.append(Device(inst.name, inst.dtype, node, net))
    return out


class Topology(object):
    """Devices by channel net and by gate net, net roles, internal nets."""

    def __init__(self, nl, cfg):
        self.nl = nl
        self.devices = devices_of(nl)
        self.roles = net_roles(nl, cfg, self.devices)
        self.chan = {}
        self.gate = {}
        for d in self.devices:
            for side in ("d", "s"):
                self.chan.setdefault(d.net[side], []).append((d, side))
            self.gate.setdefault(d.net["g"], []).append(d)
        port_nets = set(int(nl.node_net[g]) for g in nl.port_nodes) \
            if len(nl.port_nodes) else set()
        self.port_nets = port_nets
        self.internal = set(
            n for n in self.chan if self.roles[n] == SIG and
            n not in port_nets and n not in self.gate)
        self.max_paths = 256
        self.max_depth = 6

    def pull_paths(self, y, typ, rail):
        """Channel paths of typ devices from net y to a net of role rail:
        lists of (device, side on the previous net, next net)."""
        out = []

        def dfs(net, seen, chain):
            if len(out) >= self.max_paths:
                return
            for d, side in self.chan.get(net, ()):
                if d.type != typ or any(c[0] is d for c in chain):
                    continue
                nxt = d.other(side)
                if nxt in seen:
                    continue
                step = chain + [(d, side, nxt)]
                if self.roles[nxt] == rail:
                    out.append(step)
                elif nxt in self.internal and len(step) < self.max_depth:
                    dfs(nxt, seen | set([nxt]), step)
        dfs(y, set([y]), [])
        return out

    def stage(self, x, y, trans):
        """Conducting channel paths of the stage x -> y for an output
        rise / fall, or [] when x does not switch y that way."""
        typ, rail = ("p", VDD) if trans == "rise" else ("n", VSS)
        paths = self.pull_paths(y, typ, rail)
        return [p for p in paths if any(d.net["g"] == x for d, _, _ in p)]

    def fanout(self, x):
        """Signal nets (not internal, not rails) whose pull network has a
        device gated by x."""
        out = set()
        for d in self.gate.get(x, ()):
            todo = [d.net["d"], d.net["s"]]
            seen = set()
            while todo:
                n = todo.pop()
                if n in seen:
                    continue
                seen.add(n)
                if self.roles[n] != SIG:
                    continue
                if n in self.internal:
                    for d2, side in self.chan.get(n, ()):
                        todo.append(d2.other(side))
                elif n != x:
                    out.add(n)
        return sorted(out)

    def inputs(self):
        """Input nets: signal nets with a port and gate pins, not driven
        by a device channel."""
        return sorted(n for n in self.port_nets
                      if self.roles[n] == SIG and n in self.gate and
                      n not in self.chan)

    def chains(self, x, max_stages):
        """Shortest stage chain from x to every net it reaches:
        {net: [x, n1, ..., net]}."""
        prev = {x: None}
        dq = deque([(x, 0)])
        while dq:
            n, k = dq.popleft()
            if k >= max_stages:
                continue
            for m in self.fanout(n):
                if m not in prev:
                    prev[m] = n
                    dq.append((m, k + 1))
        out = {}
        for m in prev:
            if m == x:
                continue
            seq = [m]
            while prev[seq[-1]] is not None:
                seq.append(prev[seq[-1]])
            out[m] = seq[::-1]
        return out


class PathNet(object):
    """Current of one net on a signal path: |i| per edge (F per volt of
    swing), its total charge per volt q, the main current path edges,
    the role (input / stage / output / internal / vdd / vss) and the
    signal direction on the net."""
    __slots__ = ("net", "name", "role", "trans", "cur", "q", "path",
                 "ok", "note", "entry", "exit")


class SignalPath(object):
    """inp -> out for an output transition trans; stages: list of dicts
    (inp, out, trans, devices, rail); nets: list of PathNet; devices:
    list of (Device, share of its stage charge, series flag, stage)."""


def _adjacency(ng):
    E = len(ng.e_a)
    ends = np.concatenate([ng.e_a, ng.e_b])
    eid = np.concatenate([np.arange(E), np.arange(E)])
    order = np.argsort(ends, kind="stable")
    start = np.searchsorted(ends[order], np.arange(ng.n + 1))
    return eid[order], start


def _walk(ng, adj, pot, cur, start, stop):
    """Edges from start down the potential to a stop node, at every step
    through the incident edge with the largest current."""
    eid, st = adj
    out = []
    u = int(start)
    seen = set([u])
    for _ in range(ng.n):
        if u in stop:
            break
        best, bc = -1, -1.0
        for k in range(st[u], st[u + 1]):
            e = eid[k]
            w = ng.e_b[e] if ng.e_a[e] == u else ng.e_a[e]
            if w in seen or not (pot[w] < pot[u]):
                continue
            if cur[e] > bc:
                best, bc = e, cur[e]
        if best < 0:
            break
        out.append(int(best))
        u = int(ng.e_b[best] if ng.e_a[best] == u else ng.e_a[best])
        seen.add(u)
    return out


class _NetData(object):
    """Graph, adjacency and pin lookup of one analyzed net."""

    def __init__(self, nr):
        self.nr = nr
        self.ng = nr.graph
        self.adj = None
        self.pin = {}
        for c, inst, t in self.ng.pins:
            self.pin[(inst.name, t)] = c

    def adjacency(self):
        if self.adj is None:
            self.adj = _adjacency(self.ng)
        return self.adj


def _charge(nd, drivers, cfg, extra_nodes, extra_cap, starts):
    """Charging current of a net with the given driver nodes."""
    ng = nd.ng
    c = ng.node_cap(cfg["miller_factor"]).copy()
    for n, v in zip(extra_nodes, extra_cap):
        c[n] += v
    drivers = np.array(sorted(set(drivers)), dtype=np.int64)
    sol = Solved(ng, drivers)
    v = np.nan_to_num(sol.potentials(c))
    cur = np.abs(sol.edge_drop(v) * sol.g)
    stop = set(int(x) for x in drivers)
    path = set()
    if len(ng.e_a):
        adj = nd.adjacency()
        for s0 in starts:
            path.update(_walk(ng, adj, v, cur, s0, stop))
    q = float(np.nansum(c[~sol.open]))
    return cur, q, sorted(path)


def _flow(nd, sinks_to, inject):
    """Current through a net held at sinks_to (nodes at 0) with charge
    injected at nodes (dict node -> amount)."""
    ng = nd.ng
    sinks_to = np.array(sorted(set(sinks_to)), dtype=np.int64)
    sol = Solved(ng, sinks_to)
    rhs = np.zeros(ng.n)
    for n, a in inject.items():
        rhs[n] += a
    V = np.nan_to_num(sol.potentials(rhs))
    cur = np.abs(sol.edge_drop(V) * sol.g)
    stop = set(int(x) for x in sinks_to)
    path = set()
    if len(ng.e_a):
        adj = nd.adjacency()
        for s0 in inject:
            path.update(_walk(ng, adj, V, cur, s0, stop))
    return cur, sorted(path)


def find_paths(run, cfg, log=None):
    """Signal paths of a run (list of SignalPath) and notes."""
    nl = run["nl"]
    topo = Topology(nl, cfg)
    notes = []
    if not topo.devices:
        return [], ["no P / N devices with d, g, s pins: no signal paths"], \
            topo
    data = {}
    for nr in run["results"]:
        data[nr.net] = _NetData(nr)
    wanted = []
    names = dict((n, i) for i, n in enumerate(nl.nets))
    lower = dict((n.lower(), i) for i, n in enumerate(nl.nets))
    for spec in cfg.get("signal_paths") or []:
        a, _, b = str(spec).partition(":")
        ia = names.get(a, lower.get(a.lower()))
        ib = names.get(b, lower.get(b.lower()))
        if ia is None or ib is None:
            notes.append("signal path %s: net not found" % spec)
            continue
        wanted.append((ia, ib))
    maxs = int(cfg.get("path_max_stages", 4))
    pairs = []
    if wanted:
        for ia, ib in wanted:
            ch = topo.chains(ia, maxs).get(ib)
            if ch is None:
                notes.append("signal path %s -> %s: no chain of device "
                             "stages (within %d stages)" % (
                                 nl.nets[ia], nl.nets[ib], maxs))
                continue
            pairs.append(ch)
    else:
        for x in topo.inputs():
            chs = topo.chains(x, maxs)
            # outputs with a port first, then by number of stages
            for y in sorted(chs, key=lambda m: (m not in topo.port_nets,
                                                len(chs[m]), nl.nets[m])):
                pairs.append(chs[y])
        if len(pairs) > cfg["max_signal_paths"]:
            notes.append("%d input -> output pairs, the first %d are kept "
                         "(max_signal_paths)" % (len(pairs),
                                                 cfg["max_signal_paths"]))
            pairs = pairs[:cfg["max_signal_paths"]]
    out = []
    for chain in pairs:
        for trans in ("rise", "fall"):
            p = _build(nl, topo, data, chain, trans, cfg)
            if p is not None:
                out.append(p)
    return out, notes, topo


def _opp(t):
    return "fall" if t == "rise" else "rise"


def _build(nl, topo, data, chain, trans, cfg):
    """SignalPath for a chain of nets [x, n1, ..., y] and the output
    transition trans, or None if a stage cannot switch that way."""
    pin_cap = float(cfg["path_pin_cap"]) * 1e-15
    port_load = float(cfg["path_port_load"]) * 1e-15
    ns = len(chain) - 1
    dirs = [None] * ns
    t = trans
    for k in range(ns - 1, -1, -1):
        dirs[k] = t
        t = _opp(t)
    stages = []
    for k in range(ns):
        cps = topo.stage(chain[k], chain[k + 1], dirs[k])
        if not cps:
            return None
        stages.append(cps)
    sp = SignalPath()
    sp.inp, sp.out, sp.trans = chain[0], chain[-1], trans
    sp.chain = chain
    sp.stages = []
    sp.nets = []
    sp.devices = []
    sp.notes = []
    rail_inj = {}               # rail net -> {node: charge}

    def gate_pins(nd, net):
        out = []
        for d in topo.gate.get(net, ()):
            c = nd.pin.get((d.name, "g"))
            if c is not None:
                out.append(c)
        return out

    def add_net(net, role, sig_trans, cur, q, path, ok, note=""):
        pn = PathNet()
        pn.net, pn.name, pn.role, pn.trans = net, nl.nets[net], role, \
            sig_trans
        pn.cur, pn.q, pn.path, pn.ok, pn.note = cur, q, path, ok, note
        sp.nets.append(pn)

    # ---- input net: from its port(s) -----------------------------------
    x = chain[0]
    nd = data.get(x)
    first_gates = set(d.name for cp in stages[0] for d, _, _ in cp
                      if d.net["g"] == x)
    if nd is None or not nd.ng.ports:
        add_net(x, "input", _opp(dirs[0]), None, 0.0, [], False,
                "no RC data or no port")
    else:
        gp = gate_pins(nd, x)
        starts = [nd.pin[(n, "g")] for n in sorted(first_gates)
                  if (n, "g") in nd.pin]
        cur, q, path = _charge(nd, nd.ng.ports, cfg, gp,
                                  [pin_cap] * len(gp), starts)
        add_net(x, "input", _opp(dirs[0]), cur, q, path, True)
    # ---- stages ----------------------------------------------------------
    for k in range(ns):
        y = chain[k + 1]
        cps = stages[k]
        last = k == ns - 1
        nd = data.get(y)
        drv = []
        for cp in cps:
            d, side, _ = cp[0]
            if nd is not None and (d.name, side) in nd.pin:
                drv.append(nd.pin[(d.name, side)])
        q = 0.0
        if nd is None or not drv:
            add_net(y, "output" if last else "stage", dirs[k], None, 0.0,
                    [], False, "no RC data")
        else:
            gp = gate_pins(nd, y)
            extra = list(gp)
            caps = [pin_cap] * len(gp)
            if last:
                extra += list(nd.ng.ports)
                caps += [port_load] * len(nd.ng.ports)
            if last:
                starts = list(nd.ng.ports) or list(gp)
            else:
                nxt = chain[k + 2]
                starts = [nd.pin[(d.name, "g")] for d in topo.gate.get(y, ())
                          if (d.name, "g") in nd.pin and any(
                              d2 is d for cp2 in stages[k + 1]
                              for d2, _, _ in cp2)]
                del nxt
            if not starts:
                starts = [int(np.argmax(np.nan_to_num(
                    nd.ng.node_cap(cfg["miller_factor"]))))]
            cur, q, path = _charge(nd, drv, cfg, extra, caps, starts)
            add_net(y, "output" if last else "stage", dirs[k], cur, q,
                    path, True)
        # devices, internal nets and rail injections of the stage
        npath = float(len(cps))
        share = {}
        series = set()
        internal = {}          # net -> (inject {node: a}, exit nodes)
        for cp in cps:
            for j, (d, side, nxt) in enumerate(cp):
                share[d.name] = share.get(d.name, 0.0) + 1.0 / npath
                if len(cp) > 1:
                    series.add(d.name)
                pin_out = "s" if side == "d" else "d"
                if j + 1 < len(cp):
                    # nxt is an internal net: in at this device, out at the
                    # next one
                    e = internal.setdefault(nxt, ({}, set()))
                    ndi = data.get(nxt)
                    if ndi is not None:
                        a = ndi.pin.get((d.name, pin_out))
                        b = ndi.pin.get((cp[j + 1][0].name, cp[j + 1][1]))
                        if a is not None:
                            e[0][a] = e[0].get(a, 0.0) + q / npath
                        if b is not None:
                            e[1].add(b)
                else:
                    ndr = data.get(nxt)
                    if ndr is not None:
                        a = ndr.pin.get((d.name, pin_out))
                        if a is not None:
                            r = rail_inj.setdefault(nxt, {})
                            r[a] = r.get(a, 0.0) + q / npath
                    else:
                        rail_inj.setdefault(nxt, {})
        devs = []
        for cp in cps:
            for d, _, _ in cp:
                if d.name not in [x0.name for x0 in devs]:
                    devs.append(d)
        for d in devs:
            sp.devices.append((d, share[d.name], d.name in series, k))
        rails = sorted(set(cp[-1][2] for cp in cps))
        sp.stages.append({"inp": chain[k], "out": y, "trans": dirs[k],
                          "devices": [d.name for d in devs],
                          "rails": [nl.nets[r] for r in rails], "q": q})
        for net, (inj, exits) in sorted(internal.items()):
            ndi = data.get(net)
            if ndi is None or not inj or not exits:
                add_net(net, "internal", dirs[k], None, 0.0, [], False,
                        "no RC data")
                continue
            cur, path = _flow(ndi, list(exits), inj)
            add_net(net, "internal", dirs[k], cur, sum(inj.values()), path,
                    True)
    # ---- rails -------------------------------------------------------------
    for net in sorted(rail_inj):
        inj = rail_inj[net]
        nd = data.get(net)
        role = topo.roles[net]
        if nd is None or not inj:
            add_net(net, role, "", None, 0.0, [], False, "no RC data")
            continue
        if not nd.ng.ports:
            add_net(net, role, "", None, sum(inj.values()), [], False,
                    "no port: the supply current cannot be traced")
            continue
        cur, path = _flow(nd, nd.ng.ports, inj)
        add_net(net, role, "", cur, sum(inj.values()), path, True)
    return sp


def label(nl, sp):
    return "%s -> %s (%s %s)" % (nl.nets[sp.inp], nl.nets[sp.out],
                                 nl.nets[sp.out], sp.trans)
