"""Settings: built-in defaults, the settings file config/config.toml and
the layer mapping.

Every setting, its default value and its meaning is listed in SETTINGS.
Settings are taken in this order (later wins):

  1. the defaults below
  2. config/config.toml of the program, read automatically by every
     command (NETLIST_VIEWER_CONFIG=PATH reads another file instead,
     NETLIST_VIEWER_CONFIG=none no file)
  3. -c FILE (TOML; YAML when the name ends with .yaml / .yml)
  4. command line options

'netlist_viewer config' prints the settings in effect and the files read;
'netlist_viewer config --write FILE' writes a complete settings file with
every setting explained (config/config.toml is such a file).
"""

import copy
import difflib
import io
import os
import textwrap

import yaml

from . import tomlmini


class ConfigError(Exception):
    pass


# (key, default, help)
SETTINGS = [
    # ---- netlist reading ----------------------------------------------
    ("spice_delimiter", "&",
     "SPICE node naming '<net><delimiter><suffix>'; a node name without "
     "the delimiter is the net name itself (SPF uses *|DELIMITER)"),
    ("short_threshold", 1.0e-6,
     "resistors <= short_threshold (ohm) are shorts: their nodes are merged"),
    ("ground_nodes", ["0"],
     "node names that mean ground in capacitor lines (SPF *|GROUND_NET "
     "is added automatically)"),
    ("pmos_models", r"(?i)(^p|pch|pmos|pfet)",
     "model name regex of P transistors (checked before nmos_models)"),
    ("nmos_models", r"(?i)(^n|nch|nmos|nfet)",
     "model name regex of N transistors"),
    ("via_layers",
     r"(?i)^(via\w*|v\d+\w*|vd|vg|vint\w*|co|cont\w*|ct\w*|cut\w*)$",
     "canonical layer names matching this regex are via / contact layers "
     "(a resistor between two different layers is a via too)"),
    ("mos_terminals", ["d", "g", "s", "b"],
     "terminal order of 4-terminal transistors on instance lines (SPF "
     "*|I pin names override)"),
    ("power_nets", r"(?i)^(vdd|vss|vpp|vbb|vnw|vpw|vcc|gnd|vdd\w*|vss\w*)$",
     "nets whose name matches this regex are power nets: no Elmore; "
     "effective resistance from the port to every device pin and an IR "
     "map with equal pin currents instead"),
    ("vdd_nets", "",
     "regex: nets that are VDD rails (empty: power nets fed mostly by P "
     "devices, or by name); also power nets.  CLI: --vdd NET,NET"),
    ("vss_nets", "",
     "regex: nets that are VSS / ground rails (empty: power nets fed "
     "mostly by N devices, or by name); also power nets.  CLI: --vss"),
    ("signal_nets", "",
     "regex: nets that are signals even if power_nets / vdd_nets / "
     "vss_nets match.  CLI: --signal"),
    # ---- delay analysis -----------------------------------------------
    ("miller_factor", 1.0,
     "coupling capacitors to signal nets count miller_factor times (0 "
     "same direction, 1 quiet neighbour, 2 opposite); to power nets "
     "always 1"),
    ("driver_res", 0.0,
     "driver resistance in ohm; adds the load term R_drv * Ctot to every "
     "arc (0 = off)"),
    ("max_sinks", 200,
     "per arc, the per-element decomposition is computed for at most "
     "this many sinks (the slowest ones); delays of all sinks are always "
     "computed"),
    ("max_power_pins", 2000,
     "power nets: effective resistance is computed for at most this many "
     "device pins (a random subset beyond)"),
    # ---- sensitivity --------------------------------------------------
    ("neck_factor", 2.0,
     "a wire is a neck candidate when its resistance per length is >= "
     "neck_factor times the median of its layer (a via: its resistance "
     ">= neck_factor times the median of its via class)"),
    ("neck_min_share", 0.005,
     "neck candidates are reported only when their share of the delay or "
     "of the effective resistance is >= neck_min_share (0.005 = 0.5%)"),
    ("single_via_share", 0.9,
     "a via carrying >= this fraction of the sink current alone is "
     "reported as a single-via bottleneck"),
    ("process_sigma_r", 0.10,
     "process ranking: default relative variation of resistance per "
     "layer (0.10 = 10%)"),
    ("process_sigma_c", 0.05,
     "process ranking: default relative variation of capacitance per "
     "layer (0.05 = 5%)"),
    ("process_sigma", {},
     "process ranking: per layer overrides of process_sigma_r / "
     "process_sigma_c: layer = { r = x, c = y }"),
    ("process_exact", True,
     "process ranking: also recompute the delay exactly with the "
     "resistance of each layer scaled (the linear value is first order)"),
    # ---- version diff -------------------------------------------------
    ("diff_tile", "auto",
     "diff: tile size in um for the region map of the delay difference, "
     "or auto (about 24 tiles across the net)"),
    ("compare_detail_nets", 400,
     "compare: the delay split by layer (Delay by layer, Sensitivity and "
     "the delay attribution of the Compare tab) is embedded for this many "
     "nets, the slowest; 0 = every net.  The other tables use every net"),
    # ---- structure / 3D view ------------------------------------------
    ("struct_xy_scale", "auto",
     "structure file x/y unit in um (e.g. 0.001 when the file is in nm), "
     "or auto: chosen so that the structure matches the netlist extent"),
    ("struct_z_scale", 1.0,
     "structure file z unit in um (stack z values and explicit z in "
     "boxes / poly)"),
    ("struct_layer_z", "plotLayer",
     "z of the shapes of a structure layer with plotLayer / capLayer: "
     "plotLayer = the z of the layer that draws them (plotLayer > "
     "capLayer > ID, the first with a z); own = the layer's own z (z0 z1 "
     "on its layer line, else its '; z=' stack entry) when it has one, "
     "else as plotLayer.  Name, layer row and colour always come from "
     "plotLayer > capLayer > ID"),
    ("struct_margin", 1.0,
     "3D view: structure shapes within this distance (um) of the viewed "
     "nets are included"),
    ("view_nets", 3,
     "3D view: number of nets embedded when --view-net is not given (the "
     "slowest signal nets)"),
    ("view_sinks", 4,
     "3D view: per arc, the per-element data of this many sinks (the "
     "slowest) is embedded"),
    ("input_sinks", 64,
     "input nets (port to gates, arc 'in'): the per-element data and the "
     "delay split of this many sinks (the slowest) are kept and embedded, "
     "so that every gate can be looked at on its own (Sensitivity, "
     "What-if, Compare); at least view_sinks"),
    ("report_nets", 50,
     "report page: charts are embedded for this many nets (the slowest "
     "signal nets plus the nets of the 3D view); the portfolio table "
     "always lists every net"),
    ("view_merge", True,
     "3D view: resistors in series (same layer, straight, no branch, pin "
     "or via in between) are drawn as one segment; their delay and Reff "
     "contributions are summed (exact for a series chain)"),
    ("view_aggressors", 3,
     "3D view: for every net of the view, this many of its aggressor "
     "nets (largest delay cost) are embedded too, so they can be shown "
     "next to it"),
    ("view_power_aggressors", False,
     "3D view: also embed power nets as aggressors (power grids can be "
     "large)"),
    ("max_view_caps", 20000,
     "3D view: at most this many coupling capacitor groups (per victim "
     "node and aggressor node) per net are embedded (largest delay cost "
     "first)"),
    ("max_face_caps", 200000,
     "3D view: coupling on structure faces is accumulated from at most "
     "this many capacitor groups per net (the largest)"),
    ("max_view_faces", 20000,
     "3D view: at most this many structure faces with coupling per net "
     "are embedded (largest coupling or delay cost first)"),
    ("matrix_nets", 30,
     "coupling page: besides the report nets, the nets with the largest "
     "coupling capacitance are victims in the coupling matrix too"),
    ("view_all_nodes", True,
     "3D view: embed every node of the viewed nets (with coordinates); "
     "false: only branch points, chain ends and pins (smaller page)"),
    ("max_view_nodes", 300000,
     "3D view: at most this many nodes per net (pins and branch points "
     "first, the others evenly sampled)"),
    ("max_view_elems", 300000,
     "3D view: at most this many resistors per net are embedded (the "
     "smallest contributions are dropped beyond)"),
    ("max_view_polys", 200000,
     "3D view: at most this many structure shapes are embedded"),
    ("view_x_scale", 1.0,
     "3D view: x scale when the page opens and after 'reset scales' "
     "(0.1 .. 100; changeable in the page)"),
    ("view_y_scale", 1.0,
     "3D view: y scale when the page opens and after 'reset scales'"),
    ("view_z_scale", 1.0,
     "3D view: z scale when the page opens and after 'reset scales' "
     "(e.g. 5 to stretch thin layers)"),
    ("view_edges", False,
     "3D view: draw thin lines along the edges of the structure shapes "
     "when the page opens (Structure panel: edges)"),
    ("view_select", True,
     "3D view: a click colours the clicked shape, wire or node and "
     "draws its edges thick (View panel: click selection)"),
    ("view_select_color", "#ff2bd6",
     "3D view: colour of the click selection (#rrggbb)"),
    # ---- signal paths ---------------------------------------------------
    ("signal_paths", [],
     "signal paths (input net -> output net through the devices) shown "
     "in the 3D view, 'IN:OUT' each; empty: every input port net to the "
     "nets it reaches (at most max_signal_paths).  CLI: --path I:ZN"),
    ("max_signal_paths", 24,
     "at most this many input -> output paths (each with output rise "
     "and fall)"),
    ("path_max_stages", 4,
     "signal paths: at most this many device stages from input to "
     "output"),
    ("path_pin_cap", 0.1,
     "signal paths: capacitance (fF) put at every gate pin, so the "
     "current of a net flows to the gates it drives (the netlist has no "
     "gate capacitance)"),
    ("path_port_load", 1.0,
     "signal paths: load capacitance (fF) at the port of an output net, "
     "so the current flows out of the cell"),
    ("path_vdd", 0.75,
     "signal paths: supply voltage (V): charge per transition = "
     "capacitance x path_vdd (changeable in the page)"),
    ("path_slew", 20.0,
     "signal paths: transition time (ps) for the average current = "
     "charge / time (changeable in the page)"),
    ("layer_map", {},
     "canonical name = [raw layer names]: maps netlist layer names (SPF "
     "LAYER_MAP or .pos names) to one canonical name, which is looked up "
     "in the structure stack (the netlist_cmp form with an a and a b "
     "list is accepted too).  A raw name that is not listed maps to "
     "itself.  'netlist_viewer stack STRUCT --netlist N -o FILE' "
     "writes a template"),
    ("layer_z_map", [],
     "z of netlist layers missing from the structure stack, one rule per "
     "entry: 'REGEX TARGET'.  TARGET: a stack layer name (same z), two "
     "layer names (between them) or two numbers (z bottom, z top in um).  "
     "The first rule whose regex matches the layer name wins.  CLI: "
     "--z-map FILE (one rule per line, # comments)"),
    ("ground_z", "auto",
     "capacitors to nodes at or below this z (um) are ground "
     "capacitors (substrate / NSUB ...), not coupling.  auto: the z line of "
     "the stack marked 'groundplane', else 0 (only with a structure "
     "file); off: no z rule"),
    ("ground_z_tol", 0.001,
     "tolerance (um) of ground_z"),
    ("ground_layers", "",
     "regex: netlist layers whose nodes are ground (in addition to "
     "ground_z)"),
    # ---- layer groups and colours ---------------------------------------
    ("layer_merge", {},
     "merged layer = [member layers]: layers counted as one layer in the "
     "statistics (Net report, Coupling, What-if, Sensitivity, pie "
     "charts), e.g. a = ['a1', 'a2', 'a3'].  Each member is a regular "
     "expression for the whole layer name, case-insensitive (a plain name "
     "matches that layer).  A layer belongs to the first merged layer "
     "that matches it; a layer with the name of a merged layer belongs "
     "to it.  The 3D view, the z and the structure keep the single "
     "layers.  Changeable in the page (Groups tab)"),
    ("cap_groups", {},
     "group = ['SIDE <-> SIDE', ...]: capacitance between these layers "
     "counted as one group in the statistics, the What-if and the "
     "Sensitivity, e.g. cf = ['a_poly|b_poly <-> nsd|psd'].  SIDE is a "
     "regular expression for the whole layer name (its own or its merged "
     "name), case-insensitive; GND is the side of ground capacitors; the "
     "two sides in either order.  A layer pair belongs to the first group "
     "that matches it.  Changeable in the page (Groups tab)"),
    ("layer_colors", {},
     "name = '#rrggbb': colour of a layer, merged layer or cap group in "
     "the 3D view (structure, wires and nodes by layer) and in the "
     "charts.  The name is a regular expression for the whole name, "
     "case-insensitive; a key equal to the name wins over patterns.  "
     "Layers without a colour take the default palette.  Changeable in "
     "the page (Groups tab)"),
    ("net_colors", {},
     "net = '#rrggbb': colour of a net in the 3D view when 'net colours' "
     "is on (several nets at once, each in its colour).  The net is a "
     "regular expression for the whole net name, case-insensitive, e.g. "
     "'CLK\\w*' = '#f47230'.  Changeable in the page (3D view, Nets)"),
]
DEFAULTS = dict((k, v) for k, v, _ in SETTINGS)
HELP = dict((k, h) for k, _, h in SETTINGS)

