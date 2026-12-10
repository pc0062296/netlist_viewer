"""Unit tests: python -m unittest discover -s tests"""

import io
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
# the tests use the built-in defaults, not the user's config/config.toml
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import config, synth  # noqa: E402
from netlist_viewer.analysis import Solved, analyze_netlist  # noqa: E402
from netlist_viewer.cli import main  # noqa: E402
from netlist_viewer.diff import diff_runs  # noqa: E402
from netlist_viewer.layers import Layers, ResClasses  # noqa: E402
from netlist_viewer.netlist import read_netlist, spice_number  # noqa: E402
from netlist_viewer.structure import read_structure  # noqa: E402

USER_STRUCT = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=10.22
;  M13
; z=7.3
; VIA12
; z=7.12
; VIA12, layerx
; z=6
; M12, M12a. M12b, xxx
; z=5
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M13 ... ID=41 ...
layer M12 ... ID=2 ...
conformalLayer n_gpoly_var:qwer ... ID=333 ...
layer VIA12 ... ID=55 ...
layer layerx ... ID=33 ...
;*************** BODY ******************
(setLayer 41
100 20 110 30)

(setLayer 2
200 40 220 50
200 60 220 70
220 100 220 110)

(setLayer 55
poly 2.2 3.2
(123 20
125 21
123 21))

(setLayer 33
200 40 1 220 44 3)
"""

TAGGED_STRUCT = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=2
;  M2
; z=1.5
;  VIA1
; z=1
;  M1
; z=0.5
;  PO, OD
; z=0
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M1 ID=1
viaLayer VIA1 ID=2
layer M2 ID=3
layer PO ID=4
layer OD ID=5
;*************** BODY ******************
(setLayer 5
0 0 10 10)
simpleFloat
(setLayer 1
20 20 30 30
40 40 50 50)
complexFloat
(setLayer 3
poly 1.5 2
(0 0
5 0
5 5))
net VDD
(setLayer 1
100 0 110 10) (setLayer 3 100 0 110 10)
node 1 1&p1 extra
(setLayer 1
200 0 210 10)
node 1 1
(setLayer 2
205 5 0.5 207 7 1.5)
dielectricLayer metal0_xx ; 3.9
(0 0 0 1000 1000 0.5
0 0 0.5 1000 1000 1)
(0 0 1 1000 1000 1.5)
deviceRegion ; device111
(setLayer 4
300 0 302 10)   ; a comment
RCchecksum 1234abcd 99
(setLayer 1
999 999 1000 1000)
"""

MESH_SPF = """\
*|DSPF 1.3
*|DELIMITER #
*LAYER_MAP
*1 M1
*2 VIA1
*3 M2
.SUBCKT t IN OUT
*|NET N 0
*|P (N I 0 0 0) // $lvl=1
*|I (XL#g XL g I 0 4 0) // $lvl=1
*|I (XL2#g XL2 g I 0 2 2) // $lvl=1
*|S (N#1 1 0) // $lvl=1
*|S (N#2 2 0) // $lvl=1
*|S (N#3 3 0) // $lvl=1
*|S (N#4 1 1) // $lvl=3
*|S (N#5 2 1) // $lvl=3
*|S (N#6 3 1) // $lvl=3
R1 N N#1 10 $lvl=1
R2 N#1 N#2 12 $lvl=1
R3 N#2 N#3 7 $lvl=1
R4 N#3 XL#g 5 $lvl=1
R5 N#1 N#4 20 $lvl=2
R6 N#4 N#5 3 $lvl=3
R7 N#5 N#6 4 $lvl=3
R8 N#6 N#3 25 $lvl=2
R9 N#5 N#2 30 $lvl=2
R10 N#5 XL2#g 9 $lvl=3
C1 N#1 0 1e-15 $lvl1=1
C2 N#2 0 2e-15 $lvl1=1
C3 N#3 0 1.5e-15 $lvl1=1
C4 N#4 A#1 0.7e-15 $lvl1=3 $lvl2=3
C5 N#6 0 0.4e-15 $lvl1=3
C6 XL#g 0 3e-15 $lvl1=1
C7 XL2#g VDD 1e-15 $lvl1=1 $lvl2=1
*|NET A 0
*|P (A I 0 0 5) // $lvl=3
*|S (A#1 1 1.1) // $lvl=3
R11 A A#1 50 $lvl=3
XL XL#d XL#g XL#s XL#b nch
XL2 XL2#d XL2#g XL2#s XL2#b nch
.ENDS
"""


def _write(d, name, text):
    p = os.path.join(d, name)
    with io.open(p, "w") as f:
        f.write(text)
    return p


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="nlv_test_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)


class TestNumbers(unittest.TestCase):
    def test_spice_number(self):
        self.assertAlmostEqual(spice_number("1.5k"), 1500.0)
        self.assertAlmostEqual(spice_number("2meg"), 2e6)
        self.assertAlmostEqual(spice_number("3f"), 3e-15)
        self.assertAlmostEqual(spice_number("1e-15F"), 1e-15)
        self.assertAlmostEqual(spice_number("10"), 10.0)


