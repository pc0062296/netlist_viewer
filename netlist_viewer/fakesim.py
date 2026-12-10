"""A stand-in simulator for trying the simulation flow without SPICE.

    netlist_viewer fakesim DECK [-o NAME]     writes NAME.mt0 (default:
                                              the deck name)

The deck includes the netlist (.include 'cell.sp') and asks for values
with lines of its own form:

    .meas tran tpd_rise fakesim net=ZN arc=rise [sink=XMN3:g]
    +   [rdrv=2k] [t0=5p] [mf=1]
    .meas tran tpd_path fakesim path=I:in:XMP0:g,ZN:rise [rdrv=1k] [t0=5p]
    .option fakesim_fail_once        the first run fails (retry test)
    .option fakesim_sleep=2          seconds to wait (time limit test)

Value = t0 + the 50 % time of the step response at the sink: the arc's
drivers driven by an ideal step through rdrv, every capacitor of the net
to ground (coupling to quiet nets; coupling to signal nets mf times),
capacitors between two nodes of the net left out.  path= adds the stages
NET:ARC[:SINK] (a delay over several nets, e.g. input port to output
port; the device between them is t0).  A real transient on the RC
network, so its sensitivities differ from the Elmore ones (50 % point
instead of the first moment, the driver resistance in series).  Not a
circuit simulator.
"""

import argparse
import io
import os
import re
import sys
import time

import numpy as np

from .netlist import spice_number

_INC = re.compile(r"^\s*\.(?:inc|include)\s+['\"]?([^'\"\s]+)", re.I)


def _opts(text):
    out = {}
    for t in text.split():
        if "=" in t:
            k, v = t.split("=", 1)
            out[k.lower()] = v
    return out


def read_deck(path):
    with io.open(path, "r", errors="replace") as fh:
        raw = fh.read().splitlines()
    lines = []
    for ln in raw:
        if ln.startswith("+") and lines:
            lines[-1] += " " + ln[1:]
        else:
            lines.append(ln)
    deck = {"netlist": None, "meas": [], "fail_once": False, "sleep": 0.0}
    base = os.path.dirname(os.path.abspath(path))
    for ln in lines:
        s = ln.strip()
        m = _INC.match(s)
        if m and deck["netlist"] is None:
            p = m.group(1)
            deck["netlist"] = p if os.path.isabs(p) else os.path.join(base, p)
            continue
        low = s.lower()
        if low.startswith(".meas") and " fakesim " in " " + low + " ":
            t = s.split()
            o = _opts(s)
            stages = []
            if o.get("path"):
                for st in o["path"].split(","):
                    q = st.split(":")
                    stages.append((q[0], (q[1] if len(q) > 1 else
                                          "slowest").lower(),
                                   ":".join(q[2:]) or None))
            else:
                stages.append((o.get("net"),
                               o.get("arc", "slowest").lower(),
                               o.get("sink")))
            deck["meas"].append({"name": t[2], "stages": stages,
                                 "rdrv": spice_number(o.get("rdrv", "1k")),
                                 "t0": spice_number(o.get("t0", "0")),
                                 "mf": float(o.get("mf", "1"))})
        elif low.startswith(".option"):
            if "fakesim_fail_once" in low:
                deck["fail_once"] = True
            o = _opts(low)
            if "fakesim_sleep" in o:
                deck["sleep"] = float(o["fakesim_sleep"])
    return deck