# section titles of the settings file: first key of each section
SECTIONS = {
    "spice_delimiter": "netlist reading and net roles",
    "miller_factor": "delay analysis",
    "neck_factor": "sensitivity and process ranking",
    "diff_tile": "version diff and comparison",
    "struct_xy_scale": "structure file and 3D view",
    "signal_paths": "signal paths",
    "layer_map": "layer names, heights and ground",
    "layer_merge": "layer groups and colours (statistics and the page)",
}

# examples shown (commented out) in the settings file
EXAMPLES = {
    "spice_delimiter": ['spice_delimiter = ":"'],
    "ground_nodes": ['ground_nodes = ["0", "gnd!"]'],
    "pmos_models": ["pmos_models = '(?i)^(pch|pfet)\\w*'"],
    "power_nets": ["power_nets = '(?i)^(vdd|vss|vcc|gnd)\\w*$'"],
    "vdd_nets": ["vdd_nets = '^(VDD|VDDM)$'"],
    "vss_nets": ["vss_nets = '^VSS$'"],
    "signal_nets": ["signal_nets = '^VDD_SENSE$'"],
    "miller_factor": ["miller_factor = 2.0       # worst case"],
    "driver_res": ["driver_res = 500.0"],
    "diff_tile": ["diff_tile = 2.0"],
    "struct_xy_scale": ["struct_xy_scale = 0.001   # structure file in nm"],
    "struct_layer_z": ['struct_layer_z = "own"'],
    "signal_paths": ["signal_paths = ['I:ZN', 'A1:ZN']"],
    "layer_map": ['M1 = ["metal1", "M1_dr"]',
                  'VIA1 = ["via1", "V1"]',
                  "M2 = { a = ['metal2'], b = ['M2_dr'] }   "
                  "# netlist_cmp form"],
    "layer_z_map": ["layer_z_map = [",
                    "    '^M1_dr$     M1',          # same z as M1",
                    "    '^VIA_X\\w*$  M1 M2',       # between M1 and M2",
                    "    '^NSUB$      -0.0001 0',   # z bottom, z top (um)",
                    "]"],
    "ground_z": ["ground_z = 0.0", 'ground_z = "off"'],
    "ground_layers": ["ground_layers = '^(NSUB|PSUB|NWELL)$'"],
    "process_sigma": ["M1 = { r = 0.12, c = 0.06 }",
                      "VIA1 = { r = 0.2 }",
                      "a = { r = 0.08 }       # a merged layer",
                      "cf = { c = 0.1 }       # a cap group"],
    "layer_merge": ["a = ['a1', 'a2', 'a3']",
                    "poly = ['(a|b)_poly']",
                    "M1 = ['M1', 'M1_\\w+']    # M1 and M1_dr, M1_x ..."],
    "cap_groups": ["cf = ['a_poly|b_poly <-> nsd|psd']",
                   "gate_gnd = ['poly <-> GND']     # a merged name",
                   "m1_m2 = ['M1 <-> M2', 'M1 <-> VIA1']"],
    "layer_colors": ["M1 = '#257de0'",
                     "'V\\w*' = '#9c9c9c'     # every layer named V...",
                     "cf = '#f47230'          # a cap group"],
    "net_colors": ["ZN = '#00b894'",
                   "'CLK\\w*' = '#f47230'"],
}