class TestStructure(Tmp):
    def test_user_example(self):
        st = read_structure(_write(self.d, "s.txt", USER_STRUCT))
        self.assertEqual(st.stack["M13"], (7.3, 10.22))
        # VIA12 is listed in two slabs: it spans both
        self.assertEqual(st.stack["VIA12"], (6.0, 7.3))
        self.assertEqual(st.stack["layerx"], (6.0, 7.12))
        self.assertEqual(st.stack["M12b"], (5.0, 6.0))
        self.assertEqual(st.layer_name[333], "n_gpoly_var:qwer")
        self.assertEqual(list(st.b_lid), [41, 2, 2, 2, 33])
        self.assertEqual(len(st.polys), 1)
        self.assertEqual(st.polys[0][1:3], (2.2, 3.2))
        sh = st.shapes()
        # rectangle on M13 takes its z from the stack, the box its own z
        self.assertAlmostEqual(sh["z1"][0], 7.3)
        self.assertAlmostEqual(sh["z2"][0], 10.22)
        self.assertAlmostEqual(sh["z1"][4], 1.0)
        self.assertAlmostEqual(sh["z2"][4], 3.0)
        self.assertEqual(st.warnings, [])

    def test_tags(self):
        st = read_structure(_write(self.d, "t.txt", TAGGED_STRUCT))
        self.assertEqual(st.warnings, [])
        # the dielectric blocks and everything after RCchecksum are skipped
        self.assertEqual(list(st.b_lid), [5, 1, 1, 1, 3, 1, 2, 4])
        self.assertEqual(st.n_dielectric, 1)
        self.assertEqual(st.checksum, "1234abcd 99")
        kinds = [st.tags[t]["kind"] if t >= 0 else "" for t in st.b_tag]
        self.assertEqual(kinds, ["", "float", "float", "net", "net", "node",
                                 "node", "device"])
        self.assertEqual(st.tags[st.p_tag[0]]["sub"], "complexFloat")
        self.assertEqual(st.tags[st.b_tag[3]]["net"], "VDD")
        t = st.tags[st.b_tag[5]]
        self.assertEqual((t["net"], t["node"], t["name"]),
                         ("1", "1&p1", "extra"))
        self.assertEqual(st.tags[st.b_tag[7]]["name"], "device111")
        self.assertEqual(st.tag_nets(), ["1", "VDD"])
        self.assertEqual(st.tag_counts(), {"": 1, "float": 3, "net": 2,
                                           "node": 2, "device": 1})
        sh = st.shapes()
        self.assertEqual(list(sh["tag"]), list(st.b_tag))
        self.assertEqual(list(sh["ptag"]), st.p_tag)

    def test_bad_lines_warn(self):
        txt = USER_STRUCT + "(1 2 3 4)\n(setLayer 41\n1 2 3 4 5)\n" \
            "foo bar\n(setLayer 41\n5 5 6 6)\n"
        st = read_structure(_write(self.d, "b.txt", txt))
        w = "\n".join(st.warnings)
        self.assertIn("outside a setLayer block", w)
        self.assertIn("5 numbers", w)
        self.assertIn("unknown block headers kept as tags: foo (1)", w)
        self.assertEqual(len(st.b_lid), 6)
        self.assertEqual(st.tags[st.b_tag[-1]]["kind"], "other")

    def test_shape_index_nets(self):
        from netlist_viewer.geometry import ShapeIndex
        st = read_structure(_write(self.d, "t.txt", TAGGED_STRUCT))
        # all on M1 around (5, 5): floating (largest), net a, net b,
        # untagged, device region (smallest)
        n = 5
        sh = {"lid": np.ones(n, dtype=np.int64),
              "x1": np.array([0.0, 1.0, 2.0, 3.0, 4.0]),
              "x2": np.array([10.0, 9.0, 8.0, 7.0, 6.0]),
              "y1": np.zeros(n), "y2": np.full(n, 10.0),
              "z1": np.zeros(n), "z2": np.ones(n), "polys": [],
              "ptag": np.zeros(0, dtype=np.int64)}
        tags = [{"kind": "float", "net": ""}, {"kind": "net", "net": "A"},
                {"kind": "net", "net": "B"}, {"kind": "device", "net": ""}]
        sh["tag"] = np.array([0, 1, 2, -1, 3])
        sidx = ShapeIndex(sh, {1: "M1"}, tags)
        # names do not match the netlist: no net filter, smallest normal
        self.assertEqual(sidx.find("M1", 5, 5, "A"), 3)
        sidx.use_net = True
        self.assertEqual(sidx.find("M1", 5, 5, "a"), 1)
        self.assertEqual(sidx.find("M1", 5, 5, "B"), 2)
        self.assertEqual(sidx.find("M1", 5, 5, "C"), 3)
        self.assertEqual(sidx.find("M1", 5, 5), 3)
        # only floating and the device region left: the device region
        sh["tag"] = np.array([0, 0, 0, 0, 3])
        sidx = ShapeIndex(sh, {1: "M1"}, tags)
        self.assertEqual(sidx.find("M1", 5, 5, "A"), 4)
        # only floating: nothing
        sh["tag"] = np.zeros(n, dtype=np.int64)
        sidx = ShapeIndex(sh, {1: "M1"}, tags)
        self.assertEqual(sidx.find("M1", 5, 5, "A"), -1)
        self.assertEqual(len(st.tags) > 0, True)


def _analyze(path, cfg):
    nl = read_netlist(path, cfg)
    layers = Layers([nl], cfg)
    rc = ResClasses(nl, layers)
    res, _ = analyze_netlist(nl, layers, rc, cfg)
    return {"nl": nl, "layers": layers, "rc": rc, "results": res}


