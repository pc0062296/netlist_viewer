"""Calculation checks: hand-computed nets, the rules of merged layers and
cap groups, the What-if prediction against a full recomputation and the
elasticities against finite differences (the audit of the numbers)."""

import io
import os
import random
import re
import shutil
import sys
import tempfile
import unittest
from collections import OrderedDict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import config, synth  # noqa: E402
from netlist_viewer.analysis import Solved, analyze_netlist, \
    process_rank  # noqa: E402
from netlist_viewer.cli import main  # noqa: E402
from netlist_viewer.groups import GND, GroupError, Grouping  # noqa: E402
from netlist_viewer.layers import Layers, ResClasses  # noqa: E402
from netlist_viewer.netlist import read_netlist  # noqa: E402
from netlist_viewer.rcnet import CAP_GND  # noqa: E402

# the example of the Help tab: driver -R1 100- n1 -R2 200- n2 (sink),
# n1 -R3 50- n3; C1 1 fF, C2 2 fF, C3 4 fF
HEAD = """*|DSPF 1.3
*|DELIMITER #
*LAYER_MAP
*1 M1
*2 M2
*3 NSUB
.SUBCKT h IN
*|NET N 0
*|P (N I 0 0 0) // $lvl=1
*|I (XA#g XA g I 0 3 0) // $lvl=1
*|S (N#1 1 0) // $lvl=1
*|S (N#3 1 1) // $lvl=1
R1 N N#1 100 $lvl=1
"""
R2_TREE = "R2 N#1 XA#g 200 $lvl=1\n"
R2_MESH = "R2a N#1 XA#g 300 $lvl=1\nR2b N#1 XA#g 600 $lvl=1\n"
REST = """R3 N#1 N#3 50 $lvl=1
C1 N#1 0 1e-15 $lvl1=1
C2 XA#g 0 2e-15 $lvl1=1
%s
*|NET A 0
*|P (A I 0 5 5) // $lvl=2
*|S (A#1 1 1.2) // $lvl=2
R11 A A#1 50 $lvl=2
*|NET VSUB 0
*|P (VSUB I 0 9 9) // $lvl=3
*|S (VSUB#1 1 1.3) // $lvl=3
R21 VSUB VSUB#1 5 $lvl=3
XA XA#d XA#g XA#s XA#b nch
.ENDS
"""
PS, FF = 1e12, 1e15


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="nlv_calc_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)


def _load(path, pos=None, **over):
    cfg = config.load()
    cfg.update(over)
    nl = read_netlist(path, cfg, pos)
    layers = Layers([nl], cfg)
    rc = ResClasses(nl, layers)
    res, _ = analyze_netlist(nl, layers, rc, cfg,
                             keep_detail=cfg["max_sinks"])
    return cfg, nl, layers, rc, res