ENV_VAR = "NETLIST_VIEWER_CONFIG"
PROGRAM_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FILE = os.path.join(PROGRAM_DIR, "config", "config.toml")
_OFF = ("none", "off", "no", "0", "-")
_TABLES = {"layer_map": "canonical name = [netlist layer names]",
           "process_sigma": "layer = { r = 0.12, c = 0.06 }",
           "layer_merge": "merged layer = ['a1', 'a2', 'a3']",
           "cap_groups": "group = ['a_poly|b_poly <-> nsd|psd']",
           "layer_colors": "layer = '#rrggbb'",
           "net_colors": "net = '#rrggbb'"}
TABLE_ORDER = ("layer_map", "layer_merge", "cap_groups", "layer_colors",
               "net_colors", "process_sigma")
# settings with a fixed set of values (case-insensitive in the file)
CHOICES = {"struct_layer_z": ("plotLayer", "own")}
# regular expressions: written in single quotes (backslashes as typed)
REGEX_KEYS = ("pmos_models", "nmos_models", "via_layers", "power_nets",
              "vdd_nets", "vss_nets", "signal_nets", "ground_layers",
              "layer_z_map")
# tables whose values are regular expressions (written in single quotes)
GROUP_TABLES = ("layer_merge", "cap_groups")


class Config(dict):
    """Settings in effect.  files: [(path, keys set by that file, keys it
    sets to a value other than the default)] in the order read;
    sim_files: the files with a [sim] table (simulations, see simrun)."""
    files = ()
    sim_files = ()