class TestMeshMath(Tmp):
    def setUp(self):
        Tmp.setUp(self)
        self.cfg = config.load()
        self.run = _analyze(_write(self.d, "m.spf", MESH_SPF), self.cfg)
        self.net = [r for r in self.run["results"] if r.name == "N"][0]

    def test_decompositions_add_up(self):
        a = self.net.arcs[0]
        self.assertEqual(a.trans, "in")
        self.assertTrue(self.net.graph.loops() >= 2)
        for k, d in a.details.items():
            self.assertAlmostEqual(d.contrib_r.sum() / d.T, 1.0, places=10)
            self.assertAlmostEqual(d.contrib_c.sum() / d.T, 1.0, places=10)
            self.assertAlmostEqual(d.reff_r.sum() / d.reff, 1.0, places=10)

    def test_against_dense_solution(self):
        ng = self.net.graph
        a = self.net.arcs[0]
        n = ng.n
        G = np.zeros((n, n))
        for p, q, g in zip(ng.e_a, ng.e_b, ng.e_g):
            G[p, p] += g
            G[q, q] += g
            G[p, q] -= g
            G[q, p] -= g
        keep = [i for i in range(n) if i not in set(a.arc.drivers)]
        c = ng.node_cap(1.0)
        v = np.zeros(n)
        v[keep] = np.linalg.solve(G[np.ix_(keep, keep)], c[keep])
        for k, node in enumerate(a.sink_nodes):
            self.assertAlmostEqual(a.T[k] / v[node], 1.0, places=10)
            u = np.zeros(n)
            e = np.zeros(n)
            e[node] = 1.0
            u[keep] = np.linalg.solve(G[np.ix_(keep, keep)], e[keep])
            self.assertAlmostEqual(a.reff[k] / u[node], 1.0, places=10)

    def test_sensitivity_matches_finite_difference(self):
        ng = self.net.graph
        a = self.net.arcs[0]
        d = a.details[a.worst]
        c = ng.node_cap(1.0)
        node = a.sink_nodes[a.worst]
        for e in range(len(ng.e_r)):
            h = 1e-6
            scale = np.ones(len(ng.e_r))
            scale[e] += h
            v = Solved(ng, a.arc.drivers, r_scale=scale).potentials(c)
            fd = (v[node] - d.T) / (h * ng.e_r[e])
            exact = d.contrib_r[e] / ng.e_r[e]
            self.assertAlmostEqual(fd, exact, delta=1e-5 * abs(d.T) / ng.e_r[e]
                                   + 1e-9 * abs(exact))

    def test_tree_formula(self):
        # single chain: T = sum_i R_i * C_downstream(i)
        text = MESH_SPF.split("R5 ")[0] + "R4b XL#g N#9 1 $lvl=1\n" \
            "C1 N#1 0 1e-15 $lvl1=1\nC6 XL#g 0 3e-15 $lvl1=1\n" \
            "XL XL#d XL#g XL#s XL#b nch\n.ENDS\n"
        run = _analyze(_write(self.d, "t.spf", text), self.cfg)
        net = [r for r in run["results"] if r.name == "N"][0]
        a = net.arcs[0]
        k = a.sink_names.index("XL:g")
        T = 10 * 4e-15 + 12 * 3e-15 + 7 * 3e-15 + 5 * 3e-15
        self.assertAlmostEqual(a.T[k] / T, 1.0, places=10)

    def test_miller_and_power_coupling(self):
        cfg = config.load()
        cfg["miller_factor"] = 2.0
        run2 = _analyze(_write(self.d, "m2.spf", MESH_SPF), cfg)
        net2 = [r for r in run2["results"] if r.name == "N"][0]
        g = self.net.graph
        kinds = sorted(set(int(k) for k in g.cap_kind))
        self.assertEqual(kinds, [0, 1, 2])
        # only the signal coupling (to A) grows with the Miller factor
        t1 = self.net.arcs[0].T
        t2 = net2.arcs[0].T
        self.assertTrue(np.all(t2 > t1))


STACK_ONLY = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=2.5
;  M2
; z=2
;  ILD
; z=1
;  M1
; z=0.5
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M1 ... ID=1 ...
layer M2 ... ID=3 ...
;*************** BODY ******************
(setLayer 1
0 0 1 1)
"""


class TestZFill(Tmp):
    """Layers missing from the stack and nodes without a layer get the
    z between the layers / nodes they connect to."""

    def _setup(self, text):
        from netlist_viewer import quality
        cfg = config.load()
        nl = read_netlist(_write(self.d, "z.spf", text), cfg)
        st = read_structure(_write(self.d, "z.struct", STACK_ONLY))
        layers = Layers([nl], cfg, st)
        rc = ResClasses(nl, layers)
        return nl, layers, rc, quality

    def test_unknown_layer_between(self):
        nl, layers, rc, _ = self._setup(MESH_SPF)
        i = layers.index["VIA1"]
        self.assertFalse(layers.known_z[i])
        self.assertAlmostEqual(layers.zb[i], 1.0)
        self.assertAlmostEqual(layers.zt[i], 2.0)
        self.assertEqual(layers.z_src["VIA1"], "between M1 and M2")
        self.assertEqual(layers.z_src["M1"], "structure")

    def test_nodes_without_layer(self):
        text = MESH_SPF.replace("*|S (N#4 1 1) // $lvl=3", "*|S (N#4 1 1)") \
            .replace("*|S (N#5 2 1) // $lvl=3", "*|S (N#5 2 1)") \
            .replace("R6 N#4 N#5 3 $lvl=3", "R6 N#4 N#5 3 $lvl=2")
        nl, layers, rc, _ = self._setup(text)
        z = layers.node_z(nl, rc)
        n4, n5 = nl.node_id["N#4"], nl.node_id["N#5"]
        # N#5: its wire resistors are on M2
        self.assertAlmostEqual(z[n5], 2.25)
        # N#4: only vias, to N#1 (M1, z 0.75) and N#5 (M2, z 2.25)
        self.assertAlmostEqual(z[n4], 1.5)
        self.assertEqual(nl.node_z_src["wire layer"], 1)
        self.assertEqual(nl.node_z_src["neighbours"], 1)
        self.assertTrue(np.isfinite(z).all())

    def test_same_point(self):
        text = MESH_SPF.replace("R11 A A#1 50 $lvl=3",
                                "R11 A A#1 50 $lvl=3\nR12 N#6 N#7 1 $lvl=3")
        text = text.replace("*|S (N#6 3 1) // $lvl=3",
                            "*|S (N#6 3 1) // $lvl=3\n*|S (N#7 3 1) // $lvl=3")
        nl, layers, rc, quality = self._setup(text)
        g = quality.same_point_groups(nl, rc)
        self.assertEqual([sorted(nl.node_names[i] for i in x) for x in g],
                         [["N#6", "N#7"]])


LAYER_ID_STRUCT = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=0.2
;  M1
; z=0.0961
;  OD
; z=0 --- groundplane ----
; NSUB...
; z=-0.0001
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M1 ID=1
layer a_dr ID=2 capLayer=1 plotLayer=1
layer a_dr2 ID=3 capLayer=1
layer a_dr3 ID=4 plotLayer=9
layer OD ID=5
layer nothing ID=6 plotLayer=7
layer nz ID=7
layer OD_x ID=8 capLayer=7 plotLayer=5
;*************** BODY ******************
(setLayer 1
0 0 1 1)
(setLayer 2
0 2 1 3)
(setLayer 3
0 4 1 5)
(setLayer 4
0 6 1 7)
(setLayer 6
0 8 1 9)
(setLayer 8
0 10 1 11)
"""