class TestHandNets(Tmp):
    def _net(self, r2, c3, **over):
        p = os.path.join(self.d, "h.spf")
        with io.open(p, "w") as f:
            f.write(HEAD + r2 + REST % c3)
        res = _load(p, **over)[4]
        n = [r for r in res if r.name == "N"][0]
        a = n.arcs[0]
        return n, a, a.sink_names.index("XA:g")

    def test_help_example(self):
        n, a, k = self._net(R2_TREE, "C3 N#3 0 4e-15 $lvl1=1")
        d, ng = a.details[k], n.graph
        self.assertAlmostEqual(a.T[k] * PS, 1.1, places=12)
        self.assertAlmostEqual(a.reff[k], 300.0, places=9)
        self.assertAlmostEqual(a.ctot * FF, 7.0, places=12)
        cr = dict((round(r), v * PS) for r, v in zip(ng.e_r, d.contrib_r))
        self.assertAlmostEqual(cr[100], 0.7, places=12)
        self.assertAlmostEqual(cr[200], 0.4, places=12)
        self.assertAlmostEqual(cr[50], 0.0, places=12)
        cc = dict((round(c * FF, 3), v * PS)
                  for c, v in zip(ng.cap_val, d.contrib_c))
        self.assertAlmostEqual(cc[1.0], 0.1, places=12)
        self.assertAlmostEqual(cc[2.0], 0.6, places=12)
        self.assertAlmostEqual(cc[4.0], 0.4, places=12)
        self.assertAlmostEqual(d.M.sum() / d.T, 1.0, places=12)
        self.assertLess(a.d2m[k], a.T[k])

    def test_mesh(self):
        n, a, k = self._net(R2_MESH, "C3 N#3 0 4e-15 $lvl1=1")
        self.assertEqual(n.graph.loops(), 1)
        self.assertAlmostEqual(a.T[k] * PS, 1.1, places=12)
        self.assertAlmostEqual(a.reff[k], 300.0, places=9)
        d = a.details[k]
        cr = dict((round(r), v * PS)
                  for r, v in zip(n.graph.e_r, d.contrib_r))
        # 300 || 600: 2/3 and 1/3 of the current of C2
        self.assertAlmostEqual(cr[300], 300 * (2 / 3.) ** 2 * 2e-3, places=12)
        self.assertAlmostEqual(cr[600], 600 * (1 / 3.) ** 2 * 2e-3, places=12)

    def test_capacitor_kinds(self):
        for mf in (0.0, 1.0, 2.0):
            n, a, k = self._net(R2_TREE, "C3 N#3 A#1 4e-15 $lvl1=1 $lvl2=2",
                                miller_factor=mf)
            self.assertAlmostEqual(a.T[k] * PS, 0.7 + 0.4 * mf, places=12)
            self.assertAlmostEqual(a.ctot * FF, 7.0, places=12)
        # power net: once; inside the net: not at all
        n, a, k = self._net(R2_TREE, "C3 N#3 VDD 4e-15 $lvl1=1",
                            miller_factor=2.0)
        self.assertAlmostEqual(a.T[k] * PS, 1.1, places=12)
        n, a, k = self._net(R2_TREE, "C3 N#3 XA#g 4e-15 $lvl1=1 $lvl2=1")
        self.assertAlmostEqual(a.T[k] * PS, 0.7, places=12)
        self.assertAlmostEqual(a.ctot * FF, 3.0, places=12)
        # a node on a ground layer is ground, else coupling
        c3 = "C3 N#3 VSUB#1 4e-15 $lvl1=1 $lvl2=3"
        n, a, k = self._net(R2_TREE, c3, miller_factor=2.0, ground_layers="")
        self.assertAlmostEqual(a.T[k] * PS, 1.5, places=12)
        n, a, k = self._net(R2_TREE, c3, miller_factor=2.0,
                            ground_layers="(?i)^nsub$")
        self.assertAlmostEqual(a.T[k] * PS, 1.1, places=12)
        j = int(np.argmin(np.abs(n.graph.cap_val - 4e-15)))
        self.assertEqual(int(n.graph.cap_kind[j]), CAP_GND)

    def test_short_and_driver_load(self):
        text = R2_TREE.replace("N#1 XA#g", "N#9 XA#g") + \
            "R0 N#1 N#9 1e-7 $lvl=1\n"
        n, a, k = self._net(text, "C3 N#3 0 4e-15 $lvl1=1", driver_res=1000.0)
        self.assertAlmostEqual(a.T[k] * PS, 1.1, places=9)
        self.assertAlmostEqual(a.load * PS, 7.0, places=9)


