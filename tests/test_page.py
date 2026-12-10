"""The page in a browser (skipped without node and playwright): the What-if
factors of the page against groups.py, the Compare scope "chosen nets to
chosen nets" against the records, the power nets switches, the input nets
sink by sink, and the 3D view controls (collapsed panel, legend, rendering
speed)."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import cli, config, synth  # noqa: E402
from netlist_viewer.groups import Grouping  # noqa: E402

JS_GROUPS = r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 900 } });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  await p.waitForTimeout(500);
  const r = {};
  r.side = await p.evaluate(() => Array.from(document.querySelectorAll(
    'aside#side details')).filter(d => d.open).length);
  r.nside = await p.evaluate(() => document.querySelectorAll(
    'aside#side details').length);
  await p.click('#leg-hide');
  r.legHidden = !(await p.isVisible('#legend'));
  await p.click('#leg-show');
  r.legShown = await p.isVisible('#legend');
  await p.click('#leg-small');
  r.legScale = await p.evaluate(() =>
    document.getElementById('legend').style.transform);
  await p.click('#side-open');
  r.sideOpen = await p.evaluate(() => Array.from(document.querySelectorAll(
    'aside#side details')).filter(d => d.open).length);
  const w = () => p.evaluate(() => [
    document.querySelector('#view3d canvas').width,
    document.getElementById('view3d').clientWidth]);
  await p.selectOption('#q-mode', 'full');
  await p.waitForTimeout(300);
  r.full = await w();
  await p.selectOption('#q-mode', 'lowest');
  await p.waitForTimeout(300);
  r.lowest = await w();
  await p.selectOption('#q-mode', 'auto');
  r.f = await p.evaluate(() => {
    const T = window.NLV_TEST;
    const w = { r: { a: 1.2, co: 0.8 }, c: { a: 1.1, poly: 0.9 },
      cg: { poly: 0.8, nsd: 1.3 }, cc: { cf: 1.5 },
      all_r: 1.1, all_c: 1.05, all_cc: 1.02, all_cg: 0.97 };
    let f = T.wiFactors(w, 0);
    const pair = Object.values(f.label).filter(l => l.indexOf(' <-> ') > 0 &&
      l.indexOf('GND') < 0 && l.indexOf('?') < 0 && l !== 'cf')[0];
    w.cc[pair.toLowerCase()] = 1.3;
    f = T.wiFactors(w, 0);
    f.w = w;
    return f;
  });
  r.errs = errs;
  console.log(JSON.stringify(r));
  await b.close();
})();
'''

JS_COMPARE = r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 900 } });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  await p.waitForTimeout(500);
  const r = await p.evaluate(() => {
    const T = window.NLV_TEST, o = {};
    o.all = T.cmpPair('', '', false, true);
    o.noPow = T.cmpPair('', '', false, false);
    o.withPow = T.cmpPair('', '', true, true);
    o.powNoAg = T.cmpPair('', '', true, false);
    o.a1 = T.cmpPair('^A1$', '', false, true);
    o.a1z = T.cmpPair('^A1$', '^Z.*$', false, true);
    o.zz = T.cmpPair('^Z\\d$', '^Z\\d$', false, true);
    o.bad = T.cmpPair('(', '', false, true);
    return o;
  });
  await p.click('#tabs button[data-tab=tcmp]');
  await p.selectOption('#cm-scope', 'pair');
  await p.waitForTimeout(200);
  r.pairBar = await p.isVisible('#cm-vq');
  r.pairTiles = await p.evaluate(() =>
    document.getElementById('cm-tiles').textContent.length);
  await p.selectOption('#cm-scope', 'net');
  await p.waitForTimeout(200);
  await p.check('#cm-pw');
  await p.waitForTimeout(200);
  r.netsPw = await p.evaluate(() => Array.from(document.querySelectorAll(
    '#cm-net option')).map(o => o.textContent));
  await p.uncheck('#cm-pw');
  await p.waitForTimeout(200);
  r.nets = await p.evaluate(() => Array.from(document.querySelectorAll(
    '#cm-net option')).map(o => [o.value, o.textContent]));
  const iv = r.nets.filter(x => x[1].split(' ')[0] === 'IA')[0][0];
  await p.selectOption('#cm-net', iv);
  await p.waitForTimeout(200);
  r.sinks = await p.evaluate(() => Array.from(document.querySelectorAll(
    '#cm-sink option')).map(o => o.value));
  const t0 = await p.evaluate(() =>
    document.getElementById('cm-tiles').textContent);
  await p.selectOption('#cm-sink', r.sinks[r.sinks.length - 1]);
  await p.waitForTimeout(200);
  const t1 = await p.evaluate(() =>
    document.getElementById('cm-tiles').textContent);
  r.sinkChanged = t0 !== t1;
  r.errs = errs;
  console.log(JSON.stringify(r));
  await b.close();
})();
'''

JS_SINKS = r'''
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 900 } });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + process.argv[2]);
  await p.waitForTimeout(500);
  const r = {};
  await p.click('#tabs button[data-tab=tsens]');
  const rows = () => p.evaluate(() => +document.querySelector(
    '#s-tiles .tile .v').textContent);
  await p.selectOption('#s-scope', 'all');
  await p.waitForTimeout(200);
  r.sAll = await rows();
  await p.selectOption('#s-scope', 'alls');
  await p.waitForTimeout(200);
  r.sAlls = await rows();
  await p.click('#tabs button[data-tab=twhat]');
  await p.fill('#w-call', '10');
  await p.dispatchEvent('#w-call', 'input');
  r.w = {};
  for (const m of ['slowest', 'input', 'all']) {
    await p.selectOption('#w-rows', m);
    await p.waitForTimeout(200);
    r.w[m] = await p.evaluate(() =>
      document.querySelectorAll('#w-table tbody tr').length);
  }
  r.errs = errs;
  console.log(JSON.stringify(r));
  await b.close();
})();
'''


def _quiet(fn, *a):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), \
            contextlib.redirect_stdout(io.StringIO()):
        return fn(*a)


def _page_data(path):
    with open(path) as fh:
        html = fh.read()
    a = html.index('<script id="nlv-data" type="application/json">')
    a = html.index(">", a) + 1
    return json.loads(html[a:html.index("</script>", a)])


class TestPage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            subprocess.run(["node", "-e", "require('playwright')"],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            raise unittest.SkipTest("node with playwright not found")
        cls.d = tempfile.mkdtemp(prefix="nlv_page_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def _node(self, js, *args):
        p = os.path.join(self.d, "t%d.js" % abs(hash(js)))
        with open(p, "w") as fh:
            fh.write(js)
        r = subprocess.run(["node", p] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True,
                           cwd=self.d)
        self.assertEqual(r.returncode, 0, r.stderr)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        return res

    def test_whatif_factors_and_3d_controls(self):
        """The page's What-if factor of every layer pair = c_factor of
        groups.py (the scale command); the 3D panel, legend and speed."""
        d = os.path.join(self.d, "g")
        self.assertEqual(_quiet(cli.main, ["synth", "--kind", "groups",
                                           "-o", d]), 0)
        out = os.path.join(self.d, "og")
        cf = os.path.join(d, "groups.toml")
        self.assertEqual(_quiet(cli.main, [
            "analyze", os.path.join(d, "groups.spf"), "-s",
            os.path.join(d, "groups.struct"), "-c", cf, "-o", out]), 0)
        page = os.path.join(out, "index.html")
        r = self._node(JS_GROUPS, page)
        self.assertEqual(r["side"], 0)
        self.assertEqual(r["sideOpen"], r["nside"])
        self.assertTrue(r["legHidden"] and r["legShown"])
        self.assertIn("scale(", r["legScale"])
        cw, css = r["full"]
        self.assertGreaterEqual(cw, css)
        lw, css = r["lowest"]
        self.assertLessEqual(abs(lw - 0.25 * css), 1)
        ds = _page_data(page)["datasets"][0]
        g = Grouping.from_cfg(ds["lnames"], config.load(cf))
        w = r["f"]["w"]
        sc = {"r": w["r"], "c": w["c"], "cg": w["cg"], "cc": w["cc"],
              "g": {}}
        for k in ("all_r", "all_c", "all_cc", "all_cg"):
            sc[k] = w[k]
        n = set()
        for code, f in r["f"]["fC"].items():
            own, oth = g.decode(int(code))
            self.assertAlmostEqual(f, g.c_factor(own, oth, sc), places=12,
                                   msg=r["f"]["label"][code])
            self.assertEqual(r["f"]["label"][code],
                             g.pair_label(int(code)))
            n.add(round(f, 9))
        self.assertGreater(len(n), 4)
        for nm, f in zip(ds["rclasses"], r["f"]["sR"]):
            self.assertAlmostEqual(f, g.r_factor(nm, sc), places=12, msg=nm)

    def test_compare_pairs_power_and_sinks(self):
        d = os.path.join(self.d, "c")
        _quiet(synth.make, d, 3, 0.25, "compare")
        out = os.path.join(self.d, "oc")
        self.assertEqual(_quiet(cli.main, [
            "compare", os.path.join(d, "version", "compare_version.toml"),
            "-o", out, "--no-3d"]), 0)
        page = os.path.join(out, "index.html")
        C = _page_data(page)["compare"]
        r = self._node(JS_COMPARE, page)
        an, apw = C["anames"], C["apower"]
        sig = [j for j, rr in enumerate(C["recs"][0]) if not rr.get("pw")]
        pw = [j for j, rr in enumerate(C["recs"][0]) if rr.get("pw")]
        for i in range(len(C["labels"])):
            recs = C["recs"][i]

            def tot(js, aggr=lambda a: True):
                return sum(e[2] for j in js for e in recs[j]["ag"]
                           if aggr(an[e[0]]))

            names = set(C["nets"][j] for j in sig)
            pnames = set(C["nets"][j] for j in pw)
            # all to all: the coupling inside the signal nets once, the
            # coupling to power nets whole
            inner = tot(sig, lambda a: a in names)
            topw = tot(sig, lambda a: a in pnames)
            self.assertAlmostEqual(r["all"]["per"][i][0], 0.5 * inner + topw,
                                   places=4)
            self.assertAlmostEqual(r["noPow"]["per"][i][0], 0.5 * inner,
                                   places=4)
            # power nets as nets: the power-signal coupling once
            self.assertAlmostEqual(r["withPow"]["per"][i][0],
                                   0.5 * inner + topw, places=4)
            # power nets as victims but not as aggressors: their coupling
            # to the signal nets whole, the signal side without power
            self.assertAlmostEqual(r["powNoAg"]["per"][i][0],
                                   0.5 * inner + tot(pw, lambda a: a in
                                                     names), places=4)
            # one victim: its whole coupling (signal and power)
            j = C["nets"].index("A1")
            a1 = recs[j]["c"][1] + recs[j]["c"][2]
            self.assertAlmostEqual(r["a1"]["per"][i][0], a1, places=4)
            self.assertAlmostEqual(r["a1z"]["per"][i][0], tot(
                [j], lambda a: a.startswith("Z")), places=4)
            # victims = aggressors: the coupling inside the set once
            zs = [C["nets"].index(z) for z in ("Z0", "Z1", "Z2")]
            zn = set(("Z0", "Z1", "Z2"))
            self.assertAlmostEqual(r["zz"]["per"][i][0], 0.5 * tot(
                zs, lambda a: a in zn), places=4)
            # the parts add up
            o = r["all"]["per"][i]
            for k in (1, 2, 3):
                self.assertAlmostEqual(sum(o[k].values()), o[0], places=4)
        self.assertEqual(r["all"]["victims"], len(sig))
        self.assertEqual(r["withPow"]["victims"], len(sig) + len(pw))
        self.assertEqual(r["a1"]["victims"], 1)
        self.assertTrue(r["pairBar"])
        self.assertGreater(r["pairTiles"], 0)
        self.assertEqual(sum("[power]" in t for t in r["netsPw"]), len(pw))
        self.assertFalse([t for t in r["nets"] if "[power]" in t[1]])
        self.assertEqual(len(r["sinks"]), 3)     # slowest + 2 gates
        self.assertEqual(r["sinks"][0], "")
        self.assertTrue(r["sinkChanged"])
        self.assertTrue(any(x for x in an if x in ("VDD", "VSS")))
        self.assertTrue(all(apw[an.index(x)] for x in ("VDD", "VSS")))

    def test_input_nets_sink_by_sink(self):
        d = os.path.join(self.d, "s")
        _quiet(synth.make, d, 3, 0.25, "compare")
        out = os.path.join(self.d, "os")
        self.assertEqual(_quiet(cli.main, [
            "analyze", os.path.join(d, "version", "v1.spf"), "-o",
            out]), 0)
        page = os.path.join(out, "index.html")
        r = self._node(JS_SINKS, page)
        # input nets I and IA (2 gates each): one row per gate
        self.assertEqual(r["sAlls"], r["sAll"] + 2)
        self.assertGreater(r["w"]["input"], r["w"]["slowest"])
        self.assertGreater(r["w"]["all"], r["w"]["input"])


if __name__ == "__main__":
    unittest.main()