GND_STACK = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=2.5
;  M2
; z=2
;  ILD
; z=1
;  M1
; z=0.5
;  OX
; z=0 groundplane
;  NSUB
; z=-0.0001
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M1 ... ID=1 ...
layer M2 ... ID=3 ...
;*************** BODY ******************
(setLayer 1
0 0 1 1)
"""


class TestLayerRules(Tmp):
    """Stack z lines with comments, plotLayer / capLayer, z map rules,
    ground layers."""

    def test_stack_and_layer_ids(self):
        st = read_structure(_write(self.d, "l.struct", LAYER_ID_STRUCT))
        self.assertEqual(st.stack["NSUB"], (-0.0001, 0.0))
        self.assertEqual(st.stack["OD"], (0.0, 0.0961))
        self.assertNotIn("groundplane", st.stack)
        self.assertEqual(st.ground_z(), 0.0)
        d = st.layer_draw
        self.assertEqual(d[1], (1, "ID"))
        self.assertEqual(d[2], (1, "plotLayer"))
        self.assertEqual(d[3], (1, "capLayer"))
        self.assertEqual(d[4], (None, None))
        self.assertEqual(d[6], (None, None))
        self.assertEqual(d[8], (5, "plotLayer"))
        sh = st.shapes()
        self.assertEqual(sorted(sh["lid"].tolist()), [1, 1, 1, 5])
        self.assertEqual(sorted(sh["olid"].tolist()), [1, 2, 3, 8])
        self.assertEqual(sh["no_z"], 2)
        rep = "\n".join(st.layer_report())
        self.assertIn("WARNING", rep)
        self.assertIn("ID 4 a_dr3", rep)
        self.assertIn("plotLayer=9 (no such ID)", rep)
        self.assertTrue(any("a_dr3" in w for w in st.warnings))

    def _layers(self, text, struct, **over):
        cfg = config.load()
        cfg.update(over)
        nl = read_netlist(_write(self.d, "z.spf", text), cfg)
        st = read_structure(_write(self.d, "z.struct", struct))
        layers = Layers([nl], cfg, st)
        return nl, layers, cfg

    def test_z_map(self):
        for rule, want, src in (
                ("^VIA. M2", (2.0, 2.5), "z map"),
                ("^VIA1$ M1 M2", (1.0, 2.0), "z map"),
                ("VIA1 1.1 1.3", (1.1, 1.3), "z map"),
                ("^XX M2", (1.0, 2.0), "between")):
            nl, layers, _ = self._layers(MESH_SPF, STACK_ONLY,
                                         layer_z_map=[rule])
            i = layers.index["VIA1"]
            self.assertAlmostEqual(layers.zb[i], want[0], msg=rule)
            self.assertAlmostEqual(layers.zt[i], want[1], msg=rule)
            self.assertTrue(layers.z_src["VIA1"].startswith(src), rule)
            self.assertFalse(layers.known_z[i])
        from netlist_viewer import cli
        f = _write(self.d, "zmap.txt", "# rules\n^VIA1$  M1 M2   # between\n"
                   "\n^Q  1 2\n")

        class A(object):
            z_map = f
        cfg = config.load()
        cli._apply_zmap(cfg, A())
        self.assertEqual(cfg["layer_z_map"], ["^VIA1$  M1 M2", "^Q  1 2"])

    def test_ground_caps(self):
        from netlist_viewer.rcnet import CAP_GND
        text = MESH_SPF.replace("*4 NSUB\n", "").replace(
            "*3 M2\n", "*3 M2\n*4 NSUB\n").replace(
            ".SUBCKT t IN OUT\n", ".SUBCKT t IN OUT\n*|NET VSUB 0\n"
            "*|P (VSUB I 0 0 -1) // $lvl=4\n*|S (VSUB#1 2 0) // $lvl=4\n"
            "R12 VSUB VSUB#1 1 $lvl=4\n").replace(
            "C1 N#1 0 1e-15 $lvl1=1\n",
            "C1 N#1 0 1e-15 $lvl1=1\nC8 N#2 VSUB#1 0.5e-15 $lvl1=1 $lvl2=4\n")

        def kind_of(**over):
            nl, layers, cfg = self._layers(text, GND_STACK, **over)
            rc = ResClasses(nl, layers)
            res, _ = analyze_netlist(nl, layers, rc, cfg)
            ng = [r for r in res if r.name == "N"][0].graph
            k = [ng.cap_kind[i] for i in range(len(ng.cap_val))
                 if nl.c_name[ng.cap_glob[i]] == "C8"]
            return k[0], layers
        k, layers = kind_of()
        self.assertEqual(k, CAP_GND)
        self.assertTrue(layers.is_ground[layers.index["NSUB"]])
        self.assertFalse(layers.is_ground[layers.index["M1"]])
        k, _ = kind_of(ground_z="off")
        self.assertNotEqual(k, CAP_GND)
        k, _ = kind_of(ground_z="off", ground_layers="^NSUB$")
        self.assertEqual(k, CAP_GND)


class TestPathAndFaces(Tmp):
    def test_main_path(self):
        from netlist_viewer.analysis import main_path
        run = _analyze(_write(self.d, "m.spf", MESH_SPF), config.load())
        net = [r for r in run["results"] if r.name == "N"][0]
        a = net.arcs[0]
        for k, d in a.details.items():
            nodes, edges = main_path(net.graph, d.R_kj, a.sink_nodes[k],
                                     a.arc.drivers)
            self.assertIn(nodes[0], set(int(x) for x in a.arc.drivers))
            self.assertEqual(nodes[-1], a.sink_nodes[k])
            u = d.R_kj[nodes]
            self.assertTrue(np.all(np.diff(u) > 0))
            self.assertAlmostEqual(u[-1], d.reff, places=9)
            self.assertAlmostEqual(a.v[nodes[-1]] / d.T, 1.0, places=9)

    def test_coupling_faces(self):
        from netlist_viewer.geometry import ShapeIndex, coupling_faces
        sh = {"lid": np.array([1, 1, 2]),
              "x1": np.array([0.0, 2.0, 0.0]), "x2": np.array([1.0, 3.0, 1.0]),
              "y1": np.array([0.0, 0.0, 0.0]), "y2": np.array([1.0, 1.0, 1.0]),
              "z1": np.array([0.0, 0.0, 2.0]), "z2": np.array([1.0, 1.0, 3.0]),
              "polys": [(3, 4.0, 5.0, np.array([[0.0, 0.0], [1.0, 0.0],
                                                [1.0, 1.0], [0.0, 1.0]]))]}
        sidx = ShapeIndex(sh, {1: "M1", 2: "M2", 3: "M3"})
        # side by side on M1: leaves box 0 through +x, enters box 1 via -x
        r = coupling_faces(sidx, ["M1"], [0.5], [0.5], [0.5],
                           ["M1"], [2.5], [0.5], [0.5])
        self.assertEqual([int(x[0]) for x in r], [0, 1, 1, 0])
        # M1 below M2: top of box 0, bottom of box 2
        r = coupling_faces(sidx, ["M1"], [0.5], [0.5], [0.5],
                           ["M2"], [0.5], [0.5], [2.5])
        self.assertEqual([int(x[0]) for x in r], [0, 5, 2, 4])
        # M2 below the M3 polygon: top of box 2, polygon bottom (face 0)
        r = coupling_faces(sidx, ["M2"], [0.5], [0.5], [2.5],
                           ["M3"], [0.5], [0.5], [4.5])
        self.assertEqual([int(x[0]) for x in r], [2, 5, 3, 0])
        # sideways from the polygon: through its +x side (edge 1)
        r = coupling_faces(sidx, ["M3"], [0.5], [0.5], [4.5],
                           ["M1"], [2.5], [0.5], [4.5])
        self.assertEqual((int(r[0][0]), int(r[1][0])), (3, 3))
        # steeply downwards it leaves through the polygon bottom
        r = coupling_faces(sidx, ["M3"], [0.5], [0.5], [4.5],
                           ["M1"], [2.5], [0.5], [0.5])
        self.assertEqual((int(r[0][0]), int(r[1][0])), (3, 0))


class TestWhatifAndQuality(Tmp):
    def setUp(self):
        Tmp.setUp(self)
        synth.make(self.d)
        self.cfg = config.load()

    def _exact(self, nr, layers, rc, a, k, rscale, cscale):
        from netlist_viewer.analysis import layer_cap_groups
        ng = nr.graph
        w = ng.cap_weight(self.cfg["miller_factor"]) * ng.cap_val
        CG = layer_cap_groups(ng, w, len(layers.names))
        cf = np.ones(len(layers.names) + 1)
        for nm, f in cscale.items():
            cf[layers.index[nm]] = f
        rs = np.ones(len(ng.e_r))
        for nm, f in rscale.items():
            rs[ng.e_cls == rc.index[nm]] = f
        sol = Solved(ng, a.arc.drivers, r_scale=rs)
        return float(sol.potentials(CG @ cf)[a.sink_nodes[k]])

    def _pred(self, rc, layers, a, d, rscale, cscale):
        from netlist_viewer.groups import Grouping
        g = Grouping(layers.names)
        sc = {"r": dict((k.lower(), v) for k, v in rscale.items()),
              "c": dict((k.lower(), v) for k, v in cscale.items()),
              "g": {}, "all_r": 1.0, "all_c": 1.0}
        sR = np.array([g.r_factor(n, sc) for n in rc.names])
        sC = np.array(g.code_factors(a.pairs, sc))
        return float((sR[:, None] * sC[None, :] * d.M).sum())

    def test_layer_matrix(self):
        run = _analyze(os.path.join(self.d, "cell_a.spf"), self.cfg)
        rc, layers = run["rc"], run["layers"]
        for nr in run["results"]:
            for a in nr.arcs:
                for k, d in a.details.items():
                    if d.T > 0:
                        self.assertAlmostEqual(d.M.sum() / d.T, 1.0,
                                               places=9)
                    else:
                        self.assertAlmostEqual(d.M.sum(), 0.0, places=25)
        # C scaling is exact; R scaling is exact on a tree (A1 has no loop)
        a1 = [r for r in run["results"] if r.name == "A1"][0]
        self.assertEqual(a1.graph.loops(), 0)
        a = a1.arcs[0]
        k = a.worst
        d = a.details[k]
        rsc, csc = {"M2": 0.7, "VIA1": 1.5}, {"M2": 1.3, "M1": 0.9}
        self.assertAlmostEqual(self._pred(rc, layers, a, d, rsc, csc) /
                               self._exact(a1, layers, rc, a, k, rsc, csc),
                               1.0, places=9)
        zn = [r for r in run["results"] if r.name == "ZN"][0]
        self.assertGreater(zn.graph.loops(), 0)
        a = zn.arcs[0]
        k = a.worst
        d = a.details[k]
        self.assertAlmostEqual(self._pred(rc, layers, a, d, {}, csc) /
                               self._exact(zn, layers, rc, a, k, {}, csc),
                               1.0, places=9)
        p = self._pred(rc, layers, a, d, rsc, csc)
        e = self._exact(zn, layers, rc, a, k, rsc, csc)
        self.assertLess(abs(p / e - 1), 0.02)

    def test_quality(self):
        from netlist_viewer.quality import BAD, OK, WARN, check_run
        st = read_structure(os.path.join(self.d, "cell_a.struct"))
        st.xy_scale = 0.001
        sp = os.path.join(self.d, "cell_a.sp")
        nl = read_netlist(sp, self.cfg)
        layers = Layers([nl], self.cfg, st)
        rc = ResClasses(nl, layers)
        res, idx = analyze_netlist(nl, layers, rc, self.cfg)
        run = {"nl": nl, "layers": layers, "rc": rc, "results": res,
               "idx": idx}
        rows = check_run(run, "A", self.cfg, st)
        self.assertEqual([r for r in rows if r["status"] in (BAD, WARN)], [])
        # the synthetic structure is tagged (net, node, floating, device)
        by = dict((r["item"], r) for r in rows)
        self.assertEqual(by["structure nets found in the netlist"]["status"],
                         OK)
        for k in ("net", "node", "floating", "device region"):
            self.assertIn(k, by["structure shape tags"]["value"])
        # half of the .pos lines missing, structure unit wrong
        pos = io.open(os.path.join(self.d, "cell_a.pos")).read().splitlines()
        _write(self.d, "cell_a.pos", "\n".join(pos[::2]) + "\n")
        nl = read_netlist(sp, self.cfg)
        st.xy_scale = 1.0
        layers = Layers([nl], self.cfg, st)
        rc = ResClasses(nl, layers)
        res, idx = analyze_netlist(nl, layers, rc, self.cfg)
        run = {"nl": nl, "layers": layers, "rc": rc, "results": res,
               "idx": idx}
        bad = dict((r["item"], r) for r in check_run(run, "A", self.cfg, st)
                   if r["status"] == BAD)
        self.assertIn("nodes with coordinates", bad)
        self.assertIn("structure size vs netlist size", bad)
        self.assertIn("0.001", bad["structure size vs netlist size"]["detail"])


class TestFormatsAndDiff(Tmp):
    def setUp(self):
        Tmp.setUp(self)
        synth.make(self.d)
        self.cfg = config.load()

    def test_spice_equals_spf(self):
        ra = _analyze(os.path.join(self.d, "cell_a.spf"), self.cfg)
        rb = _analyze(os.path.join(self.d, "cell_a.sp"), self.cfg)
        ta = dict((r.name, r) for r in ra["results"])
        tb = dict((r.name, r) for r in rb["results"])
        self.assertEqual(sorted(ta), sorted(tb))
        for name in ta:
            for x, y in zip(ta[name].arcs, tb[name].arcs):
                self.assertEqual(x.trans, y.trans)
                self.assertEqual(x.sink_names, y.sink_names)
                np.testing.assert_allclose(x.T, y.T, rtol=1e-9)

    def test_spice_pos_without_layer_attributes(self):
        """Real SPICE + .pos: no $lvl on R / C lines (layers from .pos),
        unit suffixes, '+' continuations, ';N' internal nodes, a cap
        inside a net, a .pos node that is not in the netlist."""
        import re
        src = os.path.join(self.d, "cell_a.sp")
        lines = []
        for k, line in enumerate(io.open(src).read().splitlines()):
            t = line.split()
            if t and t[0][0] in "RC":
                t = re.sub(r"\s*\$\S+", "", line).split()
                v = float(t[3])
                t[3] = ("%gk" % (v / 1e3)) if t[0][0] == "R" else \
                    ("%gf" % (v * 1e15))
                if k % 5 == 0:
                    lines += [" ".join(t[:3]), "+ " + " ".join(t[3:])]
                    continue
                line = " ".join(t)
            lines.append(line)
        lines.insert(-1, "Cp1 ZN&1 ZN&2 1e-22")
        sp = _write(self.d, "blk.sp", "\n".join(lines) + "\n")
        pos = io.open(os.path.join(self.d, "cell_a.pos")).read().splitlines()
        pos = [(";" if i % 2 else "") + l for i, l in enumerate(pos)]
        _write(self.d, "blk.pos", "\n".join(pos + [
            "N VPP 0.01 0.02 NSUB"]) + "\n")
        st = read_structure(os.path.join(self.d, "cell_a.struct"))
        st.xy_scale = 0.001
        nl = read_netlist(sp, self.cfg)
        self.assertEqual(int(np.isnan(nl.node_x).sum()), 0)
        layers = Layers([nl], self.cfg, st)
        rc = ResClasses(nl, layers)
        # resistors between two layers are named after the via layer of
        # the stack between them
        self.assertTrue(set(["CO", "VIA1", "VIA2"]) <= set(rc.names))
        res, _ = analyze_netlist(nl, layers, rc, self.cfg)
        ref = _analyze(os.path.join(self.d, "cell_a.spf"), self.cfg)
        ta = dict((r.name, r) for r in res)
        for r in ref["results"]:
            for x, y in zip(ta[r.name].arcs, r.arcs):
                np.testing.assert_allclose(x.T, y.T, rtol=1e-5)

    def test_neck_found(self):
        ra = _analyze(os.path.join(self.d, "cell_a.spf"), self.cfg)
        zn = [r for r in ra["results"] if r.name == "ZN"][0]
        kinds = [(n["class"], n["kind"]) for n in zn.necks]
        self.assertIn(("M2", "narrow_wire"), kinds)
        # the widened version has no narrow M2 wire
        rb = _analyze(os.path.join(self.d, "cell_b.spf"), self.cfg)
        zb = [r for r in rb["results"] if r.name == "ZN"][0]
        self.assertNotIn(("M2", "narrow_wire"),
                         [(n["class"], n["kind"]) for n in zb.necks])

    def test_process_exact_close_to_linear(self):
        ra = _analyze(os.path.join(self.d, "cell_a.spf"), self.cfg)
        zn = [r for r in ra["results"] if r.name == "ZN"][0]
        rows = zn.process["rise"]
        self.assertTrue(rows)
        for r in rows:
            if r["what"] == "R" and r["dT_exact_pct"] is not None:
                self.assertAlmostEqual(r["dT_exact_pct"], r["dT_lin_pct"],
                                       delta=0.1 * abs(r["dT_lin_pct"]) +
                                       1e-6)

    def test_diff_splits_add_up(self):
        ra = _analyze(os.path.join(self.d, "cell_a.spf"), self.cfg)
        rb = _analyze(os.path.join(self.d, "cell_b.sp"), self.cfg)
        d = diff_runs(ra, rb, self.cfg)
        self.assertTrue(d["arcs"])
        top = d["arcs"][0]
        self.assertLess(top.dT, 0)          # B is faster
        for arc in d["arcs"]:
            sr = sum(r[3] for r in arc.by_rclass)
            sc = sum(r[3] for r in arc.by_cap)
            self.assertAlmostEqual(sr, arc.dT, delta=1e-9 * abs(arc.T_a) +
                                   1e-24)
            self.assertAlmostEqual(sc, arc.dT, delta=1e-9 * abs(arc.T_a) +
                                   1e-24)
            t = arc.tiles
            st = t["dr"].sum() + t["unplaced_r"]
            self.assertAlmostEqual(st, arc.dT, delta=1e-9 * abs(arc.T_a) +
                                   1e-24)
        # ZN got faster mostly because the neighbour A1 moved away
        zn = [a for a in d["arcs"] if a.net == "ZN"][0]
        self.assertEqual(zn.by_cap[0][0], "cc:A1")


class TestBusDemo(Tmp):
    def test_bus_coupling(self):
        from netlist_viewer.report import aggressors
        synth.make(self.d, kind="bus")
        cfg = config.load()
        run = _analyze(os.path.join(self.d, "bus.sp"), cfg)
        res = dict((r.name, r) for r in run["results"])
        nl = run["nl"]
        top = dict((n, aggressors(res[n].graph, nl)[0][0])
                   for n in ("S2", "S3", "S5", "X0"))
        self.assertEqual(top["S2"], "S3")       # the close pair
        self.assertEqual(top["S3"], "S2")
        self.assertEqual(top["S5"], "VSS")      # shielded
        self.assertEqual(top["X0"], "X1")
        # area coupling between the M4 net and the M2 signal under it
        x0 = dict((a[0], a[2]) for a in aggressors(res["X0"].graph, nl))
        self.assertGreater(x0.get("S1", 0), x0.get("S0", 0))
        for r in res.values():
            for a in r.arcs:
                self.assertFalse(a.open.any())
        # the Coupling tab: power nets are victims too (flagged, no delay);
        # the coupling S5 -> VSS is VSS -> S5 seen from the other side
        from netlist_viewer.viewer import coupling_table
        ct = coupling_table(run, list(res.values()))
        names, pwr = ct["names"], ct["power"]
        self.assertTrue(pwr[names.index("VSS")])
        self.assertFalse(pwr[names.index("S5")])

        def cc(v, a):
            iv, ia = names.index(v), names.index(a)
            return sum(c for vn, an, c in zip(ct["vn"], ct["an"], ct["c"])
                       if vn == iv and an == ia)
        self.assertGreater(cc("VSS", "S5"), 0)
        self.assertAlmostEqual(cc("VSS", "S5") / cc("S5", "VSS"), 1.0,
                               places=4)
        vss = names.index("VSS")
        self.assertTrue(all(d is None for vn, d in zip(ct["vn"], ct["d"])
                            if vn == vss))


NAND2_SP = """\
* NAND2: parallel P, series N through the internal net n1
.SUBCKT nand2 A B ZN VDD VSS
RA1 A A&1 10
RA2 A&1 A&2 10
RA3 A&1 A&3 10
RB1 B B&1 10
RB2 B&1 B&2 10
RB3 B&1 B&3 10
RZ1 ZN ZN&1 20
RZ2 ZN&1 ZN&2 20
RZ3 ZN&1 ZN&3 20
RZ4 ZN&1 ZN&4 20
RN1 n1&1 n1&2 5
RV1 VDD VDD&1 5
RV2 VDD&1 VDD&2 5
RV3 VDD&1 VDD&3 5
RS1 VSS VSS&1 5
RS2 VSS&1 VSS&2 5
C1 A&1 0 1e-16
C2 B&1 0 1e-16
C3 ZN&1 0 5e-16
C4 ZN&2 0 1e-16
XMPA ZN&2 A&2 VDD&2 VDD pch
XMPB ZN&3 B&2 VDD&3 VDD pch
XMN1 ZN&4 A&3 n1&1 VSS nch
XMN2 n1&2 B&3 VSS&2 VSS nch
.ENDS
"""


class TestSignalPath(Tmp):
    def _paths(self, **over):
        from netlist_viewer import stage
        cfg = config.load()
        cfg.update(over)
        run = _analyze(_write(self.d, "nand2.sp", NAND2_SP), cfg)
        paths, notes, topo = stage.find_paths(run, cfg)
        nl = run["nl"]
        out = {}
        for p in paths:
            out[(nl.nets[p.inp], nl.nets[p.out], p.trans)] = p
        return out, topo, nl

    def test_nand2(self):
        paths, topo, nl = self._paths()
        self.assertEqual(sorted(nl.nets[i] for i in topo.inputs()),
                         ["A", "B"])
        self.assertEqual(topo.roles[nl.nets.index("VDD")], "vdd")
        self.assertEqual(topo.roles[nl.nets.index("VSS")], "vss")
        self.assertEqual(sorted(paths), [("A", "ZN", "fall"),
                                         ("A", "ZN", "rise"),
                                         ("B", "ZN", "fall"),
                                         ("B", "ZN", "rise")])
        # rise: only the P device gated by the switching input
        p = paths[("A", "ZN", "rise")]
        self.assertEqual([d.name for d, _, _, _ in p.devices], ["XMPA"])
        self.assertEqual(p.stages[0]["rails"], ["VDD"])
        # fall: both N devices of the series stack, through n1
        p = paths[("B", "ZN", "fall")]
        self.assertEqual(sorted((d.name, s, ser) for d, s, ser, _ in
                                p.devices),
                         [("XMN1", 1.0, True), ("XMN2", 1.0, True)])
        nets = dict((n.name, n) for n in p.nets)
        self.assertEqual(sorted(nets), ["B", "VSS", "ZN", "n1"])
        self.assertEqual(nets["n1"].role, "internal")
        self.assertEqual(nets["B"].trans, "rise")
        # charge: ZN wire capacitance + 1 fF port load (no gate on ZN)
        q = nets["ZN"].q
        self.assertAlmostEqual(q, 6e-16 + 1e-15, places=20)
        # the whole charge passes the internal net and the VSS port
        for nm in ("ZN", "n1", "VSS"):
            self.assertAlmostEqual(nets[nm].cur.max() / q, 1.0, places=9)
        self.assertTrue(nets["VSS"].path)
        # input net: from the port into its capacitance and gates
        self.assertAlmostEqual(nets["B"].q, 1e-16 + 2e-16, places=20)

    def test_roles_and_wanted(self):
        # VSS taken as a signal: no fall path to a VSS rail
        paths, topo, nl = self._paths(signal_nets="^VSS$",
                                      signal_paths=["A:ZN"])
        self.assertEqual(sorted(paths), [("A", "ZN", "rise")])


class TestScale(Tmp):
    def test_scaled_netlists(self):
        from netlist_viewer.scale import factors, load_scaling, rewrite
        synth.make(self.d)
        cfg = config.load()
        sc = load_scaling(None, ["M2=0.7", "VIA1=1.5"], ["M2=1.3"])
        for name, fmt in (("cell_a.sp", "spice"), ("cell_a.spf", "spf")):
            src = os.path.join(self.d, name)
            nl = read_netlist(src, cfg)
            layers = Layers([nl], cfg)
            rc = ResClasses(nl, layers)
            fr, fc, unused = factors(nl, rc, layers, sc)
            self.assertEqual(unused, [])
            out = os.path.join(self.d, "s_" + name)
            n = rewrite(src, out, nl, fr, fc, "test", fmt)
            self.assertEqual(n, int((fr != 1).sum() + (fc != 1).sum()))
            if fmt == "spice":
                shutil.copyfile(os.path.join(self.d, "cell_a.pos"),
                                os.path.join(self.d, "s_cell_a.pos"))
            nb = read_netlist(out, cfg)
            np.testing.assert_allclose(nb.r_val, nl.r_val * fr, rtol=1e-5)
            np.testing.assert_allclose(nb.c_val, nl.c_val * fc, rtol=1e-5)
            # only value lines differ (plus the two header lines)
            a = io.open(src).read().splitlines()
            b = io.open(out).read().splitlines()[2:]
            self.assertEqual(len(a), len(b))
            for x, y in zip(a, b):
                if x != y:
                    self.assertIn(x.split()[0][0], "RC*")
            if fmt == "spf":
                for net, v in nl.spf_net_cap.items():
                    self.assertGreater(nb.spf_net_cap[net], 0)
                zn = nl.net_id["ZN"]
                m = (nl.node_net[nl.c_a] == zn) | \
                    ((nl.c_b >= 0) & (nl.node_net[np.maximum(nl.c_b, 0)]
                                      == zn))
                ratio = (nl.c_val[m] * fc[m]).sum() / nl.c_val[m].sum()
                self.assertAlmostEqual(nb.spf_net_cap["ZN"] /
                                       nl.spf_net_cap["ZN"], ratio, places=4)

    def test_scale_command_verify(self):
        synth.make(self.d)
        out = os.path.join(self.d, "sc")
        y = _write(self.d, "w.yaml", "r: {M2: 0.7}\nc: {M2: 1.3}\n")
        self.assertEqual(main(["scale", os.path.join(self.d, "cell_a.sp"),
                               "-w", y, "-o", out, "--verify"]), 0)
        rows = io.open(os.path.join(out, "verify.csv")).read().splitlines()
        self.assertGreater(len(rows), 5)
        hdr = rows[0].split(",")
        i_p, i_e = hdr.index("predicted_ps"), hdr.index("exact_ps")
        for line in rows[1:]:
            f = line.split(",")
            if f[0] == "A1":          # tree net: the prediction is exact
                self.assertAlmostEqual(float(f[i_p]) / float(f[i_e]), 1.0,
                                       places=5)
        self.assertTrue(os.path.exists(os.path.join(out, "index.html")))


class TestCommandLine(Tmp):
    def test_analyze_and_diff(self):
        synth.make(self.d)
        a = os.path.join(self.d, "cell_a.spf")
        b = os.path.join(self.d, "cell_b.sp")
        s = os.path.join(self.d, "cell_a.struct")
        out = os.path.join(self.d, "out")
        self.assertEqual(main(["analyze", a, "-s", s, "-o", out]), 0)
        self.assertEqual(main(["diff", a, b, "-s", s, "-o", out + "2",
                               "--bbox", "0,0,6,2"]), 0)
        for o in (out, out + "2"):
            with io.open(os.path.join(o, "index.html"), "rb") as f:
                data = f.read()
            self.assertTrue(len(data) > 100000)
            self.assertEqual(data.decode("ascii").count("@@DATA@@"), 0)
            for name in ("summary.txt",):
                self.assertTrue(os.path.exists(os.path.join(o, name)))

    def test_stack_command(self):
        p = _write(self.d, "s.txt", USER_STRUCT)
        self.assertEqual(main(["stack", p]), 0)


class TestMailable(unittest.TestCase):
    """Gmail refuses archives that contain these file types."""
    BLOCKED = (".ade .adp .apk .appx .appxbundle .bat .cab .chm .cmd .com "
               ".cpl .diagcab .diagcfg .diagpack .dll .dmg .ex .ex_ .exe "
               ".hta .img .ins .iso .isp .jar .jnlp .js .jse .lib .lnk .mde "
               ".msc .msi .msix .msixbundle .msp .mst .nsh .pif .ps1 .scr "
               ".sct .shb .sys .vb .vbe .vbs .vhd .vxd .wsc .wsf .wsh "
               ".xll").split()

    def test_no_blocked_file_types(self):
        bad = []
        for base, _, files in os.walk(ROOT):
            if ".git" in base or "__pycache__" in base:
                continue
            for f in files:
                if os.path.splitext(f)[1].lower() in self.BLOCKED:
                    bad.append(os.path.join(base, f))
        self.assertEqual(bad, [])


class TestAscii(unittest.TestCase):
    def test_sources_are_ascii(self):
        bad = []
        for base, _, files in os.walk(ROOT):
            if ".git" in base:
                continue
            for f in files:
                if f.endswith((".py", ".js", ".css", ".html", ".md", ".txt",
                               ".yaml", ".toml", ".csh")) or \
                        f == "netlist_viewer":
                    p = os.path.join(base, f)
                    with io.open(p, "rb") as fh:
                        data = fh.read()
                    try:
                        data.decode("ascii")
                    except UnicodeDecodeError:
                        bad.append(p)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