class TestGroupRules(unittest.TestCase):
    NAMES = ["nsd", "psd", "a_poly", "b_poly", "CO", "a1", "VIA1", "a2",
             "a3"]

    def test_merge(self):
        g = Grouping(self.NAMES, OrderedDict([
            ("a", ["(?i)A\\d+"]), ("poly", ["a_poly", "B_POLY"]),
            ("late", ["a1", "nothing"])]))
        self.assertEqual(g.disp, ["nsd", "psd", "poly", "poly", "CO", "a",
                                  "VIA1", "a", "a"])
        self.assertEqual(g.members["a"], ["a1", "a2", "a3"])
        # a1 went to the first rule: both patterns of 'late' are unused
        self.assertEqual(sorted(p for _, m, p in g.unused if m == "late"),
                         ["a1", "nothing"])

    def test_same_name_and_conflict(self):
        g = Grouping(["M1", "M1_x", "M2"], OrderedDict([("M1", ["M1_\\w+"])]))
        self.assertEqual(g.disp, ["M1", "M1", "M2"])
        self.assertEqual(g.members["M1"], ["M1", "M1_x"])
        with self.assertRaises(GroupError):
            Grouping(["M1", "M2"], OrderedDict([("M2", ["M1"]),
                                                ("X", ["m2"])]))

    def test_cap_groups(self):
        g = Grouping(self.NAMES, OrderedDict([("poly", ["(a|b)_poly"])]),
                     OrderedDict([("cf", ["a_poly|b_poly <-> nsd|psd"]),
                                  ("gg", ["poly <-> GND"]),
                                  ("first", ["nsd <-> a_poly"]),
                                  ("unk", ["\\? <-> GND"])]))
        ix = dict((n, i) for i, n in enumerate(self.NAMES))
        self.assertEqual(g.pair_groups(ix["nsd"], ix["a_poly"]),
                         ["cf", "first"])
        self.assertEqual(g.pair_groups(ix["b_poly"], ix["psd"]), ["cf"])
        self.assertEqual(g.pair_groups(ix["a_poly"], -2), ["gg"])
        self.assertEqual(g.pair_groups(-1, -2), ["unk"])
        self.assertEqual(g.pair_groups(ix["a1"], ix["a2"]), [])
        # factors: own layer for ground / unknown, else the mean; groups
        sc = {"r": {"poly": 2.0}, "c": {"poly": 1.5, "nsd": 0.5},
              "g": {"cf": 1.2}, "all_r": 1.0, "all_c": 1.1}
        self.assertAlmostEqual(g.c_factor(ix["a_poly"], -2, sc), 1.5 * 1.1)
        self.assertAlmostEqual(g.c_factor(ix["a_poly"], ix["nsd"], sc),
                               0.5 * (1.5 + 0.5) * 1.2 * 1.1)
        self.assertAlmostEqual(g.r_factor("b_poly", sc), 2.0)
        self.assertAlmostEqual(g.r_factor("CO", sc), 1.0)
        # Cground of the own layer for ground, else Ccoupling of the
        # coupling group (cap group, else the pair 'A <-> B')
        sc = {"r": {}, "c": {"poly": 1.5}, "g": {}, "cg": {"poly": 0.8},
              "cc": {"cf": 1.3, "a1 <-> a2": 2.0}, "all_r": 1.0,
              "all_c": 1.0, "all_cc": 1.1, "all_cg": 0.9}
        self.assertAlmostEqual(g.c_factor(ix["a_poly"], -2, sc),
                               1.5 * 0.8 * 0.9)
        self.assertAlmostEqual(g.c_factor(ix["nsd"], ix["a_poly"], sc),
                               0.5 * (1.0 + 1.5) * 1.3 * 1.1)
        self.assertAlmostEqual(g.c_factor(ix["a2"], ix["a1"], sc), 2.0 * 1.1)
        self.assertAlmostEqual(g.c_factor(ix["a1"], -1, sc), 1.1)
        self.assertAlmostEqual(g.c_factor(ix["CO"], -2, sc), 0.9)
        self.assertEqual(GND, "GND")


# ---- an independent version of the rules (from the documentation)
def _fm(p, name):
    p = p.strip()
    if p.lower().startswith("(?i)"):
        p = p[4:]
    return re.match("(?:%s)\\Z" % p, name, re.I) is not None


def _merged(name, merge):
    for m, pats in merge.items():
        if any(_fm(p, name) for p in pats):
            return m
    for m in merge:
        if m.lower() == name.lower():
            return m
    return name


def _side(p, layer, merge):
    if layer == "GND":
        return _fm(p, "GND")
    if layer is None:
        return _fm(p, "?")
    return _fm(p, layer) or _fm(p, _merged(layer, merge))


def _group(own, oth, merge, caps):
    for g, ents in caps.items():
        for e in ents:
            a, b = [x.strip() for x in e.split("<->")]
            if (_side(a, own, merge) and _side(b, oth, merge)) or \
                    (_side(b, own, merge) and _side(a, oth, merge)):
                return g
    return None


def _lf(layer, merge, c):
    if layer is None:
        return c.get("?", 1.0)
    f = c.get(layer.lower(), 1.0)
    m = _merged(layer, merge)
    if m.lower() != layer.lower():
        f *= c.get(m.lower(), 1.0)
    return f


def _pkey(own, oth, names, merge):
    """'A <-> B': merged names, the one of the lower layer index first."""
    pos = {}
    for n in list(names) + [None]:
        pos.setdefault(_merged(n, merge) if n else "?", len(pos))
    a = _merged(own, merge) if own else "?"
    b = _merged(oth, merge) if oth else "?"
    return "%s <-> %s" % ((a, b) if pos[a] <= pos[b] else (b, a))