SIM_KEY = "sim"


def auto_file():
    """The settings file read by every command: NETLIST_VIEWER_CONFIG if
    set (none / off: no file), else config/config.toml of the program
    when it exists."""
    env = os.environ.get(ENV_VAR, "").strip()
    if env:
        if env.lower() in _OFF:
            return None
        p = os.path.expanduser(env)
        if not os.path.isfile(p):
            raise ConfigError("%s=%s: no such file (set it to none to read "
                              "no settings file)" % (ENV_VAR, env))
        return p
    return DEFAULT_FILE if os.path.isfile(DEFAULT_FILE) else None


def load(path=None, auto=True, extra=()):
    """Defaults, then the automatic settings file (auto=True), then the
    file given with -c, then extra: more files or (label, dict) pairs (the
    own settings of a netlist of a comparison)."""
    cfg = Config(copy.deepcopy(DEFAULTS))
    cfg.files = []
    paths = []
    if auto:
        a = auto_file()
        if a:
            paths.append(a)
    if path:
        if not os.path.isfile(path):
            raise ConfigError("%s: no such settings file" % path)
        if not (paths and os.path.samefile(paths[0], path)):
            paths.append(path)
    for p in paths:
        apply(cfg, p, read_file(p))
    for e in extra or ():
        if isinstance(e, tuple):
            apply(cfg, e[0], e[1])
        else:
            if not os.path.isfile(e):
                raise ConfigError("%s: no such settings file" % e)
            apply(cfg, e, read_file(e))
    return cfg


