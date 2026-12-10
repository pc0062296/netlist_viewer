"""The compare command: matching of nets, the index tables, the delay
attribution (exact for a uniform scaling of tree nets), the comparison file
and the per-netlist settings."""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import cli, compare, synth  # noqa: E402
from netlist_viewer.compare import CompareError  # noqa: E402

LOOPS = [k for k, (key, _, _) in enumerate(compare.NET_ROWS)
         if key == "loops"][0]


def _quiet(fn, *a):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        return fn(*a)


def _run(argv):
    return _quiet(cli.run_compare, cli.parse_args(argv))


def _sym_c(table):
    """Capacitor factor by the unordered layer pair."""
    def f(a, b):
        return table.get(frozenset((a, b)), 1.0)
    return f


class TestCompare(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="nlv_cmp_")
        _quiet(synth.make, cls.d, 3, 0.25, "compare")
        cls.v1 = os.path.join(cls.d, "version", "v1.spf")
        with open(cls.v1) as f:
            cls.v1_text = f.read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def _write(self, name, text):
        p = os.path.join(self.d, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def test_identical(self):
        p = self._write("same.spf", synth.spf_variant(self.v1_text,
                                                      renumber=True))
        r = _run(["compare", self.v1, p, "--name", "a,b"])
        cmp = r["cmp"]
        # every signal net matched; the power nets are records too
        pw = [c for j, c in enumerate(cmp["names"])
              if cmp["recs"][0][j].get("pw")]
        self.assertTrue(pw)
        self.assertEqual(len(cmp["matched"]) + len(pw), len(cmp["names"]))
        self.assertTrue(cmp["matched"])
        for t, s, k, kind, vals in compare.tables(cmp):
            self.assertAlmostEqual(vals[0] or 0.0, vals[1] or 0.0, places=9,
                                   msg="%s %s %s" % (t, s, k))
        G = cmp["groupings"]
        rcl = [x["rc"].names for x in cmp["runs"]]
        for j, c in enumerate(cmp["names"]):
            if cmp["recs"][0][j].get("pw"):
                continue
            at = compare.attribution(cmp["recs"][0][j], G[0], rcl[0],
                                     cmp["recs"][1][j], G[1], rcl[1])
            self.assertIsNotNone(at)
            for row in at["rows"]:
                self.assertAlmostEqual(row[5], 0.0, places=12)
            self.assertAlmostEqual(at["rest"], 0.0, places=12)

    def test_scaled_exact(self):
        """R of a layer, Cground of a layer and Ccoupling of a layer pair
        scaled uniformly: on a net without loops the parts add up to the
        change exactly (rest 0) and the ratios are the factors."""
        cf = {frozenset(("a1", "GND")): 1.25,
              frozenset(("a_poly", "nsd")): 0.7,
              frozenset(("a1", "a2")): 1.4}
        p = self._write("scaled.spf", synth.spf_variant(
            self.v1_text, r={"a1": 1.3, "CO": 0.8}, c=_sym_c(cf),
            renumber=True))
        r = _run(["compare", self.v1, p, "--name", "a,b"])
        cmp = r["cmp"]
        G = cmp["groupings"]
        rcl = [x["rc"].names for x in cmp["runs"]]
        checked = 0
        for j, c in enumerate(cmp["names"]):
            ra, rb = cmp["recs"][0][j], cmp["recs"][1][j]
            if ra.get("pw"):
                continue
            at = compare.attribution(ra, G[0], rcl[0], rb, G[1], rcl[1])
            self.assertIsNotNone(at)
            d = at["TB"] - at["TA"]
            self.assertAlmostEqual(sum(x[5] for x in at["rows"]) +
                                   at["rest"], d, places=12)
            if ra["m"][LOOPS]:
                continue
            checked += 1
            self.assertLess(abs(at["rest"]), 1e-4 * abs(at["TA"]) + 1e-12,
                            c)
            ratio = dict(((x[0], x[1]), x[2]) for x in at["rows"])
            if ("R", "CO") in ratio:
                self.assertAlmostEqual(ratio[("R", "CO")], 0.8, places=4)
            if ("R", "a1") in ratio:
                self.assertAlmostEqual(ratio[("R", "a1")], 1.3, places=4)
            if ("Cground", "a1") in ratio:
                self.assertAlmostEqual(ratio[("Cground", "a1")], 1.25,
                                       places=4)
            for k, v in ratio.items():
                if k[0] == "Ccoupling" and k[1] == "a1 <-> a2":
                    self.assertAlmostEqual(v, 1.4, places=4)
        self.assertGreater(checked, 2)
        # the predicted total equals the recomputed one for a tree net:
        # sum over (class, pair) of M * rho * gamma
        tab = dict(((t, s, k), v) for t, s, k, _, v in compare.tables(cmp))
        ct = tab[("cap", "total", "Ctotal")]
        self.assertGreater(ct[1], ct[0])

    def test_version_set(self):
        r = _run(["compare", os.path.join(self.d, "version",
                                          "compare_version.toml")])
        cmp, cdata = r["cmp"], r["cdata"]
        self.assertEqual(r["labels"], ["v1", "v2", "v3"])
        # every signal net matched; the power nets are records too
        pw = [c for j, c in enumerate(cmp["names"])
              if cmp["recs"][0][j].get("pw")]
        self.assertTrue(pw)
        self.assertEqual(len(cmp["matched"]) + len(pw), len(cmp["names"]))
        # one layer list (the union) for all netlists, the base first
        names = [x["layers"].names for x in cmp["runs"]]
        self.assertEqual(names[0], names[1])
        self.assertEqual(names[0], names[2])
        # v3 uses tool names mapped back by layer_map
        self.assertNotIn("metal1", names[2])
        tab = dict(((t, s, k), v) for t, s, k, _, v in compare.tables(cmp))
        cf = tab[("cap", "Ccoupling by coupling group", "cf")]
        self.assertAlmostEqual(cf[1] / cf[0], 1.15, places=4)
        up = tab[("cap", "Ccoupling by coupling group", "up")]
        self.assertAlmostEqual(up[1] / up[0], 0.9, places=4)
        self.assertAlmostEqual(cf[2], cf[0], places=9)
        g = tab[("cap", "total", "Cground")]
        self.assertAlmostEqual(g[2] / g[0], 1.03, places=4)
        # Ctotal = Ccoupling + Cground; the parts add up to their total
        # (values of the records: 6 digits)
        for i in range(3):
            ct = tab[("cap", "total", "Ctotal")][i]
            self.assertLess(abs(tab[("cap", "total", "Ccoupling")][i] +
                                g[i] - ct), 1e-5 * ct)
            for s, t in (("Ctotal by layer", "Ctotal"),
                         ("Ccoupling by coupling group", "Ccoupling"),
                         ("Ccoupling by layer pair", "Ccoupling"),
                         ("Cground by layer", "Cground")):
                parts = sum(v[i] or 0.0 for (a, b, _), v in tab.items()
                            if a == "cap" and b == s)
                self.assertLess(abs(parts - tab[("cap", "total", t)][i]),
                                1e-5 * ct, s)
        # coupling by aggressor net (the Compare scope "chosen nets to
        # chosen nets"): adds up to the coupling of the net, the coupling
        # to power nets to c[2]; a capacitor between two nets is in both
        # records with the same value
        an, apw = cdata["anames"], cdata["apower"]
        self.assertEqual(sorted(a for a, p in zip(an, apw) if p),
                         ["VDD", "VSS"])
        for i in range(3):
            byp = {}
            for j, c in enumerate(cmp["names"]):
                rec = cmp["recs"][i][j]
                self.assertIn("ag", rec, c)
                tot = rec["c"][1] + rec["c"][2]
                self.assertLess(abs(sum(e[2] for e in rec["ag"]) - tot),
                                1e-5 * tot + 1e-12, c)
                if not rec.get("pw"):
                    pws = sum(e[2] for e in rec["ag"] if apw[e[0]])
                    self.assertLess(abs(pws - rec["c"][2]), 1e-5 * tot +
                                    1e-12, c)
                for e in rec["ag"]:
                    k = (c, an[e[0]])
                    byp[k] = byp.get(k, 0.0) + e[2]
            for (a, b), v in byp.items():
                self.assertLess(abs(byp.get((b, a), 0.0) - v), 1e-5 * v,
                                (a, b))
        # input nets: every kept gate with its own split, the slowest first
        for c in ("I", "IA"):
            j = cmp["names"].index(c)
            e = [a for a in cmp["recs"][0][j]["a"] if a["t"] == "in"][0]
            ks = e["ks"]
            self.assertEqual(len(ks), 2)
            self.assertNotEqual(ks[0]["s"], ks[1]["s"])
            self.assertGreaterEqual(ks[0]["T"], ks[1]["T"])
            self.assertEqual(ks[0]["T"], e["T"])
            for k in ks:
                self.assertAlmostEqual(sum(x[2] for x in k["M"]) / k["T"],
                                       1.0, places=4)
        # ties of the slowest sink: every netlist takes the base's sink
        j = cmp["names"].index("I")
        sinks = [compare.pick_arc(cmp["recs"][i][j],
                                  ref=cmp["recs"][0][j])["s"]
                 for i in range(3)]
        self.assertEqual(len(set(sinks)), 1)
        self.assertEqual(cdata["base"], 0)
        self.assertFalse([c for c in cdata["checks"]
                          if not c.startswith("info:")])

    def test_process_set(self):
        r = _run(["compare", os.path.join(self.d, "process",
                                          "compare_process.toml")])
        cmp = r["cmp"]
        # every signal net matched; the power nets are records too
        pw = [c for j, c in enumerate(cmp["names"])
              if cmp["recs"][0][j].get("pw")]
        self.assertTrue(pw)
        self.assertEqual(len(cmp["matched"]) + len(pw), len(cmp["names"]))
        self.assertTrue(all(o.endswith("_n2") for o, c in zip(
            cmp["own"][1], cmp["names"]) if o and c not in pw))
        tab = dict(((t, s, k), v) for t, s, k, _, v in compare.tables(cmp))
        # merged onto the names of the base: the rows meet
        for k in ("a", "poly", "nsd", "psd"):
            v = tab[("cap", "Ctotal by layer", k)]
            self.assertTrue(v[0] and v[1], k)
        w = tab[("res", "wire length (um)", "a")]
        self.assertAlmostEqual(w[1] / w[0], 0.7, places=3)

    def test_base_choice(self):
        m = os.path.join(self.d, "version", "compare_version.toml")
        r = _run(["compare", m, "--base", "v2"])
        self.assertEqual(r["base"], 1)
        self.assertEqual(r["cdata"]["base"], 1)
        with self.assertRaises(CompareError):
            _run(["compare", m, "--base", "nope"])

    def test_cli_outputs(self):
        out = os.path.join(self.d, "out_v")
        rc = _quiet(cli.main, ["compare", os.path.join(
            self.d, "version", "compare_version.toml"), "-o", out,
            "--no-3d"])
        self.assertEqual(rc, 0)
        for f in ("index.html", "summary.txt", "compare_tables.csv",
                  "compare_nets.csv", "compare_attribution.csv",
                  "layers_debug.txt"):
            self.assertTrue(os.path.isfile(os.path.join(out, f)), f)
        with open(os.path.join(out, "summary.txt")) as f:
            text = f.read()
        self.assertIn("COMPARISON (base v1", text)
        self.assertIn("DELAY CHANGE v2 vs v1", text)

    def test_manifest_errors(self):
        def bad(text):
            p = self._write("bad.toml", text)
            with self.assertRaises(CompareError):
                compare.read_manifest(p)
        one = '[[dataset]]\nname = "a"\nnetlist = "x.spf"\n'
        two = one + '[[dataset]]\nname = "b"\nnetlist = "y.spf"\n'
        bad(one)
        bad('colour = 1\n' + two)
        bad('mode = "other"\n' + two)
        bad(two.replace('name = "b"', 'name = "a"'))
        bad(two + 'wrong = 1\n')
        bad('[[dataset]]\nname = "a"\n' + one)
        ok = compare.read_manifest(self._write("ok.toml", two))
        self.assertEqual(ok["datasets"][0]["netlist"],
                         os.path.join(self.d, "x.spf"))

    def test_renamer(self):
        f = compare.renamer(['(.*)_n2  \\1', 'X(\\d+)  Y\\1'], "net_map")
        self.assertEqual(f("A_n2"), "A")
        self.assertEqual(f("X12"), "Y12")
        self.assertEqual(f("B"), "B")
        self.assertIsNone(compare.renamer([], "net_map"))
        with self.assertRaises(CompareError):
            compare.renamer(["(bad"], "net_map")
        with self.assertRaises(CompareError):
            compare.renamer(["(bad  x"], "net_map")

    def test_rel(self):
        self.assertAlmostEqual(compare.rel(2.0, 3.0), 50.0)
        self.assertIsNone(compare.rel(0.0, 3.0))
        self.assertIsNone(compare.rel(None, 3.0))


if __name__ == "__main__":
    unittest.main()