def _cf(own, oth, merge, caps, sc, names=()):
    if oth in ("GND", None):
        f = _lf(own, merge, sc["c"])
    else:
        f = 0.5 * (_lf(own, merge, sc["c"]) + _lf(oth, merge, sc["c"]))
    g = _group(own, oth, merge, caps)
    if g is not None:
        f *= sc["g"].get(g.lower(), 1.0)
    if oth == "GND":
        f *= _lf(own, merge, sc.get("cg", {})) * sc.get("all_cg", 1.0)
    else:
        if sc.get("cc"):
            lab = (g if g is not None else
                   _pkey(own, oth, names, merge)).lower()
            v = sc["cc"].get(lab)
            if v is None and " <-> " in lab:     # a pair in either order
                a, b = lab.split(" <-> ")
                v = sc["cc"].get(b + " <-> " + a)
            f *= 1.0 if v is None else v
        f *= sc.get("all_cc", 1.0)
    return f * sc["all_c"]


def _rules(names, rnd):
    names = list(names)
    rnd.shuffle(names)
    merge = OrderedDict()
    pool = names[:]
    for m in range(rnd.randint(0, 3)):
        if len(pool) < 2:
            break
        mem = [pool.pop() for _ in range(rnd.randint(1, min(3, len(pool))))]
        merge["MG%d" % m] = mem if rnd.random() < 0.5 else \
            ["(%s)" % "|".join(re.escape(x) for x in mem)]
    disp = sorted(set(_merged(n, merge) for n in names))
    pick = disp + names + ["GND"]
    caps = OrderedDict()
    for g in range(rnd.randint(1, 3)):
        caps["G%d" % g] = ["%s <-> %s" % (
            "|".join(re.escape(x) for x in rnd.sample(pick, 2)),
            "|".join(re.escape(x) for x in rnd.sample(pick, 1)))
            for _ in range(rnd.randint(1, 2))]
    keys = disp + names
    sc = {"r": dict((k.lower(), rnd.choice([0.5, 0.8, 1.25, 2.0]))
                    for k in rnd.sample(keys, 3)),
          "c": dict((k.lower(), rnd.choice([0.5, 0.8, 1.25, 2.0]))
                    for k in rnd.sample(keys, 3)),
          "g": dict((g.lower(), rnd.choice([0.6, 1.4])) for g in caps),
          "all_r": rnd.choice([1.0, 1.1]), "all_c": rnd.choice([1.0, 0.9])}
    sc["cg"] = dict((k.lower(), rnd.choice([0.7, 1.3]))
                    for k in rnd.sample(keys, 2))
    # pair keys in the order of the shuffled names: either order counts
    pk = [_pkey(rnd.choice(names), rnd.choice(names), names, merge)
          for _ in range(6)]
    sc["cc"] = dict((k.lower(), rnd.choice([0.6, 1.5]))
                    for k in rnd.sample(list(caps), 1) + pk)
    sc["all_cc"] = rnd.choice([1.0, 1.05])
    sc["all_cg"] = rnd.choice([1.0, 0.95])
    return merge, caps, sc


