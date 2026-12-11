"""Run files: the inputs, options and settings of a run as TOML.

Every analyze, diff, compare and scale run writes run.toml into its
output folder: absolute paths of the netlists, pos, structure and z map
files, the options and every setting that differs from the built-in
defaults (layer_merge, cap_groups, layer_map ... included).  Run it again
with

    netlist_viewer run OUT/run.toml [-o OTHER_OUT]

The file is self-contained: read_program_config = false, so
config/config.toml of the program is not read (its values are in the
file).  Edit the file to change paths, options or settings.  A comparison
file (compare.toml) has the same layout; compare reads both.

    command = "compare"          analyze, diff, compare or scale
    out = "/abs/out"             output folder (-o of run overrides it)
    read_program_config = false  true: config/config.toml first
    config = "common.toml"       optional settings file of every netlist
    title = ""   base = "A"   mode = "version"     (compare)
    [options]                    command line options (see --help)
    [settings]                   settings of every netlist
    [settings.layer_merge]       a table setting
    [[dataset]]                  one per netlist
    name = "A"   netlist = "/abs/a.sp"   pos = "/abs/a.pos"
    format = "spice"   structure = "/abs/a.cap"   z_map = "none"
    net_map = []   pin_map = []  (compare)   config = "own.toml"
    [dataset.settings]           settings of this netlist only, read
                                 after [settings]
    [sim]                        simulations of every netlist (see
                                 simrun.py; also the [sim] of config)

Paths are relative to the file unless absolute; "none" means no file
(no automatic search next to the netlist either).
"""

import copy
import io
import os
import time
from collections import OrderedDict

from . import config as config_mod
from . import tomlmini

RUN_NAME = "run.toml"
COMMANDS = ("analyze", "diff", "compare", "scale")
TOP_KEYS = ("command", "out", "read_program_config", "config", "title",
            "base", "mode", "options", "settings", "dataset", "sim")
DATASET_KEYS = ("name", "netlist", "pos", "format", "structure", "config",
                "z_map", "net_map", "pin_map", "settings")
FILE_KEYS = ("netlist", "pos", "structure", "config", "z_map")
VIEW_OPTIONS = (("net", ""), ("view_net", ""), ("bbox", ""), ("layers", ""),
                ("min_share", 0.0), ("vdd", ""), ("vss", ""),
                ("signal", ""), ("path", []))
SIM_OPTIONS = (("sim", ""), ("sim_run", "wait"))
OPTIONS = {
    "analyze": VIEW_OPTIONS + SIM_OPTIONS,
    "diff": VIEW_OPTIONS + SIM_OPTIONS,
    "compare": VIEW_OPTIONS + (("no_3d", False),) + SIM_OPTIONS,
    "scale": (("whatif", ""), ("r", []), ("c", []), ("g", []),
              ("cc", []), ("cg", []), ("verify", False)),
}
NONE = "none"


class RunFileError(Exception):
    pass


def is_none(v):
    return isinstance(v, str) and v.strip().lower() == NONE


# ------------------------------------------------------------- reading
def read(path):
    """A run file or comparison file as a dict: path, command (None for a
    comparison file without it), out, program_config, config, title,
    base, mode, options, settings, datasets [{name, netlist, pos, format,
    structure, config, z_map, net_map, pin_map, settings}].  File paths
    are absolute; "none" stays "none"."""
    with io.open(path, "rb") as fh:
        text = fh.read().decode("utf-8", "replace")
    try:
        data = tomlmini.loads(text, path)
    except tomlmini.TomlError as e:
        raise RunFileError(str(e))
    for k in data:
        if k not in TOP_KEYS:
            raise RunFileError("%s: unknown key %r (known: %s)" % (
                path, k, ", ".join(TOP_KEYS)))
    base_dir = os.path.dirname(os.path.abspath(path))

    def rel(p):
        if p is None or p == "":
            return None
        p = str(p)
        if is_none(p):
            return NONE
        p = os.path.expanduser(p)
        return p if os.path.isabs(p) else os.path.normpath(
            os.path.join(base_dir, p))
    cmd = data.get("command")
    if cmd is not None and cmd not in COMMANDS:
        raise RunFileError("%s: command must be one of %s, got %r" % (
            path, ", ".join(COMMANDS), cmd))
    opts = data.get("options") or {}
    if not isinstance(opts, dict):
        raise RunFileError("%s: options must be a table" % path)
    known = dict(OPTIONS.get(cmd or "compare", ()))
    for k in opts:
        if k not in known:
            raise RunFileError("%s: unknown option %r for %s (known: %s)" % (
                path, k, cmd or "compare", ", ".join(sorted(known))))
    st = data.get("settings") or {}
    if not isinstance(st, dict):
        raise RunFileError("%s: settings must be a table" % path)
    ds = data.get("dataset") or []
    if not isinstance(ds, list) or not ds:
        raise RunFileError("%s: needs [[dataset]] tables (one per netlist)"
                           % path)
    out = []
    for k, d in enumerate(ds):
        if not isinstance(d, dict):
            raise RunFileError("%s: dataset %d is not a table" % (path, k + 1))
        for key in d:
            if key not in DATASET_KEYS:
                raise RunFileError("%s: dataset %d: unknown key %r (known: "
                                   "%s)" % (path, k + 1, key,
                                            ", ".join(DATASET_KEYS)))
        if not d.get("netlist"):
            raise RunFileError("%s: dataset %d has no netlist" % (path, k + 1))
        dst = d.get("settings") or {}
        if not isinstance(dst, dict):
            raise RunFileError("%s: dataset %d: settings must be a table"
                               % (path, k + 1))
        e = {"name": str(d.get("name") or "") or os.path.splitext(
            os.path.basename(str(d["netlist"])))[0],
            "format": d.get("format") or None,
            "net_map": _as_list(d.get("net_map")),
            "pin_map": _as_list(d.get("pin_map")),
            "settings": dst}
        for key in FILE_KEYS:
            e[key] = rel(d.get(key))
        out.append(e)
    names = [d["name"] for d in out]
    if len(set(names)) != len(names):
        raise RunFileError("%s: dataset names must differ: %s" % (
            path, ", ".join(names)))
    prog = data.get("read_program_config", True)
    if not isinstance(prog, bool):
        raise RunFileError("%s: read_program_config must be true or false"
                           % path)
    return {"path": os.path.abspath(path), "command": cmd,
            "out": rel(data.get("out")), "program_config": prog,
            "config": rel(data.get("config")),
            "title": str(data.get("title") or ""), "base": data.get("base"),
            "mode": data.get("mode"), "options": opts, "settings": st,
            "datasets": out,
            "sim_file": os.path.abspath(path) if isinstance(
                data.get("sim"), dict) and data["sim"].get("deck") else None}


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [str(v)]


