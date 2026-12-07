"""Structure file: z on the layer lines (layer NAME z0 z1 ID=...) against
the '; z=' stack."""

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import synth  # noqa: E402
from netlist_viewer.cli import main  # noqa: E402
from netlist_viewer.structure import read_structure  # noqa: E402

LINE_Z_STRUCT = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=0.3
; M2
; z=0.2
; VIA1
; z=0.1
; M1
; z=0.05
; OD
; z=0 --- groundplane ----
; NSUB
; z=-0.0001
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M2 0.3 0.2 ID=3
layer VIA1 0.1 0.2 ID=2 thickness=0.1
layer m1 0.1 0.18 ID=1
layer OD ID=4
layer NSUB -0.0001 0 ID=5
layer M3 0.35 0.45 ID=6
layer m3_dr ID=7 plotLayer=6
layer bad 0.5 ID=8
;*************** BODY ******************
(setLayer 1
0 0 10 1)
(setLayer 7
0 0 10 1)
RCchecksum 0
"""


OWN_Z_STRUCT = """\
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=0.3
; M2
; z=0.1
; M1
; z=0.05
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M1 0.05 0.1 ID=1
layer M1_dr 0.06 0.12 ID=7 plotLayer=1
layer M1_x ID=8 plotLayer=1
;*************** BODY ******************
(setLayer 7
0 2 10 3)
(setLayer 8
0 4 10 5)
RCchecksum 0
"""


class TestLayerLineZ(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="nlv_lz_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_layer_line_z_wins_and_is_compared(self):
        p = os.path.join(self.d, "s.struct")
        with open(p, "w") as f:
            f.write(LINE_Z_STRUCT)
        st = read_structure(p)
        # the layer line wins (also with another case of the name)
        self.assertEqual(st.layer_z("M1"), (0.1, 0.18))
        self.assertNotIn("M1", st.stack)
        self.assertEqual(st.stack_src["m1"], "layer line")
        self.assertEqual(st.layer_z("M2"), (0.2, 0.3))   # z0 > z1 sorted
        self.assertEqual(st.layer_z("M3"), (0.35, 0.45))  # line only
        self.assertEqual(st.layer_z("OD"), (0.0, 0.05))   # '; z=' only
        self.assertEqual(st.stack_src["OD"], "; z= stack")
        self.assertEqual(st.ground_z(), 0.0)
        status = dict((r[0], r[3]) for r in st.z_compare)
        self.assertEqual(status["m1"], "MISMATCH")
        self.assertEqual(status["M2"], "same")
        self.assertEqual(status["NSUB"], "same")
        self.assertEqual(status["M3"], "layer line only")
        self.assertEqual(status["OD"], "; z= only")
        self.assertTrue(any("m1" in w and "layer line" in w
                            for w in st.warnings))
        rep = "\n".join(st.layer_report())
        self.assertIn("WARNING: layer line z differs", rep)
        self.assertIn("one number after the name", rep)
        # plotLayer still decides which layer draws the shapes
        self.assertEqual(st.draw_id(7), 6)
        self.assertEqual(st.layer_draw[8], (None, None))

    def test_struct_layer_z_own(self):
        p = os.path.join(self.d, "o.struct")
        with open(p, "w") as f:
            f.write(OWN_Z_STRUCT)
        st = read_structure(p)

        def zs():
            sh = st.shapes()
            return dict((int(o), (round(a, 6), round(b, 6))) for o, a, b in
                        zip(sh["olid"], sh["z1"], sh["z2"]))
        # default: the z of the plotLayer, also for M1_dr with its own z
        self.assertEqual(zs(), {7: (0.05, 0.1), 8: (0.05, 0.1)})
        self.assertIn("not used", "\n".join(st.layer_report()))
        st.own_z = True
        # own: M1_dr at its own z; M1_x has none and keeps the plotLayer z
        self.assertEqual(zs(), {7: (0.06, 0.12), 8: (0.05, 0.1)})
        self.assertEqual(st.draw_id(7), 1)      # still drawn as M1


class TestDemo(unittest.TestCase):
    """synth --kind demo: the inputs show every layer / structure case."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="nlv_demo_")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_demo_runs_and_shows_the_cases(self):
        src = os.path.join(self.d, "demo")
        synth.make(src, kind="demo")
        for cf, out, mode in (("demo.toml", "o1", "plotLayer"),
                              ("demo_own.toml", "o2", "own")):
            o = os.path.join(self.d, out)
            self.assertEqual(main([
                "analyze", os.path.join(src, "demo.sp"),
                "-s", os.path.join(src, "demo.struct"),
                "--z-map", os.path.join(src, "demo_zmap.txt"),
                "-c", os.path.join(src, cf), "-o", o]), 0)
            with open(os.path.join(o, "layers_debug.txt")) as f:
                dbg = f.read()
            for part in ("MISMATCH", "; z= only", "layer line only",
                         "one number after the name", "plotLayer=77 (no "
                         "such ID)", "between M1 and M2", "z map '^V2_",
                         "ground layers: NSUB", "ground plane at z = 0"):
                self.assertIn(part, dbg, (out, part))
            if mode == "own":
                self.assertIn("z 0.21 .. 0.29 (own z", dbg)
            else:
                self.assertIn("not used: struct_layer_z = plotLayer", dbg)
            with open(os.path.join(o, "index.html")) as f:
                page = f.read()
            self.assertIn('"view_edges":true', page)


if __name__ == "__main__":
    unittest.main()
