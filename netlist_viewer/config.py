"""Configuration file (YAML) and layer mapping.

Every setting, its default value and its meaning is listed in SETTINGS.
A configuration file only needs the keys that differ from the defaults;
'netlist_viewer config -c FILE' prints all values in effect.
"""

import copy
import textwrap

import yaml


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
     "process ranking: per layer overrides, e.g. {M1: {r: 0.12, c: "
     "0.06}, VIA1: {r: 0.2}}"),
    ("process_exact", True,
     "process ranking: also recompute the delay exactly with the "
     "resistance of each layer scaled (the linear value is first order)"),
    # ---- version diff -------------------------------------------------
    ("diff_tile", "auto",
     "diff: tile size in um for the region map of the delay difference, "
     "or auto (about 24 tiles across the net)"),
    # ---- structure / 3D view ------------------------------------------
    ("struct_xy_scale", "auto",
     "structure file x/y unit in um (e.g. 0.001 when the file is in nm), "
     "or auto: chosen so that the structure matches the netlist extent"),
    ("struct_z_scale", 1.0,
     "structure file z unit in um (stack z values and explicit z in "
     "boxes / poly)"),
    ("struct_margin", 1.0,
     "3D view: structure shapes within this distance (um) of the viewed "
     "nets are included"),
    ("view_nets", 3,
     "3D view: number of nets embedded when --view-net is not given (the "
     "slowest signal nets)"),
    ("view_sinks", 4,
     "3D view: per arc, the per-element data of this many sinks (the "
     "slowest) is embedded"),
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
    # ---- signal paths ---------------------------------------------------
    ("signal_paths", [],
     "signal paths (input net -> output net through the devices) shown "
     "in the 3D view, e.g. ['I:ZN']; empty: every input port net to the "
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
     "canonical_name: [raw layer names]; maps netlist layer names (SPF "
     "LAYER_MAP or .pos names) to one canonical name, which is looked up "
     "in the structure stack.  The netlist_cmp form canonical: {a: [...], "
     "b: [...]} is accepted too.  A raw name that is not listed maps to "
     "itself"),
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
     "ground_z), e.g. '^(NSUB|PSUB|NWELL)$'"),
]
DEFAULTS = dict((k, v) for k, v, _ in SETTINGS)
HELP = dict((k, h) for k, _, h in SETTINGS)


class Config(dict):
    """Settings in effect.  path: file read (or None); file_keys: keys set
    by that file."""
    path = None
    file_keys = ()


def load(path=None):
    cfg = Config(copy.deepcopy(DEFAULTS))
    cfg.path = path
    cfg.file_keys = []
    if path:
        try:
            with open(path, "r") as fh:
                data = yaml.safe_load(fh) or {}
        except yaml.YAMLError as e:
            raise ConfigError(
                "%s is not valid YAML (%s).  Quote values with special "
                "characters, e.g. spice_delimiter: '&'" % (
                    path, str(e).replace("\n", " ")))
        if not isinstance(data, dict):
            raise ConfigError("%s: expected a mapping of settings" % path)
        for k, v in data.items():
            if k not in DEFAULTS:
                raise ConfigError("%s: unknown setting %r (see "
                                  "'netlist_viewer config')" % (path, k))
            if v is not None:
                cfg[k] = _coerce(path, k, v)
                cfg.file_keys.append(k)
    if not isinstance(cfg["layer_map"], dict):
        raise ConfigError("layer_map must be a mapping "
                          "(canonical: [raw names])")
    if not isinstance(cfg["process_sigma"], dict):
        raise ConfigError("process_sigma must be a mapping "
                          "(layer: {r: x, c: y})")
    return cfg


def _coerce(path, key, v):
    """Give a value the type of its default.  YAML reads '1e-6' (no dot)
    as a string, so numbers are converted explicitly."""
    default = DEFAULTS[key]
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


def fmt_value(v):
    """A value as YAML text, quoted where needed ('&', regexes, '0')."""
    text = yaml.safe_dump(v, default_flow_style=True, width=1 << 20)
    return text.split("\n...")[0].strip()


def settings_lines(cfg, comments=True):
    """All settings as YAML lines with their values in effect; a value
    that differs from the default says so."""
    out = []
    for key, default, help_text in SETTINGS:
        if comments:
            out += ["# " + line for line in textwrap.wrap(help_text, 72)]
        line = "%s: %s" % (key, fmt_value(cfg[key]))
        if cfg[key] != default:
            line += "   # default: %s" % fmt_value(default)
        out.append(line)
        if comments:
            out.append("")
    return out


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
