"""Run files (OUT/run.toml): written by every command with absolute paths
and the settings that differ from the defaults, read back by the run
command; the .pos / .cap files found next to a netlist; a comparison with
a structure file per netlist."""

import contextlib
import io
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import cli, config, runfile, synth  # noqa: E402
from netlist_viewer.runfile import RunFileError  # noqa: E402


def _quiet(fn, *a):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        r = fn(*a)
    return r, err.getvalue()


def _copy(src, dst):
    shutil.copyfile(src, dst)
    return dst


class TestRunFile(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="nlv_run_")
        g = os.path.join(cls.d, "g")
        _quiet(synth.make, g, 3, 0.25, "groups")
        cls.cfg = os.path.join(g, "groups.toml")
        sp, pos, st = [os.path.join(g, "groups." + e)
                       for e in ("sp", "pos", "struct")]
        # n1: one .pos and one .cap with other names
        # n2: the netlist's own .pos besides another; two .cap files
        # n3: .pos and .cap with the netlist's name
        cls.n = {}
        for k, pos_names, cap_names in (
                ("n1", ["whatever.pos"], ["s.cap"]),
                ("n2", ["net2.pos", "other.pos"], ["x.cap", "y.cap"]),
                ("n3", ["net3.pos"], ["net3.cap"])):
            dd = os.path.join(cls.d, k)
            os.makedirs(dd)
            net = _copy(sp, os.path.join(dd, "net%s.sp" % k[1]))
            for p in pos_names:
                _copy(pos, os.path.join(dd, p))
            for c in cap_names:
                _copy(st, os.path.join(dd, c))
            cls.n[k] = net

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def _p(self, *a):
        return os.path.join(self.d, *a)

    # ------------------------------------------------------------ auto-find
    def test_auto_find(self):
        (r, log) = _quiet(cli._inputs, self.n["n1"], None, None, None)
        self.assertEqual(r, (self._p("n1", "whatever.pos"),
                             self._p("n1", "s.cap"), "spice"))
        self.assertIn("the only .pos file", log)
        # the netlist's own name first; two .cap files: none taken
        (r, log) = _quiet(cli._inputs, self.n["n2"], None, None, None)
        self.assertEqual(r, (self._p("n2", "net2.pos"), None, "spice"))
        self.assertIn("2 .cap files", log)
        (r, _) = _quiet(cli._inputs, self.n["n3"], None, None, None)
        self.assertEqual(r[:2], (self._p("n3", "net3.pos"),
                                 self._p("n3", "net3.cap")))
        # "none": no file, no search; a given file is kept
        (r, _) = _quiet(cli._inputs, self.n["n1"], "none", "NONE", None)
        self.assertEqual(r, ("", None, "spice"))
        (r, _) = _quiet(cli._inputs, self.n["n2"], None,
                        self._p("n2", "y.cap"), None)
        self.assertEqual(r[1], self._p("n2", "y.cap"))

    # ------------------------------------------------------------ text/read
    def test_text_read_round_trip(self):
        cfg, _ = _quiet(config.load, self.cfg)
        ch = runfile.changed(cfg)
        self.assertIn("layer_merge", ch)
        self.assertIn("cap_groups", ch)
        self.assertNotIn("miller_factor", ch)
        own = dict(ch)
        own["miller_factor"] = 1.5
        ds = [{"name": "a", "netlist": self.n["n1"], "pos": "",
               "format": "spice", "structure": None, "z_map": None},
              {"name": "b", "netlist": self.n["n3"], "pos": "x.pos",
               "format": "spice", "structure": "s.cap", "z_map": None}]
        text = runfile.text("compare", self._p("o"), ds, [ch, own],
                            {"net": "", "path": ["I:ZN"], "min_share": 0.1,
                             "no_3d": False}, title="t", base="a",
                            mode="version")
        text.encode("ascii")
        p = self._p("rt.toml")
        with open(p, "w") as f:
            f.write(text)
        r = runfile.read(p)
        self.assertEqual(r["command"], "compare")
        self.assertFalse(r["program_config"])
        self.assertEqual(r["base"], "a")
        self.assertEqual(r["options"]["path"], ["I:ZN"])
        self.assertEqual(runfile.option(r, "net"), None)
        # common settings at the top, the rest per netlist
        self.assertEqual(r["settings"]["layer_merge"],
                         dict((k, list(v)) for k, v in
                              cfg["layer_merge"].items()))
        self.assertEqual(r["datasets"][1]["settings"],
                         {"miller_factor": 1.5})
        self.assertEqual(r["datasets"][0]["settings"], {})
        # no file: "none"; relative paths: absolute
        self.assertTrue(runfile.is_none(r["datasets"][0]["pos"]))
        self.assertTrue(runfile.is_none(r["datasets"][0]["structure"]))
        self.assertEqual(r["datasets"][1]["structure"],
                         os.path.abspath("s.cap"))
        # the settings of a netlist as read by run: the same groups
        top, _ = _quiet(config.load, None, False,
                        [("x", r["settings"]),
                         ("y", r["datasets"][1]["settings"])])
        self.assertEqual(top["cap_groups"], cfg["cap_groups"])
        self.assertEqual(top["miller_factor"], 1.5)

    def test_errors(self):
        p = self._p("bad.toml")
        for text, msg in (
                ('command = "x"\n[[dataset]]\nnetlist = "a.sp"\n',
                 "command"),
                ('command = "analyze"\nfoo = 1\n[[dataset]]\n'
                 'netlist = "a.sp"\n', "foo"),
                ('command = "analyze"\n', "dataset")):
            with open(p, "w") as f:
                f.write(text)
            with self.assertRaises(RunFileError) as cm:
                runfile.read(p)
            self.assertIn(msg, str(cm.exception))
        # the run command needs a command (one netlist: not a comparison)
        with open(p, "w") as f:
            f.write('[[dataset]]\nnetlist = "%s"\n' % self.n["n1"])
        rc, log = _quiet(cli.main, ["run", p, "-o", self._p("ob")])
        self.assertNotEqual(rc, 0)
        self.assertIn("no command", log)

    # ------------------------------------------------------------ end to end
    def test_analyze_and_run(self):
        out, out2 = self._p("oa"), self._p("oa2")
        rc, log = _quiet(cli.main, ["analyze", self.n["n1"], "-c", self.cfg,
                                    "--path", "I:ZN", "-o", out])
        self.assertEqual(rc, 0, log)
        rf = os.path.join(out, "run.toml")
        r = runfile.read(rf)
        self.assertEqual(r["command"], "analyze")
        d = r["datasets"][0]
        self.assertEqual(d["netlist"], self.n["n1"])
        self.assertEqual(d["pos"], self._p("n1", "whatever.pos"))
        self.assertEqual(d["structure"], self._p("n1", "s.cap"))
        self.assertIn("cap_groups", r["settings"])
        self.assertEqual(r["options"]["path"], ["I:ZN"])
        rc, log = _quiet(cli.main, ["run", rf, "-o", out2])
        self.assertEqual(rc, 0, log)
        for f in ("summary.txt", "arcs.csv", "delay_by_class.csv"):
            with open(os.path.join(out, f)) as a, \
                    open(os.path.join(out2, f)) as b:
                self.assertEqual(a.read(), b.read(), f)

    def test_compare_structures_and_run(self):
        out, out2 = self._p("oc"), self._p("oc2")
        # n3 gets its own (smaller) structure: drop the a3 boxes
        cap3 = self._p("n3", "net3.cap")
        with open(cap3) as f:
            text = f.read()
        text2 = re.sub(r"\(setLayer 41\n[-0-9 .]+\)", "", text)
        self.assertLess(len(text2), len(text) - 1000)
        with open(cap3, "w") as f:
            f.write(text2)
        try:
            self._compare(out, out2)
        finally:
            with open(cap3, "w") as f:
                f.write(text)

    def _compare(self, out, out2):
        rc, log = _quiet(cli.main, ["compare", self.n["n1"], self.n["n2"],
                                    self.n["n3"], "-c", self.cfg, "-o", out])
        self.assertEqual(rc, 0, log)
        with open(os.path.join(out, "index.html")) as f:
            html = f.read()
        # n1 and n3 each with their structure, n2 (two .cap) none
        self.assertEqual(re.findall(r'"st":(-?\d+)', html),
                         ["0", "-1", "1"])
        files = re.findall(r'"file":"([^"]*\.cap)"', html)
        self.assertEqual([os.path.basename(x) for x in files],
                         ["s.cap", "net3.cap"])
        r = runfile.read(os.path.join(out, "run.toml"))
        self.assertEqual([runfile.is_none(d["structure"])
                          for d in r["datasets"]], [False, True, False])
        rc, log = _quiet(cli.main, ["run", os.path.join(out, "run.toml"),
                                    "-o", out2])
        self.assertEqual(rc, 0, log)
        with open(os.path.join(out, "summary.txt")) as a, \
                open(os.path.join(out2, "summary.txt")) as b:
            self.assertEqual(a.read(), b.read())

if __name__ == "__main__":
    unittest.main()