def apply(cfg, source, data):
    """Settings of one file (a dict) onto cfg; cfg.files gets (source,
    keys, changed)."""
    keys, changed = [], []
    for k, v in data.items():
        if k == SIM_KEY and isinstance(v, dict):
            # the simulations of analyze (simrun.read_spec reads them);
            # a [sim] without [[sim.deck]] (a template) is no simulation
            if v.get("deck"):
                cfg.sim_files = list(cfg.sim_files) + [source]
            continue
        if k not in DEFAULTS:
            near = difflib.get_close_matches(str(k), list(DEFAULTS), 1)
            raise ConfigError(
                "%s: unknown setting %r%s (see 'netlist_viewer "
                "config')" % (source, k, " - did you mean %s?" % near[0]
                              if near else ""))
        if v is None:
            continue
        cfg[k] = _coerce(source, k, v)
        keys.append(k)
        if cfg[k] != DEFAULTS[k]:
            changed.append(k)
    _check_tables(source, cfg)
    cfg.files.append((source, keys, changed))
    return cfg


def read_file(path):
    """A settings file as a dict: TOML, or YAML for .yaml / .yml (when
    that fails, the other format is tried; the error is that of the
    first)."""
    with io.open(path, "rb") as fh:
        text = fh.read().decode("utf-8", "replace")
    ext = os.path.splitext(path)[1].lower()
    order = [_read_toml, _read_yaml]
    if ext in (".yaml", ".yml"):
        order.reverse()
    try:
        return order[0](path, text)
    except ConfigError as e:
        first = e
    try:
        return order[1](path, text)
    except ConfigError:
        raise first


def _read_toml(path, text):
    try:
        return tomlmini.loads(text, path)
    except tomlmini.TomlError as e:
        raise ConfigError(str(e))


def _read_yaml(path, text):
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ConfigError(
            "%s is not valid YAML (%s).  Quote values with special "
            "characters, e.g. spice_delimiter: '&'" % (
                path, str(e).replace("\n", " ")))
    if not isinstance(data, dict):
        raise ConfigError("%s: expected a mapping of settings" % path)
    return data