class TestGroupPrediction(Tmp):
    """Random merged layers and cap groups: the program's rules equal an
    independent version; the What-if prediction sum sR sC M equals a full
    recomputation for C changes (always) and R changes on trees; the
    elasticities of process_rank equal finite differences."""

    def test_random_rules(self):
        synth.make(self.d)
        cfg, nl, layers, rc, res = _load(os.path.join(self.d, "cell_a.spf"))
        names = list(layers.names)
        mf = cfg["miller_factor"]
        rnd = random.Random(5)
        for it in range(6):
            merge, caps, sc = _rules(names, rnd)
            g = Grouping(names, merge, caps)
            sR = np.array([g.r_factor(n, sc) for n in rc.names])
            for nr in res:
                ng = nr.graph
                own = [names[i] if i >= 0 else None for i in ng.cap_lown]
                oth = ["GND" if k == CAP_GND else
                       (names[i] if i >= 0 else None)
                       for k, i in zip(ng.cap_kind, ng.cap_loth)]
                fC = np.array([_cf(o, t, merge, caps, sc, names)
                               for o, t in zip(own, oth)])
                c = np.bincount(ng.cap_node, minlength=ng.n,
                                weights=ng.cap_weight(mf) * ng.cap_val * fC)
                rs = sR[ng.e_cls]
                for a in nr.arcs:
                    if not hasattr(a, "pairs"):
                        continue
                    sC = np.array(g.code_factors(a.pairs, sc))
                    vc = Solved(ng, a.arc.drivers).potentials(c)
                    vrc = Solved(ng, a.arc.drivers, r_scale=rs).potentials(c)
                    for k, d in a.details.items():
                        if getattr(d, "M", None) is None or not d.T > 0:
                            continue
                        node = a.sink_nodes[k]
                        self.assertAlmostEqual(
                            (sC[None, :] * d.M).sum() / vc[node], 1.0,
                            places=9)
                        p = (sR[:, None] * sC[None, :] * d.M).sum()
                        if ng.loops() == 0:
                            self.assertAlmostEqual(p / vrc[node], 1.0,
                                                   places=9)
                        else:
                            self.assertLess(abs(p / vrc[node] - 1), 0.05)
                # elasticities of the worst sink
                for a in nr.arcs:
                    if a.worst < 0 or a.worst not in a.details:
                        continue
                    rows = process_rank(ng, a.arc, a, names, list(rc.names),
                                        cfg, g)
                    T = a.details[a.worst].T
                    node = a.sink_nodes[a.worst]
                    h = 1e-6
                    for r in rows[:8]:
                        if r["what"] == "C":
                            one = {"r": {}, "c": {}, "g": {}, "all_r": 1.0,
                                   "all_c": 1.0}
                            one["g" if r["kind"] == "group" else "c"][
                                r["knob"].lower()] = 1 + h
                            f = np.array([_cf(o, t, merge, caps, one)
                                          for o, t in zip(own, oth)])
                            v = Solved(ng, a.arc.drivers).potentials(
                                np.bincount(ng.cap_node, minlength=ng.n,
                                            weights=ng.cap_weight(mf) *
                                            ng.cap_val * f))
                        else:
                            idx = [list(rc.names).index(m)
                                   for m in r["members"]]
                            v = Solved(ng, a.arc.drivers, r_scale=np.where(
                                np.isin(ng.e_cls, idx), 1 + h, 1.0)
                            ).potentials(ng.node_cap(mf))
                        fd = (v[node] - T) / (T * h)
                        self.assertAlmostEqual(fd, r["elasticity"], delta=3e-5)
                    inm = set(x.lower() for m in g.members.values()
                              for x in m)
                    part = [r for r in rows if r["kind"] == "merged" or (
                        r["kind"] == "layer" and r["knob"].lower() not in inm)]
                    for w in ("R", "C"):
                        self.assertAlmostEqual(sum(
                            r["elasticity"] for r in part if r["what"] == w),
                            1.0, places=9)


