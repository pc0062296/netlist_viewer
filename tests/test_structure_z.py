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


if __name__ == "__main__":
    unittest.main()