def _check_tables(path, cfg):
    for key, form in _TABLES.items():
        v = cfg[key]
        if not isinstance(v, dict):
            raise ConfigError("%s: %s must be a table (%s)" % (path, key,
                                                             form))
        for k in v:
            if k in DEFAULTS:
                raise ConfigError(
                    "%s: the table %s contains the setting %r.  Settings "
                    "must come before the [%s] header: every line after "
                    "a [name] header belongs to that table" % (
                        path, key, k, key))
    for layer, ent in cfg["process_sigma"].items():
        ok = isinstance(ent, dict) and set(ent) <= set(("r", "c"))
        try:
            ok = ok and all(float(x) >= 0 for x in ent.values())
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ConfigError("%s: process_sigma %s must be like "
                              "{ r = 0.12, c = 0.06 }, got %r" % (
                                  path, layer, ent))
    from . import groups
    errs = groups.check(cfg)
    if errs:
        raise ConfigError("%s: %s" % (path, "; ".join(errs)))
    for key in GROUP_TABLES:
        cfg[key] = dict((str(k), groups.as_list(v))
                        for k, v in cfg[key].items())


def _coerce(path, key, v):
    """Give a value the type of its default.  YAML reads '1e-6' (no dot)
    as a string, so numbers are converted explicitly."""
    default = DEFAULTS[key]
    if key in CHOICES:
        for c in CHOICES[key]:
            if str(v).strip().lower() == c.lower():
                return c
        raise ConfigError("%s: %s must be one of %s, got %r" % (
            path, key, " / ".join(CHOICES[key]), v))
    try:
        if key in ("diff_tile", "struct_xy_scale"):
            if isinstance(v, str) and v.strip().lower() == "auto":
                return "auto"
            return float(v)
        if isinstance(default, bool):
            if isinstance(v, str):
                return v.strip().lower() in ("1", "true", "yes", "on")
            return bool(v)
        if isinstance(default, int):
            return int(float(v))
        if isinstance(default, float):
            return float(v)
        if isinstance(default, list):
            return [str(x) for x in (v if isinstance(v, list) else [v])]
        if isinstance(default, str):
            return str(v)
    except (TypeError, ValueError):
        raise ConfigError("%s: %s must be like %s, got %r" % (
            path, key, fmt_value(default), v))
    return v


def fmt_value(v, key=None):
    """A value as TOML text; regular expressions in single quotes."""
    if key in REGEX_KEYS and isinstance(v, str) and "'" not in v and \
            all(32 <= ord(ch) <= 126 for ch in v):
        return "'" + v + "'"
    if key in REGEX_KEYS and isinstance(v, list):
        return "[" + ", ".join(fmt_value(x, key) for x in v) + "]"
    return tomlmini.dump_value(v)


def _value_lines(key, v):
    """key = value, a long list over several lines."""
    one = "%s = %s" % (key, fmt_value(v, key))
    if not isinstance(v, list) or len(v) < 2 or (
            len(one) <= 76 and key != "layer_z_map"):
        return [one]
    return ["%s = [" % key] + ["    %s," % fmt_value(x, key)
                               for x in v] + ["]"]


def _comment(text, width=74):
    return ["# " + line for line in textwrap.wrap(text, width)]


def _example(key, indent="#   "):
    ex = EXAMPLES.get(key)
    if not ex:
        return []
    return ["# example:"] + [indent + line for line in ex]