class TestGroupFiles(Tmp):
    def test_config_round_trip(self):
        cfg = config.load()
        cfg["layer_merge"] = OrderedDict([("a", ["a\\d+"]),
                                          ("poly", ["(a|b)_poly"])])
        cfg["cap_groups"] = OrderedDict([
            ("cf", ["a_poly|b_poly <-> nsd|psd"]), ("g g", ["poly <-> GND"])])
        cfg["layer_colors"] = OrderedDict([("a", "#6a4ce2"),
                                           ("V\\w*", "#9c9c9c")])
        cfg["net_colors"] = OrderedDict([("CLK\\w*", "#f47230")])
        p = os.path.join(self.d, "c.toml")
        with io.open(p, "w") as f:
            f.write(config.toml_text(cfg))
        back = config.load(p)
        for k in ("layer_merge", "cap_groups", "layer_colors", "net_colors"):
            self.assertEqual(dict(back[k]), dict(cfg[k]))

    def test_bad_tables(self):
        for text in ("[cap_groups]\ncf = ['a_poly nsd']\n",
                     "[layer_merge]\na = ['(a']\n",
                     "[layer_colors]\na = 'red'\n"):
            p = os.path.join(self.d, "b.toml")
            with io.open(p, "w") as f:
                f.write(text)
            with self.assertRaises(config.ConfigError):
                config.load(p)

    def test_groups_demo_and_scale(self):
        d = os.path.join(self.d, "g")
        self.assertEqual(main(["synth", "--kind", "groups", "-o", d]), 0)
        out = os.path.join(self.d, "o")
        spf = os.path.join(d, "groups.spf")
        cf = os.path.join(d, "groups.toml")
        self.assertEqual(main(["analyze", spf, "-s",
                               os.path.join(d, "groups.struct"), "-c", cf,
                               "-o", out]), 0)
        rows = io.open(os.path.join(out, "process.csv")).read()
        for k in (",a,", ",poly,", ",cf,", ",gate_gnd,", ",up,"):
            self.assertIn(k, rows)
        dbg = io.open(os.path.join(out, "layers_debug.txt")).read()
        self.assertIn("merged layer a            = a1, a2, a3", dbg)
        self.assertIn("layer pairs: nsd <-> poly, poly <-> psd", dbg)
        # What-if with merged layers and groups as a netlist, verified
        y = os.path.join(self.d, "w.yaml")
        with io.open(y, "w") as f:
            f.write("r: {a: 1.2, CO: 0.8}\nc: {a: 1.1, poly: 0.9}\n"
                    "g: {cf: 1.5, gate_gnd: 0.7}\nall_c: 1.05\n"
                    "layer_merge: {a: ['a\\d+'], poly: ['(a|b)_poly']}\n"
                    "cap_groups: {cf: ['a_poly|b_poly <-> nsd|psd'], "
                    "gate_gnd: ['poly <-> GND']}\n")
        sc = os.path.join(self.d, "sc")
        self.assertEqual(main(["scale", spf, "-w", y, "-o", sc,
                               "--verify"]), 0)
        lines = io.open(os.path.join(sc, "verify.csv")).read().splitlines()
        hdr = lines[0].split(",")
        ip, ie = hdr.index("predicted_ps"), hdr.index("exact_ps")
        n = 0
        for line in lines[1:]:
            f = line.split(",")
            if f[0] in ("A1", "Z0", "Z1", "Z2", "I") and float(f[ie]) > 0:
                n += 1
                self.assertAlmostEqual(float(f[ip]) / float(f[ie]), 1.0,
                                       places=6)
        self.assertGreater(n, 4)
        # Cground / Ccoupling knobs from the command line (--cg, --cc)
        y2 = os.path.join(self.d, "w2.yaml")
        with io.open(y2, "w") as f:
            f.write("all_cc: 1.05\nall_cg: 0.98\n"
                    "layer_merge: {a: ['a\\d+'], poly: ['(a|b)_poly']}\n"
                    "cap_groups: {cf: ['a_poly|b_poly <-> nsd|psd']}\n")
        sc2 = os.path.join(self.d, "sc2")
        self.assertEqual(main(["scale", spf, "-w", y2, "--cg", "poly=0.8",
                               "--cc", "cf=1.4", "--cc", "a <-> poly=1.2",
                               "-o", sc2, "--verify"]), 0)
        cfg = config.load(cf)
        n0 = read_netlist(spf, cfg)
        n1 = read_netlist(os.path.join(sc2, "groups_scaled.spf"), cfg)
        f = n1.c_val / n0.c_val
        self.assertGreater(f.max(), 1.4)
        self.assertLess(f.min(), 0.8)
        lines = io.open(os.path.join(sc2, "verify.csv")).read().splitlines()
        hdr = lines[0].split(",")
        ip, ie = hdr.index("predicted_ps"), hdr.index("exact_ps")
        for line in lines[1:]:
            f = line.split(",")
            if f[0] in ("A1", "Z0", "Z1", "Z2", "I") and float(f[ie]) > 0:
                self.assertAlmostEqual(float(f[ip]) / float(f[ie]), 1.0,
                                       places=6)


class TestHelpDoc(unittest.TestCase):
    def test_docs_match_the_help_tab(self):
        from netlist_viewer import helpdoc
        from netlist_viewer.viewer import HELP_PARAMS
        with io.open(helpdoc.DOC, encoding="ascii") as f:
            doc = f.read()
        # after a change of the Help tab: python -m netlist_viewer.helpdoc
        self.assertEqual(helpdoc.text(), doc)
        self.assertEqual(len(re.findall(r"\n-+\n", doc)), 15)
        for k in HELP_PARAMS:
            self.assertIn("\n" + k + "\n", doc)


if __name__ == "__main__":
    unittest.main()
