"""Simulations with scaled R / C (analyze --sim): the simulation file,
.mt0 files, deck rewriting, the local runner (retry, time limit, cache),
an LSF runner against a stand-in bsub / bjobs / bkill, the Elmore side
and the page data.  The simulator is fakesim (netlist_viewer fakesim)."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import cli, simrun, synth  # noqa: E402
from netlist_viewer.simrun import SimError  # noqa: E402


def _quiet(fn, *a, **kw):
    err = io.StringIO()
    out = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        r = fn(*a, **kw)
    return r, err.getvalue()


def _write(path, text):
    with open(path, "w") as fh:
        fh.write(text)
    return path


# A stand-in LSF: bsub starts the job in the background (run limit: -W
# minutes x FAKELSF_SPM seconds), bjobs reads the states, bkill kills;
# with FAKELSF_HOLD the odd job ids stay pending until D/release exists.
FAKE_BSUB = r'''import os, subprocess, sys
D = os.environ["FAKELSF_DIR"]
args = sys.argv[1:]
opts = {}
i = 0
while i < len(args) and args[i].startswith("-"):
    opts[args[i]] = args[i + 1]
    i += 2
idf = os.path.join(D, "next_id")
n = int(open(idf).read()) if os.path.exists(idf) else 1000
open(idf, "w").write(str(n + 1))
jd = os.path.join(D, str(n))
os.makedirs(jd)
open(os.path.join(jd, "stat"), "w").write("PEND")
lim = float(opts.get("-W", "60")) * float(os.environ.get("FAKELSF_SPM", "60"))
open(os.path.join(D, "log"), "a").write(" ".join(sys.argv[1:]) + "\n")
subprocess.Popen([sys.executable, os.path.join(D, "runjob.py"), jd, str(lim),
                  opts.get("-o", os.devnull), opts.get("-e", os.devnull)] +
                 args[i:], start_new_session=True, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("Job <%d> is submitted to queue <%s>." % (n, opts.get("-q", "normal")))
'''
FAKE_RUNJOB = r'''import os, signal, subprocess, sys, time
jd, lim, out, err = sys.argv[1:5]
def st(s):
    open(os.path.join(jd, "stat.tmp"), "w").write(s)
    os.replace(os.path.join(jd, "stat.tmp"), os.path.join(jd, "stat"))
# FAKELSF_HOLD: odd job ids stay pending until D/release exists
D = os.path.dirname(jd)
if os.environ.get("FAKELSF_HOLD") and int(os.path.basename(jd)) % 2:
    while not os.path.exists(os.path.join(D, "release")):
        time.sleep(0.05)
st("RUN")
with open(out, "w") as fo, open(err, "w") as fe:
    p = subprocess.Popen(sys.argv[5:], stdout=fo, stderr=fe,
                         start_new_session=True)
    open(os.path.join(jd, "pid"), "w").write(str(p.pid))
    try:
        rc = p.wait(timeout=float(lim))
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        fe.write("TERM_RUNLIMIT: job killed after reaching LSF run time "
                 "limit.\n")
        st("EXIT")
        sys.exit(0)
st("DONE" if rc == 0 else "EXIT")
'''
FAKE_BJOBS = r'''import os, sys
D = os.environ["FAKELSF_DIR"]
for a in sys.argv[1:]:
    if a.startswith("-"):
        continue
    p = os.path.join(D, a, "stat")
    if os.path.exists(p):
        print("%s user %s short host - nlv Jan 1 00:00" % (a, open(p).read()))
    else:
        print("Job <%s> is not found" % a)
'''
FAKE_BKILL = r'''import os, signal, sys
D = os.environ["FAKELSF_DIR"]
for a in sys.argv[1:]:
    jd = os.path.join(D, a)
    open(os.path.join(D, "killed"), "a").write(a + "\n")
    try:
        os.killpg(int(open(os.path.join(jd, "pid")).read()), signal.SIGKILL)
    except (OSError, ValueError):
        pass
    open(os.path.join(jd, "stat"), "w").write("EXIT")
'''


def fake_lsf(d):
    """bsub / bjobs / bkill scripts in d; returns their paths."""
    os.makedirs(d)
    _write(os.path.join(d, "runjob.py"), FAKE_RUNJOB)
    out = {}
    for nm, text in (("bsub", FAKE_BSUB), ("bjobs", FAKE_BJOBS),
                     ("bkill", FAKE_BKILL)):
        p = _write(os.path.join(d, nm + ".py"), text)
        sh = _write(os.path.join(d, nm), "#!/bin/sh\nexec '%s' '%s' \"$@\"\n"
                    % (sys.executable, p))
        os.chmod(sh, 0o755)
        out[nm] = sh
    return out


class TestSimParts(unittest.TestCase):
    """The pieces without a simulation."""

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="nlv_simp_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def test_mt0(self):
        p = _write(os.path.join(self.d, "x.mt0"), (
            "$DATA1 SOURCE='HSPICE' VERSION='2020'\n"
            ".TITLE '* a deck'\n"
            " tpd_rise         tpd_fall         t_slew\n"
            " temper           alter#\n"
            "  1.2345e-11       failed           3.000e-12\n"
            "  25.0000          1.0000\n"))
        names, rows = simrun.parse_mt0(p)
        self.assertEqual(names, ["tpd_rise", "tpd_fall", "t_slew", "temper",
                                 "alter#"])
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["tpd_rise"], 1.2345e-11)
        self.assertIsNone(rows[0]["tpd_fall"])
        self.assertAlmostEqual(rows[0]["temper"], 25.0)

    def test_rewrite_deck(self):
        dd = os.path.join(self.d, "deck")
        os.makedirs(dd)
        net = _write(os.path.join(dd, "cell.sp"), "* net\n")
        text = ("* tb\n.include 'cell.sp'\n.inc \"models/m.lib\"\n"
                ".lib '/abs/p.lib' tt\n.option post\n")
        new, found = simrun.rewrite_deck(text, dd, net, "/w/x/cell.sp")
        self.assertTrue(found)
        self.assertIn(".include '/w/x/cell.sp'", new)
        self.assertIn(os.path.join(dd, "models", "m.lib"), new)
        self.assertIn(".lib '/abs/p.lib' tt", new)
        new, found = simrun.rewrite_deck("x @NETLIST@\n", dd, net, "/n.sp")
        self.assertTrue(found)
        self.assertEqual(new, "x /n.sp\n")
        _, found = simrun.rewrite_deck(".inc 'other.sp'\n", dd, net, "/n")
        self.assertFalse(found)

    def test_spec_errors(self):
        deck = _write(os.path.join(self.d, "tb.sp"), ".include 'c.sp'\n")
        good = ('[[deck]]\nfile = "tb.sp"\ncommands = "sim tb.sp"\n'
                'measures = ["a", "b"]\n')
        sp = simrun.read_spec(_write(os.path.join(self.d, "ok.toml"), good))
        self.assertEqual(sp["decks"][0]["file"], deck)
        self.assertEqual(sp["decks"][0]["mt0"], "tb.mt0")
        self.assertEqual([m["name"] for m in sp["measures"]], ["a", "b"])
        self.assertEqual(sp["factors"], [0.9, 1.1])
        for text, msg in (
                ("speed = 1\n" + good, "unknown key"),
                ("runner = 'pbs'\n" + good, "runner"),
                ("factors = [1.0, 1.1]\n" + good, "factors"),
                ("knobs = ['layers']\n" + good, "knobs"),
                ("x = 1\n", "no [sim] table"),
                ("jobs = 2\n", "no [[deck]]"),
                (good.replace("tb.sp\"\nc", "nofile.sp\"\nc"), "no such"),
                (good + '[[deck]]\nfile = "tb.sp"\ncommands = "s"\n'
                 'measures = ["c"]\n', "two decks named"),
                (good + '[[measure]]\nname = "zz"\n', "in no deck"),
                (good + '[[measure]]\nname = "a"\nunit = "parsec"\n',
                 "unit"),
                (good + '[[pair]]\nnets = ["I"]\n', "nets ="),
                (good + '[[pair]]\nnets = ["I", "ZN"]\nlayers = ["a"]\n',
                 "layers ="),
                (good + '[[pair]]\nnets = ["I", "ZN"]\nside = true\n',
                 "unknown key"),
                (good + '[[pair]]\nnets = ["I", "ZN"]\nsides = 1\n',
                 "sides ="),
                (good + '[[pair]]\nnets = ["(", "ZN"]\n', "regular"),
                (good + '[[pair]]\nnets = ["I", "ZN"]\n[[pair]]\n'
                 'nets = ["I", "ZN"]\n', "second pair")):
            p = _write(os.path.join(self.d, "bad.toml"), text)
            with self.assertRaises(SimError) as cm:
                simrun.read_spec(p)
            self.assertIn(msg, str(cm.exception), text)

    def test_pair_selection_and_netlists(self):
        """[[pair]]: the capacitors between the nets (layers by end),
        the factors of the sides, the capacitors added to ground (SPICE
        and DSPF), the errors."""
        from netlist_viewer import config
        from netlist_viewer.layers import Layers, ResClasses
        from netlist_viewer.netlist import read_netlist
        from netlist_viewer.scale import rewrite
        d = os.path.join(self.d, "pairs")
        _quiet(synth.make, d, 3, 0.25, "groups")
        cfg = config.load(os.path.join(d, "groups.toml"))
        for name, fmt in (("groups.spf", "spf"), ("groups.sp", "spice")):
            src = os.path.join(d, name)
            nl = read_netlist(src, cfg)
            layers = Layers([nl], cfg)
            rc = ResClasses(nl, layers)
            ctx = simrun.Ctx(nl, rc, layers, cfg, fmt)

            def knobs(pairs):
                return _quiet(simrun.make_knobs, {
                    "knobs": [], "nets": [], "pairs": pairs}, ctx)[0]
            pr = {"name": "p", "nets": ["I", "ZN"],
                  "layers": ["poly", "nsd|psd"], "sides": True}
            ks = knobs([pr])
            self.assertEqual([k.kind for k in ks], ["pc", "pa", "pb"])
            sel = ks[0].pair
            nn = nl.node_net
            ii, zz = nl.net_id["I"], nl.net_id["ZN"]
            self.assertGreater(len(sel.caps), 0)
            for j, k in enumerate(sel.caps):
                ends = set([nn[nl.c_a[k]], nn[nl.c_b[k]]])
                self.assertEqual(ends, set([ii, zz]))
                self.assertEqual(nn[sel.node_a[j]], ii)
                self.assertEqual(nn[sel.node_b[j]], zz)
            # every capacitor between I and ZN without the layers
            allp = knobs([dict(pr, layers=None)])[0].pair
            between = [k for k in range(len(nl.c_val)) if nl.c_b[k] >= 0
                       and set([nn[nl.c_a[k]], nn[nl.c_b[k]]]) ==
                       set([ii, zz])]
            self.assertEqual(sorted(allp.caps), between)
            self.assertLess(len(sel.caps), len(between))
            # the sides add capacitance only
            self.assertEqual(ks[1].factor_list([0.8, 1.25]), [1.2, 1.25])
            self.assertEqual(ks[0].factor_list([0.8, 1.25]), [0.8, 1.25])
            fr, fc = ks[0].factors(1.25, ctx)
            self.assertEqual(sorted(simrun.np.flatnonzero(fc != 1)),
                             sorted(sel.caps))
            fr, fc = ks[1].factors(1.25, ctx)
            self.assertTrue((fc == 1).all() and (fr == 1).all())
            ex = ks[1].extra(1.25, ctx)
            self.assertEqual(len(ex), len(sel.caps))
            out = os.path.join(d, "side_" + name)
            rewrite(src, out, nl, fr, fc, "test", fmt, extra=ex)
            nb = read_netlist(out, cfg)
            self.assertEqual(len(nb.c_val), len(nl.c_val) + len(ex))
            # the node capacitance grows on the I end only, by 0.25 C
            ca = simrun.np.bincount(nl.c_a, weights=nl.c_val,
                                    minlength=len(nl.node_names))
            for k, node, v in ex:
                nm = nl.node_names[node]
                self.assertEqual(nn[node], ii)
                self.assertAlmostEqual(v, 0.25 * nl.c_val[k], places=25)
                j = nb.node_id[nm]
                gnd = (nb.c_a == j) & (nb.c_b < 0)
                self.assertGreater(nb.c_val[gnd].sum(), 0)
            self.assertGreater(ca.sum(), 0)
            # DSPF: the *|NET total of I follows (by the ratio of the
            # capacitance of the net, as for scaled values)
            if fmt == "spf":
                mi = (nn[nl.c_a] == ii) | ((nl.c_b >= 0) & (nn[
                    simrun.np.maximum(nl.c_b, 0)] == ii))
                old = nl.c_val[mi].sum()
                self.assertAlmostEqual(
                    nb.spf_net_cap["I"] / nl.spf_net_cap["I"],
                    (old + sum(v for _, _, v in ex)) / old, places=5)
                self.assertAlmostEqual(nb.spf_net_cap["ZN"],
                                       nl.spf_net_cap["ZN"], places=21)
            # errors
            for bad, msg in (
                    (dict(pr, nets=["nope", "ZN"]), "matches no net"),
                    (dict(pr, layers=["nsd", "poly"]), "no capacitor"),
                    (dict(pr, nets=["I|ZN", "ZN"]), "in A and in B")):
                with self.assertRaises(SimError) as cm:
                    knobs([bad])
                self.assertIn(msg, str(cm.exception))
            # the same nets in A and B: the pair alone is fine
            self.assertEqual(len(knobs([dict(pr, nets=["I|ZN", "I|ZN"],
                                             sides=False)])), 1)

    def test_interp_slope(self):
        # linear in the factor: exact
        fs, vs = [0.8, 1.25], [10.0 - 0.2 * 3, 10.0 + 0.25 * 3]
        self.assertAlmostEqual(simrun._interp(fs, vs, 10.0, 1.1), 0.3)
        self.assertAlmostEqual(simrun._interp(fs, vs, 10.0, 0.5), -1.5)
        self.assertAlmostEqual(simrun.slope(
            [(f - 1, v) for f, v in zip(fs, vs)], 10.0), 3.0)
        self.assertEqual(simrun._interp(fs, [None, None], 10.0, 1.1), 0.0)


class TestSimRun(unittest.TestCase):
    """The demo of synth --kind sim, run by the local runner and by the
    stand-in LSF."""

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="nlv_sim_")
        cls.demo = os.path.join(cls.d, "demo")
        _quiet(synth.make, cls.demo, 3, 0.25, "sim")
        cls.net = os.path.join(cls.demo, "cell.sp")
        cls.cfg = os.path.join(cls.demo, "cell.toml")
        # a smaller set: one deck with two measures, atomic knobs, all,
        # groups; one factor (the base is the second point)
        with open(os.path.join(cls.demo, "sim.toml")) as fh:
            text = fh.read()
        cut = text.index('[[deck]]\nfile = "tb_fall.sp"')
        end = text.index("[[measure]]")
        text = text[:cut] + text[end:]
        text = text.replace('[[measure]]\nname = "tpd_zn_fall"\n'
                            'arcs = ["ZN:fall:XMN3:g"]\n', "")
        cls.small = text.replace("factors = [0.8, 1.25]", "factors = [1.2]")
        cls.spec_small = _write(os.path.join(cls.demo, "small.toml"),
                                cls.small)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def _analyze(self, sim, out, run="wait"):
        rc, log = _quiet(cli.main, ["analyze", self.net, "-c", self.cfg,
                                    "--sim", sim, "--sim-run", run,
                                    "-o", out])
        self.assertEqual(rc, 0, log)
        return log

    def _page(self, out):
        with open(os.path.join(out, "index.html")) as fh:
            html = fh.read()
        a = html.index('<script id="nlv-data" type="application/json">')
        a = html.index(">", a) + 1
        b = html.index("</script>", a)
        return json.loads(html[a:b])

    def test_local_full(self):
        """The demo as is: two decks (one fails once: retry), what-if
        file, page data, CSV, cache on the second run."""
        out = os.path.join(self.d, "out_full")
        log = self._analyze(os.path.join(self.demo, "sim.toml"), out)
        self.assertIn("0 failed", log)
        data = self._page(out)
        sim = data["sim"]
        self.assertEqual([m["name"] for m in sim["measures"]],
                         ["tpd_zn_rise", "tpd_a1_rise", "tpd_zn_fall"])
        self.assertEqual(sim["jobs"], {"done": 134})
        # the retry: the fall deck failed once in every point
        tb = [os.path.join(r, "sim.log") for r, _, fs in os.walk(
            os.path.join(self.demo, "nlv_sim")) if "sim.log" in fs and
            r.endswith("tb_fall")]
        self.assertEqual(len(tb), 67)
        kn = dict((k["id"], k) for k in sim["knobs"])
        atoms = [k for k in sim["knobs"] if k["atomic"]]
        self.assertTrue(any(k["kind"] == "r" for k in atoms))
        self.assertTrue(any(k["kind"] == "c" for k in atoms))
        # the devices alone (every R 0.001 ohm, no C): fakesim gives t0
        self.assertEqual(sim["device_r"], 0.001)
        for m, t0 in zip(sim["measures"], (8.0, 6.0, 7.0)):
            self.assertAlmostEqual(m["device"], t0, delta=1e-3)
        for mi, m in enumerate(sim["measures"]):
            self.assertIsNotNone(m["base"])
            self.assertGreater(m["base"], m["device"])
            # Elmore of all C = all R = T of the arcs (T = sum sR sC M)
            self.assertAlmostEqual(kn["all_c"]["elm"][mi], m["elmore"],
                                   places=9)
            self.assertAlmostEqual(kn["all_r"]["elm"][mi], m["elmore"],
                                   places=9)
            # a group simulated as a whole = the sum of its parts (fakesim
            # is linear in a common C factor: to 1 %)
            for kid in ("all_c", "cm:a", "g:up", "rm:a"):
                k = kn[kid]
                tot = sum(w * sim["knobs"][i]["slope"][mi]
                          for i, w in k["parts"])
                self.assertAlmostEqual(tot / k["slope"][mi], 1.0, delta=0.02,
                                       msg="%s %s" % (kid, m["name"]))
                # Elmore: exactly
                te = sum(w * sim["knobs"][i]["elm"][mi]
                         for i, w in k["parts"])
                self.assertAlmostEqual(te, k["elm"][mi], places=9)
        # the what-if file: simulated as a whole vs the sum of the parts
        v = sim["verify"][0]
        self.assertEqual(v["name"], "whatif_up.yaml")
        for mi in range(3):
            self.assertAlmostEqual(v["sim"][mi] / v["v"][mi], 1.0,
                                   delta=0.05)
            self.assertGreater(v["elm"][mi], 0)
        for f in ("sim_knobs.csv", "sim_verify.csv", "sim_jobs.csv",
                  "sim_measures.csv"):
            self.assertTrue(os.path.isfile(os.path.join(out, f)), f)
        with open(os.path.join(out, "sim_measures.csv")) as fh:
            row = fh.read().splitlines()[1].split(",")
        self.assertEqual(row[:3], ["tpd_zn_rise", "tb_rise", "ps"])
        self.assertAlmostEqual(float(row[3]) - float(row[4]), float(row[5]),
                               places=4)
        with open(os.path.join(out, "summary.txt")) as fh:
            txt = fh.read()
        self.assertIn("SIMULATION (sim.toml, local)", txt)
        self.assertIn("device only 8.0000", txt)
        with open(os.path.join(out, "run.toml")) as fh:
            self.assertIn('sim = "%s"' % os.path.join(self.demo, "sim.toml"),
                          fh.read())
        # the scaled netlists are removed (keep_netlists = false)
        left = [f for r, _, fs in os.walk(os.path.join(
            self.demo, "nlv_sim")) for f in fs if f == "cell.sp"]
        self.assertEqual(left, [])
        # again: every result from the job folders
        out2 = os.path.join(self.d, "out_full2")
        log = self._analyze(os.path.join(self.demo, "sim.toml"), out2)
        self.assertIn("134 jobs, 134 with results", log)
        self.assertEqual(self._page(out2)["sim"]["knobs"], sim["knobs"])

    def test_time_limit_and_plan(self):
        """A job past the time limit is killed, retried, failed; plan
        writes the folders and runs nothing."""
        d = os.path.join(self.d, "slow")
        shutil.copytree(self.demo, d, ignore=shutil.ignore_patterns(
            "nlv_sim"))
        with open(os.path.join(d, "tb_rise.sp")) as fh:
            deck = fh.read()
        _write(os.path.join(d, "tb_rise.sp"), deck.replace(
            ".end", ".option fakesim_sleep=20\n.end"))
        text = self.small.replace("time_limit = 2 ", "time_limit = 0.02 ")
        text = text.replace("retries = 2", "retries = 1")
        text = text.replace('knobs = ["r_layers", "c_pairs", "groups", '
                            '"all"]', 'knobs = ["all"]')
        text = text.replace('verify = ["whatif_up.yaml"]', "")
        spec = _write(os.path.join(d, "slow.toml"), text)
        net = os.path.join(d, "cell.sp")
        out = os.path.join(self.d, "out_slow")
        t0 = time.time()
        rc, log = _quiet(cli.main, ["analyze", net, "-c", self.cfg, "--sim",
                                    spec, "-o", out])
        self.assertEqual(rc, 0, log)
        self.assertLess(time.time() - t0, 19)
        sim = self._page(out)["sim"]
        self.assertEqual(sim["jobs"], {"failed": 4})
        self.assertIn("time limit", sim["failed"][0]["error"])
        self.assertIn("after 2 tries", log)
        self.assertIsNone(sim["measures"][0]["base"])
        # plan: folders, nothing run
        _write(os.path.join(d, "tb_rise.sp"), deck)
        out = os.path.join(self.d, "out_plan")
        rc, log = _quiet(cli.main, ["analyze", net, "-c", self.cfg, "--sim",
                                    spec, "--sim-run", "plan", "-o", out])
        self.assertEqual(rc, 0, log)
        self.assertEqual(self._page(out)["sim"]["jobs"], {"planned": 4})
        jd = os.path.join(d, "nlv_sim", "cell", "base", "tb_rise")
        for f in ("tb_rise.sp", "run.sh", "wrap.sh", "key"):
            self.assertTrue(os.path.isfile(os.path.join(jd, f)), f)
        with open(os.path.join(jd, "tb_rise.sp")) as fh:
            self.assertIn(".include '%s'" % net, fh.read())
        self.assertFalse(os.path.isfile(os.path.join(jd, "status")))

    def test_lsf(self):
        """bsub with queue, time limit, job name; submit and return, then
        collect the finished jobs and wait for the rest; a run limit
        reached: EXIT, retried, failed."""
        d = os.path.join(self.d, "lsf")
        shutil.copytree(self.demo, d, ignore=shutil.ignore_patterns(
            "nlv_sim"))
        lsf = fake_lsf(os.path.join(self.d, "fakelsf"))
        os.environ["FAKELSF_DIR"] = os.path.join(self.d, "fakelsf")
        os.environ["FAKELSF_SPM"] = "60"
        os.environ["FAKELSF_HOLD"] = "1"
        try:
            text = self.small.replace('runner = "local"', (
                'runner = "lsf"\nqueue = "short"\npoll = 0.2\nbsub = "%s"\n'
                'bjobs = "%s"\nbkill = "%s"\nbsub_options = "-R rusage"' % (
                    lsf["bsub"], lsf["bjobs"], lsf["bkill"])))
            text = text.replace('knobs = ["r_layers", "c_pairs", "groups", '
                                '"all"]', 'knobs = ["all", "groups"]')
            spec = _write(os.path.join(d, "lsf.toml"), text)
            net = os.path.join(d, "cell.sp")
            out = os.path.join(self.d, "out_lsf1")
            rc, log = _quiet(cli.main, ["analyze", net, "-c", self.cfg,
                                        "--sim", spec, "--sim-run", "submit",
                                        "-o", out])
            self.assertEqual(rc, 0, log)
            sim = self._page(out)["sim"]
            n = sum(sim["jobs"].values())
            self.assertEqual(sim["jobs"], {"queued": n})
            with open(os.path.join(self.d, "fakelsf", "log")) as fh:
                sub = fh.read().splitlines()
            self.assertEqual(len(sub), n)
            self.assertTrue(sub[0].startswith("-q short -W 2 -J nlv_"),
                            sub[0])
            self.assertIn("-R rusage /bin/sh ", sub[0])
            # wait: the finished ones (even ids) collected, the pending
            # ones (odd ids, released a second later) adopted
            work = os.path.join(d, "nlv_sim")

            def nstat():
                return sum("status" in fs for _, _, fs in os.walk(work))
            t0 = time.time()
            while nstat() < (n + 1) // 2 and time.time() - t0 < 60:
                time.sleep(0.1)
            self.assertEqual(nstat(), (n + 1) // 2)
            import threading
            threading.Timer(1.0, _write, (os.path.join(
                self.d, "fakelsf", "release"), "")).start()
            out = os.path.join(self.d, "out_lsf2")
            rc, log = _quiet(cli.main, ["analyze", net, "-c", self.cfg,
                                        "--sim", spec, "-o", out])
            self.assertEqual(rc, 0, log)
            sim2 = self._page(out)["sim"]
            self.assertEqual(sim2["jobs"], {"collected": (n + 1) // 2,
                                            "done": n // 2}, log)
            self.assertIn("%d jobs of an earlier run still queued" % (
                n // 2), log)
            os.environ.pop("FAKELSF_HOLD")
            with open(os.path.join(self.d, "fakelsf", "log")) as fh:
                self.assertEqual(len(fh.read().splitlines()), n,
                                 "nothing submitted twice")
            # the same values as the local runner
            loc = os.path.join(self.d, "loc")
            shutil.copytree(d, loc, ignore=shutil.ignore_patterns(
                "nlv_sim"))
            _write(os.path.join(loc, "lsf.toml"), text.replace(
                'runner = "lsf"', 'runner = "local"'))
            out = os.path.join(self.d, "out_loc")
            rc, log = _quiet(cli.main, [
                "analyze", os.path.join(loc, "cell.sp"), "-c", self.cfg,
                "--sim", os.path.join(loc, "lsf.toml"), "-o", out])
            self.assertEqual(rc, 0, log)
            sim3 = self._page(out)["sim"]
            for a, b in zip(sim2["knobs"], sim3["knobs"]):
                self.assertEqual(a["v"], b["v"])
            # run limit: -W 1 = 0.5 s here; fakesim sleeps 20 s
            os.environ["FAKELSF_SPM"] = "0.5"
            with open(os.path.join(d, "tb_rise.sp")) as fh:
                deck = fh.read()
            _write(os.path.join(d, "tb_rise.sp"), deck.replace(
                ".end", ".option fakesim_sleep=20\n.end"))
            t = text.replace("time_limit = 2 ", "time_limit = 1 ")
            t = t.replace("retries = 2", "retries = 1")
            t = t.replace('knobs = ["all", "groups"]', 'knobs = ["all"]')
            t = t.replace('verify = ["whatif_up.yaml"]', "")
            spec = _write(os.path.join(d, "lsf.toml"), t)
            out = os.path.join(self.d, "out_lsf3")
            t0 = time.time()
            rc, log = _quiet(cli.main, ["analyze", net, "-c", self.cfg,
                                        "--sim", spec, "-o", out])
            self.assertEqual(rc, 0, log)
            self.assertLess(time.time() - t0, 19)
            sim = self._page(out)["sim"]
            self.assertEqual(sim["jobs"], {"failed": 4})
            self.assertIn("LSF EXIT", sim["failed"][0]["error"])
            self.assertIn("TERM_RUNLIMIT", sim["failed"][0]["error"])
        finally:
            for k in ("FAKELSF_DIR", "FAKELSF_SPM", "FAKELSF_HOLD"):
                os.environ.pop(k, None)

    def test_pair_knob(self):
        """The demo's net pair: one measure from the input port I over
        the ZN net; the Elmore change split by the arcs; the sides add
        up to the pair without the Miller effect (fakesim mf=1) and to
        half of it with it (mf=2)."""
        out = os.path.join(self.d, "out_pair")
        log = self._analyze(os.path.join(self.demo, "sim_pair.toml"), out)
        self.assertIn("pair I-ZN gate: 2 capacitors", log)
        sim = self._page(out)["sim"]
        self.assertEqual(sim["jobs"], {"done": 8})
        p = sim["pairs"][0]
        self.assertEqual((p["n"], p["a"], p["b"]), (2, ["I"], ["ZN"]))
        by = dict((k["id"], k) for k in sim["knobs"])
        kc, ka, kb = [by[p["knobs"][x]] for x in ("pc", "pa", "pb")]
        self.assertEqual(ka["f"], [1.2, 1.25])
        for mi in range(2):
            # Elmore (miller_factor 1): pair = I side + ZN side, each side
            # only in the arc of its net
            self.assertAlmostEqual(kc["elm"][mi], ka["elm"][mi] +
                                   kb["elm"][mi], places=12)
            self.assertAlmostEqual(sum(kc["ea"][mi]), kc["elm"][mi],
                                   places=12)
            self.assertEqual(ka["ea"][mi][1], 0)
            self.assertEqual(kb["ea"][mi][0], 0)
            self.assertGreater(ka["ea"][mi][0], 0)
            self.assertGreater(kb["ea"][mi][1], 0)
            # simulated: the sides tell the nets apart
            self.assertGreater(ka["slope"][mi], 0)
            self.assertGreater(kb["slope"][mi], 0)
        sides = [ka["slope"][mi] + kb["slope"][mi] for mi in range(2)]
        self.assertAlmostEqual(kc["slope"][1] / sides[1], 1.0, delta=0.01)
        self.assertAlmostEqual(kc["slope"][0] / sides[0], 2.0, delta=0.05)
        with io.open(os.path.join(out, "sim_pairs.csv")) as fh:
            rows = fh.read()
        self.assertIn("pair - sum of the sides", rows)
        # Elmore (miller_factor 1): the interaction is exactly 0
        for line in rows.splitlines():
            if "pair - sum" in line:
                self.assertEqual(line.split(",")[4], "0")
        self.assertIn("I:in:XMP0:g", rows)
        with io.open(os.path.join(out, "summary.txt")) as fh:
            self.assertIn("pair I-ZN gate: 2 capacitors", fh.read())
        self._pair_page(out, kc, ka, kb)

    def _pair_page(self, out, kc, ka, kb):
        """The Net pairs card in a browser (when node and playwright
        are there): the rows of the page = the slopes of Python."""
        import subprocess
        try:
            subprocess.run(["node", "-e", "require('playwright')"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, cwd=self.d)
        except (OSError, subprocess.CalledProcessError):
            return
        js = os.path.join(self.d, "pair.js")
        _write(js, r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage();
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  await p.click('#tabs button[data-tab=tsim]');
  const r = {rows: await p.evaluate(() => window.NLV_TEST.simPairs(0)),
             card: await p.isVisible('#sm-pair-card'),
             text: await p.textContent('#sm-pair'), errs: errs};
  console.log(JSON.stringify(r));
  await b.close();
})();
''')
        r = subprocess.run(["node", js, os.path.join(out, "index.html")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        self.assertTrue(res["card"])
        self.assertIn("I-ZN gate", res["text"])
        rows = res["rows"]
        self.assertEqual([x[1] for x in rows],
                         ["pc", "pa", "pb", "sum", "int"])
        sim = [0.1 * k["slope"][0] for k in (kc, ka, kb)]
        elm = [0.1 * k["elm"][0] for k in (kc, ka, kb)]
        for i in range(3):
            self.assertAlmostEqual(rows[i][2], sim[i], places=9)
            self.assertAlmostEqual(rows[i][3], elm[i], places=9)
        self.assertAlmostEqual(rows[4][2], sim[0] - sim[1] - sim[2],
                               places=9)
        self.assertEqual(rows[4][3], 0)
        self.assertAlmostEqual(sum(rows[0][4]), elm[0], places=9)

    def test_page_js(self):
        """The Simulation tab and the What-if card in a browser (when
        node and playwright are there)."""
        import subprocess
        try:
            subprocess.run(["node", "-e", "require('playwright')"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, cwd=self.d)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("node with playwright not found")
        out = os.path.join(self.d, "out_page")
        self._analyze(self.spec_small, out)
        data = self._page(out)["sim"]
        js = os.path.join(self.d, "page.js")
        _write(js, r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage();
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  await p.click('#tabs button[data-tab=tsim]');
  const r = await p.evaluate(() => {
    const T = window.NLV_TEST, o = {};
    ['r', 'cl', 'cc', 'cg', 'cp', 'cgrp', 'atom', 'direct'].forEach(v => {
      o[v] = T.simRows(v, 0).map(x => [x.label, x.sim, x.elm, x.sum]); });
    return o;
  });
  await p.click('#tabs button[data-tab=twhat]');
  await p.fill('#w-call', '20');
  await p.dispatchEvent('#w-call', 'input');
  r.wi = await p.evaluate(() => window.NLV_TEST.simWhatif());
  await p.selectOption('#dmode', 'sim');
  r.sensHidden = !(await p.isVisible('#tab-sens-btn'));
  r.errs = errs;
  console.log(JSON.stringify(r));
  await b.close();
})();
''')
        env = dict(os.environ)
        r = subprocess.run(["node", js, os.path.join(out, "index.html")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, cwd=self.d, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        self.assertTrue(res["sensHidden"])
        kn = data["knobs"]
        atoms = [k for k in kn if k["atomic"]]
        # every view adds up to the same totals: R views = sum of the R
        # knobs, C views = sum of the C knobs (weights 1 or 2 x 0.5)
        sr = sum(k["slope"][0] for k in atoms if k["kind"] == "r") * 0.1
        scs = sum(k["slope"][0] for k in atoms if k["kind"] == "c") * 0.1
        for v, tot in (("r", sr), ("cl", scs), ("cp", scs), ("cgrp", scs)):
            self.assertAlmostEqual(sum(x[1] for x in res[v]), tot, places=9,
                                   msg=v)
        self.assertAlmostEqual(sum(x[1] for x in res["cc"] + res["cg"]),
                               scs, places=9)
        # the merged layer a: R of a1, a2, a3 (and VIA? no: own classes)
        ra = [x for x in res["r"] if x[0] == "a"][0]
        self.assertAlmostEqual(ra[1], 0.1 * sum(
            k["slope"][0] for k in atoms if k["kind"] == "r" and
            k["name"] in ("a1", "a2", "a3")), places=9)
        # direct: the sum of the parts as in Python
        for row in res["direct"]:
            k = [x for x in kn if x["label"] == row[0]][0]
            if k["parts"]:
                self.assertAlmostEqual(row[3], 0.1 * sum(
                    w * kn[i]["slope"][0] for i, w in k["parts"]), places=9)
        # What-if all C +20%: the knob simulated at 1.2 (all C) = the sum
        # of the atomic C knobs at 1.2 to 2 %; Elmore = 0.2 T exactly
        allc = [x for x in kn if x["id"] == "all_c"][0]
        wi = res["wi"][0]
        meas = data["measures"][0]
        self.assertAlmostEqual(wi["dv"] / (allc["v"][0][0] - meas["base"]),
                               1.0, delta=0.02)
        self.assertAlmostEqual(wi["de"], 0.2 * meas["elmore"], places=9)
        self.assertEqual(wi["extr"], 0)


def _page_data(out):
    with open(os.path.join(out, "index.html")) as fh:
        html = fh.read()
    a = html.index('<script id="nlv-data" type="application/json">')
    a = html.index(">", a) + 1
    return json.loads(html[a:html.index("</script>", a)])


class TestSimTwoNetlists(unittest.TestCase):
    """One settings file with the [sim] table for two netlists (synth
    --kind sim, ab/): decks picked by their .include, decks and measures
    of the same name, work folders, --sim none; the template and the
    example of docs/ (run with csh and a stand-in hspice)."""

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="nlv_simab_")
        demo = os.path.join(cls.d, "demo")
        _quiet(synth.make, demo, 3, 0.25, "sim")
        cls.ab = os.path.join(demo, "ab")
        cls.toml = os.path.join(cls.ab, "invd1.toml")
        with open(cls.toml) as fh:
            text = fh.read()
        text = text.replace("factors = [0.9, 1.1]", "factors = [1.2]")
        text = text.replace('knobs = ["r_layers", "c_pairs", "groups", '
                            '"all"]', 'knobs = ["all"]')
        _write(cls.toml, text)
        cls.na = os.path.join(cls.ab, "A", "invd1.sp")
        cls.nb = os.path.join(cls.ab, "B", "invd1.sp")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def _run(self, *argv):
        rc, log = _quiet(cli.main, list(argv))
        self.assertEqual(rc, 0, log)
        return log

    def test_two_netlists_one_file(self):
        oa = os.path.join(self.d, "outA")
        ob = os.path.join(self.d, "outB")
        log = self._run("analyze", self.na, "-c", self.toml, "-o", oa)
        self.assertIn("sim: the [sim] table of", log)
        self.assertIn("2 of 4 decks are for other netlists", log)
        self._run("analyze", self.nb, "-c", self.toml, "-o", ob)
        sa, sb = _page_data(oa)["sim"], _page_data(ob)["sim"]
        for s in (sa, sb):
            self.assertEqual(s["jobs"], {"done": 8})
            self.assertEqual([m["name"] for m in s["measures"]],
                             ["rise:tpd", "fall:tpd"])
            # pmos / nmos: the gate of that transistor; the ZN port
            self.assertEqual([[a["sink"] for a in m["arcs"]]
                              for m in s["measures"]],
                             [["XMP0:g", "port:ZN"],
                              ["XMN0:g", "port:ZN"]])
        # B: every capacitor x 1.2, so its Elmore delay too
        for ma, mb in zip(sa["measures"], sb["measures"]):
            self.assertAlmostEqual(mb["elmore"] / ma["elmore"], 1.2,
                                   places=6)
            self.assertGreater(mb["base"], ma["base"])
        # one work folder per netlist, the same name in another folder
        work = os.path.join(self.ab, "nlv_sim")
        names = sorted(os.listdir(work))
        self.assertEqual(len(names), 2)
        self.assertEqual(names[0], "invd1")
        self.assertTrue(names[1].startswith("invd1_"))
        with open(os.path.join(work, names[0], simrun.OWNER)) as fh:
            self.assertEqual(fh.read().strip(), os.path.abspath(self.na))
        jd = os.path.join(work, "invd1", "base")
        self.assertEqual(sorted(os.listdir(jd)), ["fall", "rise"])
        self.assertTrue(os.path.isfile(os.path.join(jd, "rise",
                                                    "invd1.mt0")))
        # again: every job from the cache; the run file repeats it
        log = self._run("analyze", self.na, "-c", self.toml, "-o", oa)
        self.assertIn("8 cached", log)
        log = self._run("run", os.path.join(oa, "run.toml"), "-o",
                        os.path.join(self.d, "outA2"))
        self.assertIn("8 cached", log)
        # --sim none: no simulations
        on = os.path.join(self.d, "outN")
        log = self._run("analyze", self.na, "-c", self.toml, "--sim",
                        "none", "-o", on)
        self.assertNotIn("sim:", log)
        self.assertIsNone(_page_data(on).get("sim"))
        # --sim FILE without -c: the file is the settings file too
        log = self._run("analyze", self.na, "--sim", self.toml, "-o",
                        os.path.join(self.d, "outS"))
        self.assertIn("settings: the file of --sim", log)
        self.assertIn("layer_merge", log)
        self.assertIn("8 cached", log)
        self._several(sa, sb)

    def _several(self, sa, sb):
        """diff and compare: every netlist simulated with its own decks,
        the jobs of all together, those of the analyze runs above from
        the cache; the run file repeats it; a comparison file with its
        own [sim] table; a netlist without a deck left out."""
        oc = os.path.join(self.d, "outAB")
        log = self._run("compare", self.na, self.nb, "-c", self.toml,
                        "--name", "A,B", "--base", "B", "--no-3d", "-o", oc)
        self.assertIn("sim: the [sim] table of", log)
        self.assertIn("sim: 16 jobs of 2 netlists", log)
        self.assertIn("sim A: 8 cached", log)
        self.assertIn("sim B: 8 cached", log)
        pd = _page_data(oc)
        self.assertIsNone(pd.get("sim"))
        sims = pd["sims"]
        self.assertEqual([(s["ds"], s["label"]) for s in sims],
                         [(0, "A"), (1, "B")])
        for s, ref in zip(sims, (sa, sb)):
            self.assertEqual([m["base"] for m in s["measures"]],
                             [m["base"] for m in ref["measures"]])
        for f in ("A_sim_knobs.csv", "B_sim_knobs.csv", "A_sim_jobs.csv",
                  "sim_compare.csv"):
            self.assertTrue(os.path.isfile(os.path.join(oc, f)), f)
        self.assertFalse(os.path.isfile(os.path.join(oc, "sim_knobs.csv")))
        with open(os.path.join(oc, "sim_compare.csv")) as fh:
            rows = fh.read().splitlines()
        self.assertEqual(rows[0], "measure,knob,atomic,A_sim,A_elmore,"
                         "B_sim,B_elmore,A_sim_minus_B")
        mrow = [r.split(",") for r in rows if r.startswith(
            "rise:tpd,(measured),")][0]
        ba, bb = sa["measures"][0]["base"], sb["measures"][0]["base"]
        self.assertAlmostEqual(float(mrow[3]), ba, places=4)
        self.assertAlmostEqual(float(mrow[5]), bb, places=4)
        self.assertAlmostEqual(float(mrow[7]), ba - bb, places=4)
        self.assertTrue(any(r.startswith("fall:tpd,all C,0,") for r in rows))
        with open(os.path.join(oc, "summary.txt")) as fh:
            text = fh.read()
        self.assertIn("SIMULATION OF A", text)
        self.assertIn("SIMULATION OF B", text)
        self.assertIn("SIMULATIONS SIDE BY SIDE (base B", text)
        self._several_page(oc, sims)
        # the run file: the same simulations, from the cache
        log = self._run("run", os.path.join(oc, "run.toml"), "-o",
                        os.path.join(self.d, "outAB2"))
        self.assertIn("sim: 16 jobs of 2 netlists", log)
        self.assertIn("sim B: 8 cached", log)
        # --sim none: Elmore only
        log = self._run("compare", self.na, self.nb, "-c", self.toml,
                        "--name", "A,B", "--no-3d", "--sim", "none", "-o",
                        os.path.join(self.d, "outABn"))
        self.assertNotIn("sim:", log)
        # diff: A and B, the differences against A
        od = os.path.join(self.d, "outD")
        log = self._run("diff", self.na, self.nb, "-c", self.toml, "-o", od)
        self.assertIn("sim A: 8 cached", log)
        self.assertIn("sim B: 8 cached", log)
        self.assertEqual([(s["ds"], s["label"]) for s in
                          _page_data(od)["sims"]], [(0, "A"), (1, "B")])
        with open(os.path.join(od, "sim_compare.csv")) as fh:
            self.assertIn("B_sim_minus_A", fh.readline())
        # a comparison file with its own [sim] table (the decks of A
        # only): B is left out
        with open(self.toml) as fh:
            text = fh.read()
        sim = text[text.index("\n[sim]\n"):]
        a = sim.index("\n[[sim.measure]]")
        sim, tail = sim[:a], sim[a:]
        sim = "\n[[sim.deck]]\n".join(
            x for x in sim.split("\n[[sim.deck]]\n")
            if "B/rise" not in x and "B/fall" not in x) + tail
        self.assertNotIn("B/rise", sim)
        self.assertIn("A/fall", sim)
        cmpf = os.path.join(self.ab, "cmp.toml")
        _write(cmpf, 'title = "A and B"\nconfig = "invd1.toml"\n\n'
               '[[dataset]]\nname = "A"\nnetlist = "A/invd1.sp"\n\n'
               '[[dataset]]\nname = "B"\nnetlist = "B/invd1.sp"\n' + sim)
        oc3 = os.path.join(self.d, "outAB3")
        log = self._run("compare", cmpf, "--no-3d", "-o", oc3)
        self.assertIn("sim: the [sim] table of %s" % cmpf, log)
        self.assertIn("sim B: no deck includes", log)
        self.assertIn("sim A: 8 cached", log)
        sims = _page_data(oc3)["sims"]
        self.assertEqual([(s["ds"], s["label"]) for s in sims], [(0, "A")])
        self.assertTrue(os.path.isfile(os.path.join(oc3,
                                                    "A_sim_knobs.csv")))
        self.assertFalse(os.path.isfile(os.path.join(oc3,
                                                     "sim_compare.csv")))

    def _several_page(self, out, sims):
        """The Simulation tab of a comparison in a browser (when node and
        playwright are there): the Netlist selector, the netlists side by
        side, the What-if card of each dataset."""
        import subprocess
        try:
            subprocess.run(["node", "-e", "require('playwright')"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, cwd=self.d)
        except (OSError, subprocess.CalledProcessError):
            return
        js = os.path.join(self.d, "several.js")
        _write(js, r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage();
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  await p.click('#tabs button[data-tab=tsim]');
  const T = 'window.NLV_TEST.simCompare("direct", "fall:tpd", ';
  const r = {sel: await p.isVisible('#sm-ds'),
             opts: await p.$$eval('#sm-ds option',
                                  o => o.map(x => x.textContent)),
             card: await p.isVisible('#sm-cmp-card'),
             title: await p.textContent('#sm-title')};
  r.cmp = await p.evaluate(T + 'false)');
  r.pct = await p.evaluate(T + 'true)');
  r.shown = await p.evaluate(() => window.NLV_TEST.simSelect(0));
  r.title2 = await p.textContent('#sm-title');
  await p.click('#tabs button[data-tab=twhat]');
  await p.fill('#w-call', '20');
  await p.dispatchEvent('#w-call', 'input');
  r.wiA = await p.evaluate(() => window.NLV_TEST.simWhatif());
  await p.selectOption('#w-ds', '1');
  await p.fill('#w-call', '20');
  await p.dispatchEvent('#w-call', 'input');
  r.wiB = await p.evaluate(() => window.NLV_TEST.simWhatif());
  r.errs = errs;
  console.log(JSON.stringify(r));
  await b.close();
})();
''')
        r = subprocess.run(["node", js, os.path.join(out, "index.html")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        self.assertTrue(res["sel"])
        self.assertEqual(res["opts"], ["A", "B (base)"])
        self.assertTrue(res["card"])
        # at first the base (B); then A
        self.assertIn("of B for +10%", res["title"])
        self.assertEqual(res["shown"], "A")
        self.assertIn("of A for +10%", res["title2"])
        cmp = res["cmp"]
        self.assertEqual(cmp["netlists"], ["A", "B"])
        self.assertEqual(cmp["base"], 1)
        mi = 1
        for i, s in enumerate(sims):
            self.assertAlmostEqual(cmp["measured"][i],
                                   s["measures"][mi]["base"], places=9)
            allc = [k for k in s["knobs"] if k["kind"] == "all_c"][0]
            self.assertAlmostEqual(cmp["allC"][i], 0.1 * allc["slope"][mi],
                                   places=9)
            self.assertAlmostEqual(res["pct"]["allC"][i], 100 * 0.1 *
                                   allc["slope"][mi] /
                                   s["measures"][mi]["base"], places=6)
            row = [x for x in cmp["rows"] if x[0] == "all C"][0]
            self.assertAlmostEqual(row[1][i], 0.1 * allc["slope"][mi],
                                   places=9)
        # What-if all C +20% of A, then of B: each with its own
        # simulation (the knob simulated at 1.2: the measured change)
        for key, s in (("wiA", sims[0]), ("wiB", sims[1])):
            allc = [k for k in s["knobs"] if k["kind"] == "all_c"][0]
            for w, m, v in zip(res[key], s["measures"], allc["v"]):
                self.assertAlmostEqual(w["base"], m["base"], places=9)

    def test_deck_per_netlist(self):
        """One deck per netlist, measures named <deck>:<measure> in the
        [[measure]] tables (each netlist has the plain name, so both
        match side by side); % in a deck name is refused."""
        with open(self.toml) as fh:
            text = fh.read()
        cmds = simrun.read_spec(self.toml, self.na)["decks"][0]["commands"]
        sim = '\n[sim]\nfactors = [1.2]\nknobs = ["all"]\n'
        for nm, d in (("A_M0_ori", "A"), ("A_M0_m30", "B")):
            sim += ("\n[[sim.deck]]\nname = \"%s\"\nfile = \"%s/rise/invd1.sp"
                    "\"\ncommands = '''\n%s\n'''\nmeasures = [\"tpd\"]\n" % (
                        nm, d, cmds.strip()))
        for nm in ("A_M0_ori", "A_M0_m30"):
            sim += ('\n[[sim.measure]]\nname = "%s:tpd"\narcs = ["I:in:pmos",'
                    ' "ZN:rise:port:ZN"]\n' % nm)
        p = _write(os.path.join(self.ab, "per_netlist.toml"),
                   text[:text.index("\n[sim]\n")] + sim)
        for nl, deck in ((self.na, "A_M0_ori"), (self.nb, "A_M0_m30")):
            sp = simrun.read_spec(p, nl, lambda m: None)
            self.assertEqual([d["name"] for d in sp["decks"]], [deck])
            self.assertEqual([(m["name"], m["deck"], m["arcs"]) for m in
                              sp["measures"]],
                             [("tpd", deck, ["I:in:pmos",
                                             "ZN:rise:port:ZN"])])
        with open(p) as fh:
            text = fh.read()
        p = _write(os.path.join(self.ab, "pct.toml"), text.replace(
            "A_M0_m30", "A_M0_-30%"))
        with self.assertRaises(SimError) as cm:
            simrun.read_spec(p, self.nb)
        self.assertIn("letters, digits", str(cm.exception))

    def test_compare_views(self):
        """A comparison page with R knobs: the Compare tab takes the
        simulated delay (elasticities and What-if from the simulations),
        the 3D view colours by the difference to another netlist, and two
        linked 3D views side by side (when node and playwright are
        there)."""
        import subprocess
        try:
            subprocess.run(["node", "-e", "require('playwright')"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, cwd=self.d)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("node with playwright not found")
        with open(self.toml) as fh:
            text = fh.read()
        text = text.replace('knobs = ["all"]', 'knobs = ["r_layers", "all"]')
        text = text.replace('work = "nlv_sim"', 'work = "nlv_sim_r"')
        self.assertIn("nlv_sim_r", text)
        tr = _write(os.path.join(self.ab, "invd1_r.toml"), text)
        out = os.path.join(self.d, "outCV")
        self._run("compare", self.na, self.nb, "-c", tr, "--name", "A,B",
                  "-o", out)
        sims = _page_data(out)["sims"]
        js = os.path.join(self.d, "views.js")
        _write(js, r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({viewport: {width: 1400, height: 900}});
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  const r = {};
  await p.click('#tabs button[data-tab=tcmp]');
  r.src = await p.$$eval('#cm-src option',
                         o => o.filter(x => x.selected).map(x => x.value));
  r.sim = await p.evaluate(() => window.NLV_TEST.cmpSim('rise:tpd', 'r',
    {r: {CO: 1.2}, to: 0}));
  const sel = (f, id, v) => f.evaluate(([id, v]) => {
    const e = document.getElementById(id); e.value = v;
    e.dispatchEvent(new Event('change')); }, [id, v]);
  // minus the device delay: the same changes, other values
  const dev = on => p.evaluate(on => {
    const e = document.getElementById('dev-ex'); e.checked = on;
    e.dispatchEvent(new Event('change')); }, on);
  r.devVis = await p.evaluate(
    () => getComputedStyle(document.getElementById('dev-l')).display);
  await dev(true);
  r.simDev = await p.evaluate(() => window.NLV_TEST.cmpSim('rise:tpd',
    'r', {r: {CO: 1.2}, to: 0}));
  r.scDev = await p.evaluate(
    () => window.NLV_TEST.simCompare('r', 'rise:tpd', false));
  await p.click('#tabs button[data-tab=twhat]');
  r.wDev = await p.evaluate(() => window.NLV_TEST.simWhatif());
  await dev(false);
  const zn = f => f.$$eval('#sel-net option', o => o.find(
    x => x.textContent.startsWith('ZN')).value);
  await p.click('#tabs button[data-tab=t3d]');
  await sel(p, 'sel-ds', '1');
  await sel(p, 'sel-net', await zn(p));
  await sel(p, 'sel-metric', 'ccap');
  await sel(p, 'sel-dref', '0');
  r.dif = await p.evaluate(() => window.NLV_TEST.difLayers());
  await sel(p, 'sel-dref', '-1');
  await p.evaluate(() => document.getElementById('sbs-open').click());
  const ready = async f => {
    try { return !!f && await f.evaluate(
      () => !!(window.NLV_TEST && window.NLV_TEST.view3d)); }
    catch (e) { return false; } };
  let fa = null, fb = null;
  for (let t = 0; t < 150; t++) {
    fa = p.frames().find(f => f.url().includes('solo3d=0'));
    fb = p.frames().find(f => f.url().includes('solo3d=1'));
    if (await ready(fa) && await ready(fb)) { break; }
    await p.waitForTimeout(100);
  }
  await p.check('#sbs-same');
  await sel(fa, 'sel-net', await zn(fa));
  await sel(fa, 'sel-metric', 'R');
  await fb.waitForFunction(() => {
    const v = window.NLV_TEST.view3d();
    return v.net === 'ZN' && v.metric === 'R'; }, null, {timeout: 10000});
  await p.waitForTimeout(500);
  r.a = await fa.evaluate(() => window.NLV_TEST.view3d());
  r.b = await fb.evaluate(() => window.NLV_TEST.view3d());
  r.errs = errs;
  console.log(JSON.stringify(r));
  await b.close();
})();
''')
        r = subprocess.run(["node", js, os.path.join(out, "index.html")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           universal_newlines=True, cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        # the simulated delay is the default source; R of CO in A x 1.2:
        # the knob simulated at 1.2, so the What-if = its measured value
        self.assertEqual(res["src"], ["rise:tpd"])
        sa = sims[0]
        m = sa["measures"][0]
        co = [k for k in sa["knobs"] if k["atomic"] and k["kind"] == "r"
              and k["name"] == "CO"][0]
        wa = res["sim"]["wi"]["0"]
        self.assertEqual(wa["used"], 1)
        self.assertAlmostEqual(wa["dv"], co["v"][0][0] - m["base"],
                               places=9)
        self.assertEqual(res["sim"]["wi"]["1"]["dv"], 0)
        x = res["sim"]["per"]["0"]["#CO"]
        self.assertAlmostEqual(x["s"], co["slope"][0] / m["base"], places=9)
        self.assertIn("CO", res["sim"]["keys"])
        # minus the device delay (fakesim: t0 = 8 ps): the values are
        # measured - device only, the changes the same
        self.assertEqual(res["devVis"], "block")
        self.assertAlmostEqual(m["device"], 8.0, delta=1e-3)
        par = m["base"] - m["device"]
        wd = res["simDev"]["wi"]["0"]
        self.assertAlmostEqual(wd["base"], par, places=9)
        self.assertAlmostEqual(wd["dv"], wa["dv"], places=12)
        self.assertAlmostEqual(res["simDev"]["per"]["0"]["#CO"]["s"],
                               co["slope"][0] / par, places=9)
        mb = sims[1]["measures"][0]
        self.assertAlmostEqual(res["scDev"]["measured"][0], par, places=9)
        self.assertAlmostEqual(res["scDev"]["measured"][1],
                               mb["base"] - mb["device"], places=9)
        self.assertAlmostEqual(res["wDev"][0]["base"], par, places=9)
        # B: every capacitor x 1.2, so the capacitance on every wire of
        # ZN is 20% higher than in A (0 on wires without one)
        dif = res["dif"]
        self.assertEqual(dif["net"], "ZN")
        self.assertEqual(dif["dleg"]["nm"], dif["dleg"]["n"])
        for lay, (n, mean, lo, hi) in dif["layers"].items():
            for v in (lo, hi):
                self.assertTrue(abs(v) < 1e-6 or abs(v - 20) < 0.01,
                                (lay, v))
        self.assertTrue(any(abs(x[2] - 20) < 0.01 for x in
                            dif["layers"].values()))
        # the structure shapes: the change of their summed values
        self.assertTrue(dif["shapes"])
        for v in dif["shapes"]:
            self.assertTrue(abs(v) < 0.02 or abs(v - 20) < 0.02, v)
        self.assertTrue(any(abs(v - 20) < 0.02 for v in dif["shapes"]))
        # linked views: the right one follows, one colour range
        self.assertEqual((res["b"]["net"], res["b"]["metric"]),
                         ("ZN", "R"))
        self.assertTrue(res["a"]["link"] and res["b"]["link"])
        self.assertAlmostEqual(res["a"]["R"], res["b"]["R"], places=9)
        self.assertAlmostEqual(res["a"]["R"], max(res["a"]["own"]["R"],
                                                  res["b"]["own"]["R"]),
                               places=9)

    def test_selection_errors(self):
        from netlist_viewer import config
        cfg = config.load(self.toml, auto=False)
        self.assertEqual(cfg.sim_files, [self.toml])
        self.assertEqual(cfg["struct_xy_scale"], 0.001)
        sp = simrun.read_spec(self.toml, self.nb, lambda m: None)
        self.assertEqual([(d["name"], os.path.basename(os.path.dirname(
            os.path.dirname(d["file"])))) for d in sp["decks"]],
            [("rise", "B"), ("fall", "B")])
        self.assertEqual([d["labels"] for d in sp["decks"]],
                         [["rise:tpd"], ["fall:tpd"]])
        other = _write(os.path.join(self.d, "other.sp"), "* x\n")
        with self.assertRaises(SimError) as cm:
            simrun.read_spec(self.toml, other)
        self.assertIn("no deck includes the netlist", str(cm.exception))
        with open(self.toml) as fh:
            text = fh.read()
        for new, msg in (
                (text.replace('name = "rise:tpd"', 'name = "tpd"'),
                 "is a measure of the decks rise, fall"),
                (text.replace('name = "rise"\n', 'name = "r/1"\n', 1),
                 "letters, digits"),
                (text.replace('name = "fall"\n', 'name = "rise"\n', 1),
                 "two decks named rise"),
                (text.replace('name = "rise:tpd"', 'name = "zz"'),
                 "in no deck")):
            p = _write(os.path.join(self.ab, "bad.toml"), new)
            with self.assertRaises(SimError) as cm:
                simrun.read_spec(p, self.na)
            self.assertIn(msg, str(cm.exception))
        # without names: the folder makes the decks of the same file
        # name different (rise_invd1, fall_invd1)
        p = _write(os.path.join(self.ab, "noname.toml"), text.replace(
            'name = "rise"\n', "").replace('name = "fall"\n', "").replace(
                '"rise:tpd"', '"rise_invd1:tpd"').replace(
                    '"fall:tpd"', '"fall_invd1:tpd"'))
        sp = simrun.read_spec(p, self.na)
        self.assertEqual([d["name"] for d in sp["decks"]],
                         ["rise_invd1", "fall_invd1"])
        self.assertEqual([m["name"] for m in sp["measures"]],
                         ["rise_invd1:tpd", "fall_invd1:tpd"])
        self.assertEqual(sp["measures"][0]["arcs"][0], "I:in:pmos")
        # sinks
        dt = {"XMP0": "p", "XMN0": "n"}
        self.assertTrue(simrun._sink_ok("XMP0:g", "pmos", dt))
        self.assertFalse(simrun._sink_ok("XMP0:d", "pmos", dt))
        self.assertFalse(simrun._sink_ok("XMN0:g", "PMOS", dt))
        self.assertTrue(simrun._sink_ok("XMN0:g", "nmos", dt))
        self.assertTrue(simrun._sink_ok("port:ZN", "PORT:zn", dt))

    def test_template(self):
        from netlist_viewer import config
        p = os.path.join(self.d, "tpl.toml")
        self._run("config", "--template", p, "--defaults")
        with open(p) as fh:
            text = fh.read()
        text.encode("ascii")
        for k, v, _ in config.SETTINGS:
            if isinstance(v, dict):
                self.assertIn("\n[%s]\n" % k, text)
            else:
                self.assertIn("\n# %s = " % k, text)
        for k in simrun.SPEC_KEYS:
            if k not in ("deck", "measure", "pair"):
                self.assertIn("\n# %s = " % k, text, k)
        for k in ("[[sim.deck]]", "[[sim.measure]]", "[[sim.pair]]"):
            self.assertIn("# " + k, text)
        cfg = config.load(p, auto=False)
        self.assertFalse(cfg.sim_files)          # no deck: no simulation
        with self.assertRaises(SimError) as cm:
            simrun.read_spec(p)
        self.assertIn("no [[deck]]", str(cm.exception))
        # --write over a file with [sim]: the note, the .bak
        q = os.path.join(self.d, "w.toml")
        shutil.copyfile(self.toml, q)
        log = self._run("config", "-c", q, "--write", q)
        self.assertIn("had a [sim] table", log)
        self.assertTrue(os.path.isfile(q + ".bak"))

    def test_example_file(self):
        """docs/sim_two_netlists.toml is up to date and runs (csh, source
        hspice.csh, hspice invd1.sp -> invd1.mt0; a stand-in hspice)."""
        from netlist_viewer import config, helpdoc
        with io.open(helpdoc.SIM_EXAMPLE, encoding="ascii") as fh:
            ex = fh.read()
        # after a change of a setting: python -m netlist_viewer.helpdoc
        self.assertEqual(simrun.example_two_netlists(), ex)
        for k, v, _ in config.SETTINGS:
            self.assertIn("\n[%s]\n" % k if isinstance(v, dict) else
                          "\n# %s = " % k, ex)
        for k in simrun.SPEC_KEYS:
            if k not in ("deck", "measure", "pair"):
                self.assertRegex(ex, r"\n(# )?%s = " % k)
        csh = shutil.which("csh") or shutil.which("tcsh")
        if not csh:
            self.skipTest("no csh")
        root = os.path.join(self.d, "ex")
        g = os.path.join(self.d, "g")
        _quiet(synth.make, g, 3, 0.25, "groups")
        with open(os.path.join(g, "groups.spf")) as fh:
            spf = fh.read()
        bind = os.path.join(root, "bin")
        os.makedirs(bind)
        hs = _write(os.path.join(bind, "hspice"), "#!/bin/sh\n%s \"$@\"\n"
                    % synth.fakesim_command())
        os.chmod(hs, 0o755)
        _write(os.path.join(root, "hspice.csh"), "setenv PATH %s:$PATH\n"
               % bind)
        for n in ("A", "B"):
            for tr, gate in (("rise", "XMP0:g"), ("fall", "XMN0:g")):
                os.makedirs(os.path.join(root, n, tr))
                _write(os.path.join(root, n, tr, "invd1.sp"),
                       "* %s %s\n.include '../invd1.spf'\n.meas tran tpd "
                       "fakesim path=I:in:%s,ZN:%s:port:ZN rdrv=300 t0=8p"
                       "\n.end\n" % (n, tr, gate, tr))
            _write(os.path.join(root, n, "invd1.spf"), spf)
        text = ex.replace('runner = "lsf"', 'runner = "local"').replace(
            "# factors = [0.9, 1.1]", "factors = [1.2]").replace(
                '# knobs = ["r_layers", "c_pairs", "groups", "all"]',
                'knobs = ["all"]').replace('shell = "/bin/csh"',
                                           'shell = "%s"' % csh)
        toml = _write(os.path.join(root, "invd1.toml"), text)
        for n in ("A", "B"):
            out = os.path.join(self.d, "ex_out" + n)
            self._run("analyze", os.path.join(root, n, "invd1.spf"), "-c",
                      toml, "-o", out)
            s = _page_data(out)["sim"]
            self.assertEqual(s["jobs"], {"done": 8})
            self.assertEqual([[a["sink"] for a in m["arcs"]]
                              for m in s["measures"]],
                             [["XMP0:g", "port:ZN"],
                              ["XMN0:g", "port:ZN"]])
            self.assertTrue(all(m["base"] for m in s["measures"]))
        jd = os.path.join(root, "nlv_sim", "invd1", "base", "rise")
        with open(os.path.join(jd, "run.sh")) as fh:
            self.assertEqual(fh.read(), "source %s/hspice.csh\nhspice "
                             "invd1.sp\n" % root)
        self.assertTrue(os.path.isfile(os.path.join(jd, "invd1.mt0")))


if __name__ == "__main__":
    unittest.main()