def option(run, key):
    """An option of a run file; "" and missing as None."""
    v = run["options"].get(key)
    return None if v == "" or v == [] else v


# ------------------------------------------------------------- writing
def changed(cfg):
    """The settings of cfg that differ from the built-in defaults."""
    return OrderedDict((k, copy.deepcopy(cfg[k]))
                       for k, _, _ in config_mod.SETTINGS
                       if cfg[k] != config_mod.DEFAULTS[k])


def _setting_lines(prefix, d):
    out, tables = [], []
    for k, v in d.items():
        if isinstance(config_mod.DEFAULTS[k], dict):
            tables.append((k, v))
        else:
            out += config_mod._value_lines(k, v)
    for k, v in tables:
        out += ["", "[%s.%s]" % (prefix, k)]
        rx = "layer_z_map" if k in config_mod.GROUP_TABLES else None
        for kk, vv in v.items():
            out.append("%s = %s" % (tomlmini.dump_key(kk),
                                    config_mod.fmt_value(vv, rx)))
    return out


def _path(p):
    if p is None or p == "":
        return NONE
    if is_none(p):
        return NONE
    return os.path.abspath(str(p))


def text(command, out, datasets, settings, options, title="", base=None,
         mode=None):
    """The run file.  datasets: [{name, netlist, pos, format, structure,
    z_map, net_map, pin_map}]; settings: per dataset the settings that
    differ from the defaults (changed(cfg)): the values equal in every
    dataset go to [settings], the others to the dataset."""
    common = OrderedDict()
    if settings:
        for k, v in settings[0].items():
            if all(k in s and s[k] == v for s in settings[1:]):
                common[k] = v
    lines = [
        "# netlist_viewer run file, written by '%s' on %s" % (
            command, time.strftime("%Y-%m-%d %H:%M:%S")),
        "#",
        "# Run it again with the same inputs and settings:",
        "#   netlist_viewer run %s" % os.path.join(os.path.abspath(out),
                                                    RUN_NAME),
        "#   (-o DIR writes into another folder)",
        "# Edit it to change files, options or settings ([settings]: every",
        "# netlist, [dataset.settings]: one netlist; layer_merge, cap_groups",
        "# ... as [settings.layer_merge] tables).  The settings here are",
        "# those that differ from the built-in defaults; config/config.toml",
        "# of the program is not read (read_program_config = false).",
        "# 'none': no file (no automatic search next to the netlist).",
        "",
        "command = %s" % tomlmini.dump_value(command),
        "out = %s" % tomlmini.dump_value(os.path.abspath(out)),
        "read_program_config = false"]
    if title:
        lines.append("title = %s" % tomlmini.dump_value(title))
    if command == "compare":
        lines.append("base = %s" % tomlmini.dump_value(str(base)))
        lines.append("mode = %s" % tomlmini.dump_value(mode or "version"))
    lines += ["", "[options]"]
    for k, default in OPTIONS[command]:
        v = options.get(k)
        if v is None:
            v = default
        if isinstance(default, list):
            v = [str(x) for x in (v or [])]
        elif isinstance(default, bool):
            v = bool(v)
        elif isinstance(default, float):
            v = float(v)
        else:
            v = str(v)
        lines.append("%s = %s" % (k, tomlmini.dump_value(v)))
    lines += ["", "# settings of every netlist", "[settings]"]
    lines += _setting_lines("settings", common)
    for k, d in enumerate(datasets):
        lines += ["", "[[dataset]]",
                  "name = %s" % tomlmini.dump_value(str(d["name"])),
                  "netlist = %s" % tomlmini.dump_value(_path(d["netlist"]))]
        if d.get("format"):
            lines.append("format = %s" % tomlmini.dump_value(d["format"]))
        for key in ("pos", "structure", "z_map"):
            lines.append("%s = %s" % (key, tomlmini.dump_value(
                _path(d.get(key)))))
        if command == "compare":
            for key in ("net_map", "pin_map"):
                lines.append("%s = %s" % (key, config_mod.fmt_value(
                    list(d.get(key) or []), "layer_z_map")))
        own = OrderedDict((kk, v) for kk, v in (
            settings[k] if settings else {}).items() if kk not in common)
        if own:
            lines += ["[dataset.settings]"] + _setting_lines(
                "dataset.settings", own)
    return "\n".join(lines) + "\n"


def write(out, command, datasets, settings, options, title="", base=None,
          mode=None):
    """OUT/run.toml; returns its path."""
    p = os.path.join(out, RUN_NAME)
    t = text(command, out, datasets, settings, options, title, base, mode)
    with io.open(p, "w", encoding="ascii", errors="backslashreplace",
                 newline="\n") as f:
        f.write(t)
    return p