FILE_HEADER = """\
# netlist_viewer settings (TOML)
#
# Every netlist_viewer command (analyze, diff, compare, stack, scale,
# config) reads this file automatically, so the settings are kept here
# instead of in a file given for every run.  Change a value below and run
# the program.
#
# Order, later wins:
#   1. built-in defaults
#   2. this file, <program>/config/config.toml
#      (environment variable NETLIST_VIEWER_CONFIG=PATH: read that file
#      instead; NETLIST_VIEWER_CONFIG=none: no automatic file)
#   3. -c FILE on the command line (TOML; YAML for .yaml / .yml names)
#   4. command line options (--vdd, --vss, --signal, --path, --z-map ...)
#
# A setting that is deleted or commented out takes its built-in default,
# so this file may also keep only the values you change.
# Every run writes OUT/run.toml with the input files and the settings in
# effect that differ from the defaults (merged layers, cap groups ...);
#   bin/netlist_viewer run OUT/run.toml       repeats that run (this file
#                                             is not read then)
#   bin/netlist_viewer config                 settings in effect, files read
#   bin/netlist_viewer config --write FILE    write a complete file like this
#                                             one with the values in effect
#   bin/netlist_viewer config --write FILE --defaults   ... with the defaults
#
# Simulations with scaled R / C: a [sim] table at the end of the file
# given with -c (decks, commands, measures, runner: local or bsub; see
# the README, Simulations): analyze -c FILE runs them (--sim none: not);
# config --write FILE --sim writes it with every key.  A file of its own
# (analyze --sim SIM.toml) works too.
#
# TOML in short:
#   text          key = "text"
#   regex         key = '(?i)^vdd\\w*$'   single quotes keep backslashes as
#                                        typed; in "..." write \\\\w
#   number        key = 0.5     key = 1e-6     key = 200
#   on / off      key = true    key = false    (lower case)
#   list          key = ["a", "b"]   (may span lines, trailing comma ok)
#   table         a [name] header; the key = value lines after it belong to
#                 the table (layer_map, layer_merge, cap_groups,
#                 layer_colors, net_colors, process_sigma: at the end)
#   comment       # to the end of the line
"""


def toml_lines(cfg=None, mark_changed=False, commented=False, header=True):
    """A complete settings file: every setting with its explanation, an
    example, its default and its value in cfg (default: the defaults).
    The tables (layer_map, layer_merge ...) come last, as TOML requires.
    commented: a setting at its default is a comment (# key = value);
    header: the explanation of the file at the top."""
    cfg = DEFAULTS if cfg is None else cfg
    out = FILE_HEADER.rstrip("\n").split("\n") if header else []
    tables = []
    for key, default, help_text in SETTINGS:
        if key in SECTIONS:
            out += ["", "", "# " + "-" * 70, "# " + SECTIONS[key],
                    "# " + "-" * 70]
        out.append("")
        if isinstance(default, dict):
            tables.append((key, default, help_text))
            out.append("# %s: a table, see [%s] at the end of this file" %
                       (key, key))
            continue
        out += _comment(help_text)
        out += _example(key)
        dline = "# default: %s" % fmt_value(default, key)
        if mark_changed and cfg[key] != default:
            dline += "      <-- changed"
        out.append(dline)
        lines = _value_lines(key, cfg[key])
        if commented and cfg[key] == default:
            lines = ["# " + x for x in lines]
        out += lines
    out += ["", "", "# " + "=" * 70,
            "# Tables.  Every key = value line after a [name] header "
            "belongs to that",
            "# table, so the tables come last: put other settings above "
            "them.",
            "# " + "=" * 70]
    tables.sort(key=lambda t: TABLE_ORDER.index(t[0]))
    for key, default, help_text in tables:
        out.append("")
        out += _comment(help_text)
        out += _example(key)
        dline = "# default: empty"
        if mark_changed and cfg[key] != default:
            dline += "      <-- changed"
        out.append(dline)
        out.append("# add entries below the header")
        out.append("[%s]" % key)
        for k, v in cfg[key].items():
            out.append("%s = %s" % (tomlmini.dump_key(k), fmt_value(
                v, "layer_z_map" if key in GROUP_TABLES else None)))
    out.append("")
    return out


def toml_text(cfg=None, mark_changed=False, commented=False, header=True):
    return "\n".join(toml_lines(cfg, mark_changed, commented, header))


class LayerMap(object):
    """Raw netlist layer name -> canonical name (identity when not
    listed)."""

    def __init__(self, mapping):
        self.raw = {}
        for canon, val in (mapping or {}).items():
            canon = str(canon)
            names = []
            if isinstance(val, dict):
                for side_val in val.values():
                    names += _as_list(side_val)
            else:
                names += _as_list(val)
            for nm in names:
                if nm == canon:
                    continue
                old = self.raw.get(nm)
                if old is not None and old != canon:
                    raise ConfigError(
                        "layer_map: layer %r is mapped to both %r and %r"
                        % (nm, old, canon))
                self.raw[nm] = canon

    def __call__(self, name):
        return self.raw.get(name, name)


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [str(v)]


def setting_help(key):
    """Help text of a setting (one line), '' if unknown."""
    for k, _, h in SETTINGS:
        if k == key:
            return " ".join(h.split())
    return ""