def t50(ng, arc, sink_node, rdrv, mf=1.0):
    """50 % time of the step response at sink_node."""
    from scipy.linalg import eigh
    n = ng.n
    G = np.zeros((n, n))
    for a, b, g in zip(ng.e_a, ng.e_b, ng.e_g):
        G[a, a] += g
        G[b, b] += g
        G[a, b] -= g
        G[b, a] -= g
    drv = np.asarray(arc.drivers)
    gd = 1.0 / max(rdrv, 1e-3) / max(len(drv), 1)
    for d in drv:
        G[d, d] += gd
    c = ng.node_cap(mf)
    c = np.maximum(c, 1e-21)
    s = 1.0 / np.sqrt(c)
    lam, phi = eigh(G * s[:, None] * s[None, :])
    lam = np.maximum(lam, 1e-30)
    # v(t) = 1 - sum_i w_i exp(-lam_i t), v(0) = 0
    psi = phi * s[:, None]                   # C-orthonormal modes
    coef = psi.T.dot(c)                      # psi^T C 1
    w = psi[sink_node, :] * coef

    def v(t):
        return 1.0 - float((w * np.exp(-lam * t)).sum())
    hi = 1.0 / lam.min()
    while v(hi) < 0.5:
        hi *= 2.0
    lo = 0.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if v(mid) < 0.5:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def measure(nl_path, meas):
    from . import config
    from .layers import Layers, ResClasses
    from .netlist import read_netlist
    from .rcnet import NetGraph, NetIndex, power_regex
    cfg = config.load(auto=False)
    nl = read_netlist(nl_path, cfg, pos="")
    layers = Layers([nl], cfg, None)
    rc = ResClasses(nl, layers)
    idx = NetIndex(nl, rc)
    preg = power_regex(cfg)
    out = {}
    graphs = {}
    for m in meas:
        tot = m["t0"]
        for net_name, arc_name, sink in m["stages"]:
            net = nl.net_id.get(net_name)
            if net is None:
                tot = None
                break
            if net not in graphs:
                graphs[net] = NetGraph(idx, net, cfg, layers, preg)
            ng = graphs[net]
            best = None
            for arc in ng.arcs():
                if arc_name != "slowest" and arc.trans != arc_name:
                    continue
                for node, nm in arc.sinks:
                    if sink and nm.lower() != sink.lower():
                        continue
                    t = t50(ng, arc, node, m["rdrv"], m["mf"])
                    if best is None or t > best:
                        best = t
            if best is None:
                tot = None
                break
            tot += best
        out[m["name"]] = tot
    return out


def write_mt0(path, title, values):
    names = list(values) + ["temper", "alter#"]
    vals = ["%.6e" % values[k] if values[k] is not None else "failed"
            for k in values] + ["25.0000", "1.0000"]
    with io.open(path, "w", encoding="ascii", newline="\n") as fh:
        fh.write("$DATA1 SOURCE='FAKESIM' VERSION='1'\n")
        fh.write(".TITLE '%s'\n" % title)
        for i in range(0, len(names), 4):
            fh.write(" ".join("%-16s" % x for x in names[i:i + 4]).rstrip()
                     + "\n")
        for i in range(0, len(vals), 4):
            fh.write(" ".join("%16s" % x for x in vals[i:i + 4]) + "\n")


def main(argv=None):
    p = argparse.ArgumentParser(prog="netlist_viewer fakesim",
                                description=__doc__.split("\n\n")[0])
    p.add_argument("deck")
    p.add_argument("-o", "--out", help="output name (NAME.mt0)")
    a = p.parse_args(argv)
    deck = read_deck(a.deck)
    if deck["sleep"]:
        time.sleep(deck["sleep"])
    if deck["fail_once"]:
        # next to the job folder: a retry may start in a new folder
        mark = os.path.join(os.path.dirname(os.getcwd()),
                            ".fakesim_failed_once_" + os.path.basename(
                                os.getcwd()))
        if not os.path.exists(mark):
            open(mark, "w").close()
            sys.stderr.write("fakesim: failing once on purpose\n")
            return 3
    if not deck["netlist"] or not os.path.isfile(deck["netlist"]):
        sys.stderr.write("fakesim: no .include of a netlist\n")
        return 2
    vals = measure(deck["netlist"], deck["meas"])
    name = a.out or os.path.splitext(os.path.basename(a.deck))[0]
    write_mt0(name + ".mt0", os.path.basename(a.deck), vals)
    sys.stdout.write("fakesim: %s\n" % ", ".join(
        "%s=%s" % (k, v) for k, v in vals.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
