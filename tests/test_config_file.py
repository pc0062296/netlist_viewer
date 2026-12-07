"""config/config.toml: the TOML reader, the generated settings file and the
order defaults < automatic file < -c file."""

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
# the tests use the built-in defaults, not the user's config/config.toml
os.environ["NETLIST_VIEWER_CONFIG"] = "none"

from netlist_viewer import config, tomlmini  # noqa: E402
from netlist_viewer.cli import main  # noqa: E402

Q3 = "'" * 3
D3 = '"' * 3
TOML_SAMPLE = "\n".join([
    "# comment",
    "a = 1                      # comment after a value",
    "b = -2.5e-3",
    "c = 'C:\\path\\w+'",
    'd = "tab\\tquote\\" \\u0041"',
    "e = [1, 2,",
    "     3,   # comment in a list",
    "]",
    'f = { x = 1, y.z = "q" }',
    "g = true",
    '"quoted key" = 0x1F',
    "h.i = 1_000",
    "j = inf",
    "k = " + D3,
    "line1",
    "line2\\",
    "   continued" + D3,
    "l = " + Q3,
    "raw \\n",
    Q3,
    "",
    "[tbl]",
    "m = [[\"a\", 'b'], []]",
    "",
    "[tbl.sub]",
    "n = false",
    "",
    "[[arr]]",
    "o = 1",
    "",
    "[[arr]]",
    "o = 2",
    ""])

TOML_EXPECTED = {
    "a": 1, "b": -2.5e-3, "c": "C:\\path\\w+", "d": 'tab\tquote" A',
    "e": [1, 2, 3], "f": {"x": 1, "y": {"z": "q"}}, "g": True,
    "quoted key": 31, "h": {"i": 1000}, "j": float("inf"),
    "k": "line1\nline2continued", "l": "raw \\n\n",
    "tbl": {"m": [["a", "b"], []], "sub": {"n": False}},
    "arr": [{"o": 1}, {"o": 2}]}


def _write(d, name, text):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write(text)
    return p


class TestConfigFile(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="nlv_cfg_")

    def tearDown(self):
        os.environ["NETLIST_VIEWER_CONFIG"] = "none"
        shutil.rmtree(self.d, ignore_errors=True)

    def test_toml_reader(self):
        self.assertEqual(tomlmini.loads(TOML_SAMPLE), TOML_EXPECTED)
        try:
            import tomllib
        except ImportError:
            tomllib = None
        if tomllib is not None:
            self.assertEqual(tomllib.loads(TOML_SAMPLE), TOML_EXPECTED)
        for text, line, part in (
                ('a = 1\nb = "\\w"\n', 2, "single quotes"),
                ("a = 1\na = 2\n", 2, "set twice"),
                ("a = auto\n", 1, "needs quotes"),
                ("a = [1,\n2\n", 1, "not closed"),
                ("[t]\n[t]\n", 2, "defined twice"),
                ("a = 1 2\n", 1, "unexpected"),
                ("a = True\n", 1, "lower case"),
                ("a =\n", 1, "missing value")):
            with self.assertRaises(tomlmini.TomlError) as cm:
                tomlmini.loads(text, "x.toml")
            self.assertEqual(cm.exception.line, line, text)
            self.assertIn(part, str(cm.exception))

    def test_generated_file_round_trip(self):
        self.assertEqual(tomlmini.loads(config.toml_text()), config.DEFAULTS)
        cfg = dict(config.DEFAULTS)
        cfg.update(layer_map={"M1": ["metal1", "m 1"],
                              "M2": {"a": ["x"], "b": ["y"]}},
                   process_sigma={"M1": {"r": 0.12, "c": 0.06}},
                   layer_z_map=["^M1_dr$ M1", "^V\\w*$ M1 M2", "it's 0 1"],
                   vdd_nets="^(VDD|it's)$", ground_layers="^N\\w+$",
                   miller_factor=2.0, view_merge=False, diff_tile=3.0)
        text = config.toml_text(cfg, mark_changed=True)
        self.assertEqual(tomlmini.loads(text), cfg)
        self.assertIn("ground_layers = '^N\\w+$'", text)
        self.assertIn("<-- changed", text)
        text.encode("ascii")
        try:
            import tomllib
        except ImportError:
            return
        self.assertEqual(tomllib.loads(text), cfg)

    def test_shipped_file(self):
        path = os.path.join(ROOT, "config", "config.toml")
        self.assertEqual(os.path.abspath(config.DEFAULT_FILE),
                         os.path.abspath(path))
        data = config.read_file(path)
        self.assertEqual(sorted(data), sorted(config.DEFAULTS))

    def test_auto_file_and_order(self):
        auto = _write(self.d, "auto.toml",
                      "miller_factor = 2\nview_nets = 5\n\n"
                      "[layer_map]\nM1 = ['metal1']\n")
        extra = _write(self.d, "extra.yaml", "view_nets: 7\n")
        os.environ["NETLIST_VIEWER_CONFIG"] = auto
        cfg = config.load(extra)
        self.assertEqual(cfg["miller_factor"], 2.0)
        self.assertEqual(cfg["view_nets"], 7)
        self.assertEqual(cfg["layer_map"], {"M1": ["metal1"]})
        self.assertEqual([f for f, _, _ in cfg.files], [auto, extra])
        self.assertEqual(config.load(auto=False)["view_nets"],
                         config.DEFAULTS["view_nets"])
        os.environ["NETLIST_VIEWER_CONFIG"] = "none"
        self.assertEqual(config.load().files, [])
        os.environ["NETLIST_VIEWER_CONFIG"] = auto + ".missing"
        with self.assertRaises(config.ConfigError):
            config.load()
        os.environ["NETLIST_VIEWER_CONFIG"] = "none"
        bad = _write(self.d, "bad.toml", "[layer_map]\nM1 = ['a']\n"
                     "miller_factor = 2\n")
        with self.assertRaises(config.ConfigError) as cm:
            config.load(bad)
        self.assertIn("before the [layer_map] header", str(cm.exception))
        with self.assertRaises(config.ConfigError) as cm:
            config.load(_write(self.d, "typo.toml", "miler_factor = 2\n"))
        self.assertIn("did you mean miller_factor", str(cm.exception))
        self.assertEqual(config.load(_write(
            self.d, "own.toml", "struct_layer_z = 'OWN'\n"))[
                "struct_layer_z"], "own")
        with self.assertRaises(config.ConfigError):
            config.load(_write(self.d, "bad2.toml",
                               "struct_layer_z = 'mine'\n"))
        # a TOML file named .yaml (e.g. an old -o template name) still reads
        self.assertEqual(config.load(_write(
            self.d, "t.yaml", "view_nets = 9\n"))["view_nets"], 9)

    def test_config_write_command(self):
        out = os.path.join(self.d, "cfg", "config.toml")
        self.assertEqual(main(["config", "--write", out, "--defaults"]), 0)
        self.assertEqual(config.read_file(out), config.DEFAULTS)
        with open(out) as f:
            text = f.read().replace("miller_factor = 1.0",
                                    "miller_factor = 1.5")
        with open(out, "w") as f:
            f.write(text)
        self.assertEqual(main(["config", "-c", out, "--write", out]), 0)
        self.assertTrue(os.path.exists(out + ".bak"))
        self.assertEqual(config.read_file(out)["miller_factor"], 1.5)


if __name__ == "__main__":
    unittest.main()
