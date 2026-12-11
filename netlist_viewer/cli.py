"""Command line interface.

  netlist_viewer analyze NETLIST [-s STRUCT] [-c CFG] [-o OUT] ...
  netlist_viewer diff A B [-s STRUCT] [-c CFG] [-o OUT] ...
  netlist_viewer compare COMPARE.toml | NETLIST NETLIST ... [-o OUT] ...
  netlist_viewer run OUT/run.toml [-o OUT2]   (again, from the run file)
  netlist_viewer stack STRUCT [--netlist N] [-o layer_map.toml]
  netlist_viewer config [-c CFG] [--write FILE [--defaults]]

Settings: config/config.toml of the program is read by every command,
then -c CFG (see config.py).  Every analyze, diff, compare and scale run
writes OUT/run.toml: absolute paths, options and settings to run it again
(see runfile.py).  Without --pos / -s the .pos and .cap (structure) file
next to the netlist are taken: the one with the netlist's name, else the
only one in its folder; "none" for no file.
  netlist_viewer synth -o DIR [--loads N]
"""

import argparse
import io
import os
import re
import shutil
import sys
import time

from . import config as config_mod
from . import runfile
from .compare import CompareError
from .groups import GroupError
from .netlist import ParseError, read_netlist
from .runfile import RunFileError
from .simrun import SimError
from .scale import ScaleError
from .structure import StructureError, auto_xy_scale, read_structure


def command():
    """How this program was started: the launcher path, or python -m."""
    return os.environ.get("NETLIST_VIEWER_BIN") or "python -m netlist_viewer"


def _log(msg):
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def _load_cfg(args):
    """Settings: defaults, config/config.toml, -c FILE (a run file: its
    settings, args.run_settings, and maybe no config/config.toml); the
    files read are logged with the settings they change.  cfg.recorded:
    the settings for the run file (before the command line options)."""
    if runfile.is_none(getattr(args, "config", None)):
        args.config = None
    cfg = config_mod.load(getattr(args, "config", None),
                          auto=getattr(args, "program_config", True),
                          extra=getattr(args, "run_settings", None) or ())
    for path, _, changed in cfg.files:
        _log("settings %s: %s" % (path, (
            "%d changed (%s)" % (len(changed), ", ".join(changed))
            if changed else "all defaults")))
    cfg.recorded = runfile.changed(cfg)
    return cfg


# ---- input files next to the netlist ------------------------------------
def _next_to(netlist, ext, what, opt):
    """The file with extension ext for a netlist: the one with the
    netlist's name, else the only *ext file in its folder (none or more
    than one: no file)."""
    d = os.path.dirname(os.path.abspath(netlist))
    try:
        names = sorted(f for f in os.listdir(d) if f.lower().endswith(ext)
                       and os.path.isfile(os.path.join(d, f)))
    except OSError:
        return None
    bn = os.path.basename(netlist)
    for cand in (os.path.splitext(bn)[0] + ext, bn + ext):
        for f in names:
            if f.lower() == cand.lower():
                p = os.path.join(d, f)
                _log("%s: %s %s (same name)" % (bn, what, p))
                return p
    if len(names) == 1:
        p = os.path.join(d, names[0])
        _log("%s: %s %s (the only %s file in the folder)" % (bn, what, p, ext))
        return p
    if names:
        _log("%s: %d %s files in %s, none taken (give %s)" % (
            bn, len(names), ext, d, opt))
    return None


def _inputs(netlist, pos, structure, fmt):
    """(pos, structure, format) of a netlist: as given, "none" for no
    file, else found next to it (_next_to: .pos of a SPICE netlist, .cap
    structure file).  pos "" means no pos file."""
    from .netlist import detect_format
    if not os.path.isfile(netlist):
        raise ParseError("%s: no such file" % netlist)
    fmt = fmt or detect_format(netlist)
    if runfile.is_none(pos):
        pos = ""
    elif not pos and fmt == "spice":
        pos = _next_to(netlist, ".pos", "pos", "--pos") or ""
    if runfile.is_none(structure):
        structure = None
    elif not structure:
        structure = _next_to(netlist, ".cap", "structure", "-s")
    return pos, structure, fmt


def _write_run(args, out, cmd, datasets, settings, title="", base=None,
               mode=None):
    """OUT/run.toml (runfile.py)."""
    opts = {}
    for k, _ in runfile.OPTIONS[cmd]:
        v = getattr(args, k, None)
        if k in ("whatif", "sim") and v and not runfile.is_none(v):
            v = os.path.abspath(v)
        opts[k] = v
    p = runfile.write(out, cmd, datasets, settings, opts, title=title,
                      base=base, mode=mode)
    _log("wrote %s: run it again with  %s run %s" % (p, command(), p))
    return p


def _bbox(text):
    if not text:
        return None
    try:
        v = [float(x) for x in text.split(",")]
    except ValueError:
        v = []
    if len(v) != 4:
        raise SystemExit("--bbox needs x1,y1,x2,y2 (um)")
    return (min(v[0], v[2]), min(v[1], v[3]), max(v[0], v[2]),
            max(v[1], v[3]))


def _net_extent(nls):
    import numpy as np
    xs, ys = [], []
    for nl in nls:
        m = np.isfinite(nl.node_x) & np.isfinite(nl.node_y)
        if m.any():
            xs += [nl.node_x[m].min(), nl.node_x[m].max()]
            ys += [nl.node_y[m].min(), nl.node_y[m].max()]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _load_structure(path, cfg, nls):
    if not path:
        return None, []
    t = time.time()
    st = read_structure(path)
    notes = []
    sc = cfg["struct_xy_scale"]
    if sc == "auto":
        sc = auto_xy_scale(st, _net_extent(nls))
        notes.append("structure x/y unit chosen automatically: %g um "
                     "(set struct_xy_scale to override)" % sc)
    st.xy_scale = float(sc)
    st.z_scale = float(cfg["struct_z_scale"])
    st.own_z = cfg["struct_layer_z"] == "own"
    _log("read %s (%.1f s)" % (st.summary(), time.time() - t))
    for w in st.warnings:
        _log("  warning: " + w)
    for w in st.notes:
        _log("  " + w)
    return st, notes + ["structure: " + st.summary()] + \
        ["structure warning: " + w for w in st.warnings] + \
        ["structure: " + w for w in st.notes]


def _read(path, cfg, pos=None, fmt=None):
    t = time.time()
    nl = read_netlist(path, cfg, pos=pos, fmt=fmt)
    _log("read %s (%.1f s)" % (nl.summary(), time.time() - t))
    for w in nl.warnings[:10]:
        _log("  warning: " + w)
    return nl


def _analyze(nl, layers, cfg, net_re):
    import re
    from .analysis import analyze_netlist
    from .layers import ResClasses
    rc = ResClasses(nl, layers)
    nets = sorted(nl.detailed_nets)
    if net_re:
        rx = re.compile(net_re)
        nets = [n for n in nets if rx.search(nl.nets[n])]
    t = time.time()
    last = [t]

    def prog(k, n, nr):
        now = time.time()
        if now - last[0] > 5 or k == n:
            _log("  %d / %d nets (%.0f s)" % (k, n, now - t))
            last[0] = now
    res, idx = analyze_netlist(nl, layers, rc, cfg, nets=nets, progress=prog)
    return {"nl": nl, "rc": rc, "layers": layers, "results": res,
            "idx": idx}


def _sim_file(args, cfg=None):
    """One file for the settings and the simulations: before the
    settings (cfg None), a --sim file with settings in it is also the
    settings file when -c is not given; after them, the [sim] table of
    the -c file is the simulation file when --sim is not given."""
    sim = getattr(args, "sim", None)
    if cfg is None:
        if sim and not runfile.is_none(sim) and not getattr(
                args, "config", None) and os.path.isfile(sim):
            from . import simrun
            keys = simrun.top_keys(sim)
            if "sim" in keys and len(keys) > 1:
                args.config = sim
                _log("settings: the file of --sim, %s" % sim)
        return
    c = getattr(args, "config", None)
    if sim or not c:
        return
    if any(os.path.abspath(f) == os.path.abspath(c) for f in
           cfg.sim_files):
        args.sim = c
        _log("sim: the [sim] table of %s (--sim none: no simulations)" % c)


def _compare_sim(args, m, cfg):
    """The simulation file of a comparison: --sim (none: no
    simulations), else the [sim] table of the comparison file, else that
    of its settings file (config = / -c)."""
    sim = getattr(args, "sim", None)
    if sim:
        return None if runfile.is_none(sim) else os.path.abspath(sim)
    if m.get("sim_file"):
        _log("sim: the [sim] table of %s (--sim none: no simulations)" %
             m["sim_file"])
        return m["sim_file"]
    c = m.get("config")
    if c and not runfile.is_none(c) and any(
            os.path.abspath(f) == os.path.abspath(c) for f in
            cfg.sim_files):
        _log("sim: the [sim] table of %s (--sim none: no simulations)" % c)
        return os.path.abspath(c)
    return None


def _sim_page(data, sims, out, files, base=0):
    """data["sims"] of a page with several netlists; with two or more
    simulated netlists also sim_compare.csv (added to files) and a
    side-by-side section.  base = the dataset index the differences are
    taken against.  Returns the summary text."""
    if not sims:
        return ""
    from . import simrun
    data["sims"] = sims
    text = "".join("\n".join(simrun.summary_lines(x)) + "\n" for x in sims)
    if len(sims) > 1:
        b = next((i for i, x in enumerate(sims) if x["ds"] == base), 0)
        files += simrun.write_compare_csv(out, sims, b)
        text += "\n".join(simrun.compare_lines(sims, b)) + "\n"
    return text


def cmd_analyze(args):
    from . import report, viewer
    from .layers import Layers
    _sim_file(args)
    cfg = _load_cfg(args)
    _sim_file(args, cfg)
    args.pos, args.structure, args.format = _inputs(
        args.netlist, args.pos, args.structure, args.format)
    _apply_roles(cfg, args)
    nl = _read(args.netlist, cfg, args.pos, args.format)
    st, notes = _load_structure(args.structure, cfg, [nl])
    layers = Layers([nl], cfg, st)
    if layers.unknown_z:
        notes.append("layers without z in the structure stack: " +
                     ", ".join("%s (%s)" % (c, layers.z_src.get(c, ""))
                               for c in layers.unknown_z))
    run = _analyze(nl, layers, cfg, args.net)
    out = args.out
    if not os.path.isdir(out):
        os.makedirs(out)
    files = report.write_tables(out, run)
    _write_layers_debug(out, layers, st, cfg, [run])
    sim = None
    if getattr(args, "sim", None) and not runfile.is_none(args.sim):
        args.sim = os.path.abspath(args.sim)
        sims, sfiles = _simulate(args.sim, [(
            "A", args.netlist, run, cfg, args.format)], out, args)
        sim = sims[0]
        files += sfiles
    spec = viewer.ViewSpec(args.view_net, _bbox(args.bbox),
                           set(args.layers.split(",")) if args.layers
                           else None, args.min_share)
    data = viewer.build([("A", run)], cfg, spec, st,
                        title=args.title or os.path.basename(args.netlist),
                        inputs=[args.netlist, args.structure or ""])
    text = report.summary_text([("A", run)], cfg, extra=notes,
                               checks=data["quality"])
    if sim is not None:
        from . import simrun
        data["sim"] = sim
        text += "\n".join(simrun.summary_lines(sim)) + "\n"
    data["meta"]["summary"] = text
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    _report_checks(data["quality"])
    html = os.path.join(out, "index.html")
    n = viewer.write_html(html, data)
    _log("wrote %s (%.1f MB), summary.txt and %d CSV tables in %s" % (
        html, n / 1e6, len(files), out))
    _write_run(args, out, "analyze", [{
        "name": "A", "netlist": args.netlist, "pos": args.pos,
        "format": args.format, "structure": args.structure,
        "z_map": args.z_map}], [cfg.recorded], title=args.title or "")
    return 0


def _simulate(sim, items, out, args):
    """The simulations (simrun.py) of one or more netlists: items =
    [(label, netlist, run, cfg, format)].  The jobs of all netlists run
    together (one LSF queue); every netlist takes the decks that include
    it (with several netlists, one without a deck is left out).  Returns
    ([page data with ds = the item index], CSV files: <label>_sim_*.csv
    with several netlists)."""
    from . import simrun
    t = time.time()
    many = len(items) > 1
    mode = getattr(args, "sim_run", None) or "wait"
    sets, jobs = [], []
    for k, (label, netlist, run, cfg, fmt) in enumerate(items):
        pre = "sim %s:" % label if many else "sim:"

        def log(msg, pre=pre):
            _log(pre + msg[4:] if msg.startswith("sim:") else msg)
        try:
            spec = simrun.read_spec(sim, os.path.abspath(netlist), log)
        except simrun.SimError as e:
            if many and "no deck includes" in str(e):
                _log("%s no deck includes %s: not simulated" % (
                    pre, netlist))
                continue
            raise
        log("sim: %s, runner %s, %d decks, measures %s" % (
            sim, spec["runner"], len(spec["decks"]), ", ".join(
                m["name"] for m in spec["measures"])))
        ctx = simrun.Ctx(run["nl"], run["rc"], run["layers"], cfg, fmt)
        knobs = simrun.make_knobs(spec, ctx, log)
        points, js = simrun.plan(spec, ctx, knobs, netlist, log)
        nv = len(spec["verify"])
        log("sim: %d knobs x %d factors%s, %d decks: %d jobs (work %s)" % (
            len(knobs), len(spec["factors"]), " + %d what-if file%s" % (
                nv, "s" if nv > 1 else "") if nv else "",
            len(spec["decks"]), len(js), simrun.work_dir(spec, netlist)))
        sets.append((k, label, spec, ctx, knobs, points, js, log))
        jobs += js
    if not sets:
        _log("sim: no netlist has a deck (a deck includes the netlist it "
             "is for, or has @NETLIST@)")
        return [], []
    if many:
        _log("sim: %d jobs of %d netlists" % (len(jobs), len(sets)))
    simrun.run_jobs(sets[0][2], jobs, mode, _log)
    out_data, files = [], []
    for k, label, spec, ctx, knobs, points, js, log in sets:
        simrun.point_values(points, js, spec)
        earcs = simrun.elmore_arcs(spec, ctx, log)
        data, rows = simrun.summarize(spec, ctx, knobs, points, js, earcs)
        data["ds"] = k
        if many:
            data["label"] = label
        files += simrun.write_csv(out, data, rows, prefix=(
            label + "_") if many else "")
        log("sim: %s" % ", ".join("%d %s" % (v, n) for n, v in sorted(
            data["jobs"].items())))
        out_data.append(data)
    _log("sim: done (%.0f s)" % (time.time() - t))
    return out_data, files


def cmd_fakesim(args):
    from . import fakesim
    return fakesim.main(args.rest)


def cmd_diff(args):
    from . import report, viewer
    from .diff import diff_runs
    from .layers import Layers
    _sim_file(args)
    cfg = _load_cfg(args)
    _sim_file(args, cfg)
    # one structure for both: -s, else the one next to A, else next to B
    s0 = args.structure
    args.a_pos, st_a, args.a_format = _inputs(args.a, args.a_pos, s0,
                                              args.a_format)
    args.b_pos, st_b, args.b_format = _inputs(args.b, args.b_pos,
                                              st_a or s0, args.b_format)
    args.structure = st_a or st_b
    _apply_roles(cfg, args)
    na = _read(args.a, cfg, args.a_pos, args.a_format)
    nb = _read(args.b, cfg, args.b_pos, args.b_format)
    st, notes = _load_structure(args.structure, cfg, [na, nb])
    layers = Layers([na, nb], cfg, st)
    if layers.unknown_z:
        notes.append("layers without z in the structure stack: " +
                      ", ".join("%s (%s)" % (c, layers.z_src.get(c, ""))
                                for c in layers.unknown_z))
    ra = _analyze(na, layers, cfg, args.net)
    rb = _analyze(nb, layers, cfg, args.net)
    t = time.time()
    d = diff_runs(ra, rb, cfg)
    _log("diff: %d matched arcs (%.1f s)" % (len(d["arcs"]), time.time() - t))
    from . import compare
    for r in (ra, rb):
        r["cfg"] = cfg
        r["structure"] = st
    cdata, cmp = compare.build([ra, rb], ["A", "B"], 0, "version",
                               [cfg, cfg], [None, None], [None, None],
                               cfg["compare_detail_nets"])
    out = args.out
    if not os.path.isdir(out):
        os.makedirs(out)
    files = report.write_tables(out, ra, "A") + \
        report.write_tables(out, rb, "B") + report.write_diff(out, d) + \
        compare.write_csv(out, cmp)
    sims = []
    if getattr(args, "sim", None) and not runfile.is_none(args.sim):
        args.sim = os.path.abspath(args.sim)
        sims, sf = _simulate(args.sim, [
            ("A", args.a, ra, cfg, args.a_format),
            ("B", args.b, rb, cfg, args.b_format)], out, args)
        files += sf
    _write_layers_debug(out, layers, st, cfg, [ra, rb])
    spec = viewer.ViewSpec(args.view_net, _bbox(args.bbox),
                           set(args.layers.split(",")) if args.layers
                           else None, args.min_share)
    data = viewer.build([("A", ra), ("B", rb)], cfg, spec, st, diff=d,
                        title=args.title or "%s vs %s" % (
                            os.path.basename(args.a),
                            os.path.basename(args.b)),
                        inputs=[args.a, args.b, args.structure or ""],
                        compare=cdata)
    text = report.summary_text([("A", ra), ("B", rb)], cfg, diff=d,
                               extra=notes, checks=data["quality"])
    text += "\n" + "\n".join(compare.summary_lines(cmp, cdata)) + "\n"
    text += _sim_page(data, sims, out, files)
    data["meta"]["summary"] = text
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    _report_checks(data["quality"])
    html = os.path.join(out, "index.html")
    n = viewer.write_html(html, data)
    _log("wrote %s (%.1f MB), summary.txt and %d CSV tables in %s" % (
        html, n / 1e6, len(files), out))
    _write_run(args, out, "diff", [
        {"name": "A", "netlist": args.a, "pos": args.a_pos,
         "format": args.a_format, "structure": args.structure,
         "z_map": args.z_map},
        {"name": "B", "netlist": args.b, "pos": args.b_pos,
         "format": args.b_format, "structure": args.structure,
         "z_map": args.z_map}], [cfg.recorded, cfg.recorded],
        title=args.title or "")
    return 0


def _compare_inputs(args):
    """Datasets of a comparison: a comparison file (TOML) or netlists on
    the command line (with -s, -c and --name for all of them)."""
    from .compare import read_manifest
    if len(args.inputs) == 1 and args.inputs[0].lower().endswith(".toml"):
        m = read_manifest(args.inputs[0])
        if args.config:
            m["config"] = args.config
        for d in m["datasets"]:
            if args.structure and not d["structure"]:
                d["structure"] = args.structure
            if args.z_map and not d["z_map"]:
                d["z_map"] = args.z_map
        # [options] of the file where the command line gives none
        for k, _ in runfile.OPTIONS["compare"]:
            v = runfile.option(m, k)
            if v is not None and not getattr(args, k, None):
                setattr(args, k, v)
    else:
        if len(args.inputs) < 2:
            raise CompareError("compare needs a comparison file (.toml) or "
                               "at least two netlists")
        names = [x.strip() for x in (args.name or "").split(",")
                 if x.strip()]
        if names and len(names) != len(args.inputs):
            raise CompareError("--name needs %d names" % len(args.inputs))
        ds = []
        seen = set()
        for k, path in enumerate(args.inputs):
            nm = names[k] if names else os.path.splitext(
                os.path.basename(path))[0]
            while nm in seen:
                nm += "_%d" % (k + 1)
            seen.add(nm)
            ds.append({"name": nm, "netlist": path, "pos": None,
                       "format": None, "structure": args.structure,
                       "config": None, "z_map": args.z_map, "net_map": [],
                       "pin_map": [], "settings": {}})
        m = {"title": "", "base": None, "mode": "version",
             "config": args.config, "program_config": True, "settings": {},
             "options": {}, "datasets": ds}
    if args.base:
        m["base"] = args.base
    if args.mode:
        m["mode"] = args.mode
    if args.title:
        m["title"] = args.title
    labels = [d["name"] for d in m["datasets"]]
    if m["base"] is None:
        m["base"] = labels[0]
    if str(m["base"]) not in labels:
        raise CompareError("base %s is not a dataset (%s)" % (
            m["base"], ", ".join(labels)))
    return m


def run_compare(args):
    """Read, analyze and match the netlists of a comparison.  Returns a
    dict: m (datasets), labels, base, cfgs, runs, sts (structures), notes,
    cdata (page data), cmp (tables)."""
    from . import compare
    from .layers import Layers
    m = _compare_inputs(args)
    labels = [d["name"] for d in m["datasets"]]
    base = labels.index(str(m["base"]))
    cfgs, nls, sts, lays, notes, recorded = [], [], [], [], [], []
    src = m.get("path") or "comparison file"
    for d in m["datasets"]:
        extra = []
        if m.get("settings"):
            extra.append(("%s: [settings]" % src, m["settings"]))
        if d["config"] and not runfile.is_none(d["config"]):
            extra.append(d["config"])
        if d["settings"]:
            extra.append(("%s: settings of %s" % (src, d["name"]),
                          d["settings"]))
        top = m["config"] if not runfile.is_none(m["config"]) else None
        cfg = config_mod.load(top, auto=m.get("program_config", True),
                              extra=extra)
        _log("%s: settings %s" % (d["name"], "; ".join(
            "%s (%s)" % (p, ", ".join(ch) if ch else "all defaults")
            for p, _, ch in cfg.files) or "built-in defaults"))
        recorded.append(runfile.changed(cfg))
        d["pos"], d["structure"], d["format"] = _inputs(
            d["netlist"], d["pos"], d["structure"], d["format"])
        a = argparse.Namespace(z_map=d["z_map"], vdd=args.vdd,
                               vss=args.vss, signal=args.signal,
                               path=args.path)
        _apply_roles(cfg, a)
        nl = _read(d["netlist"], cfg, d["pos"], d["format"])
        st, nt = _load_structure(d["structure"], cfg, [nl])
        notes += ["%s: %s" % (d["name"], x) for x in nt]
        cfgs.append(cfg)
        nls.append(nl)
        sts.append(st)
        lays.append(Layers([nl], cfg, st))
    # one layer list for all (base first): the same pair codes everywhere
    order, zinfo = [], {}
    for L in [lays[base]] + [x for k, x in enumerate(lays) if k != base]:
        for i, c in enumerate(L.names):
            if c not in zinfo:
                zinfo[c] = (float(L.zb[i]), float(L.zt[i]))
                order.append(c)
    order.sort(key=lambda c: (zinfo[c][0], zinfo[c][1], c))
    for L in lays:
        L.reorder(order, zinfo)
    runs = []
    for k, d in enumerate(m["datasets"]):
        _log("analyze %s" % d["name"])
        run = _analyze(nls[k], lays[k], cfgs[k], args.net)
        run["cfg"] = cfgs[k]
        run["structure"] = sts[k]
        runs.append(run)
    nmaps = [compare.renamer(d["net_map"], "%s net_map" % d["name"])
             for d in m["datasets"]]
    pmaps = [compare.renamer(d["pin_map"], "%s pin_map" % d["name"])
             for d in m["datasets"]]
    t = time.time()
    cdata, cmp = compare.build(runs, labels, base, m["mode"], cfgs, nmaps,
                               pmaps, cfgs[base]["compare_detail_nets"])
    _log("compare: %d nets in every netlist, %d nets in all (%.1f s)" % (
        len(cmp["matched"]), len(cmp["names"]), time.time() - t))
    for c in cdata["checks"]:
        _log("  " + (c if c.startswith("info:") else "CHECK " + c))
    return {"m": m, "labels": labels, "base": base, "cfgs": cfgs,
            "runs": runs, "sts": sts, "notes": notes, "cdata": cdata,
            "cmp": cmp, "recorded": recorded}


def cmd_compare(args):
    """Several netlists against a base: versions of one layout or one
    design in other processes (see compare.py)."""
    from . import compare, report, viewer
    r = run_compare(args)
    m, labels, base, cfgs = r["m"], r["labels"], r["base"], r["cfgs"]
    runs, sts, notes = r["runs"], r["sts"], r["notes"]
    cdata, cmp = r["cdata"], r["cmp"]
    out = args.out
    if not os.path.isdir(out):
        os.makedirs(out)
    files = []
    for k, run in enumerate(runs):
        files += report.write_tables(out, run, labels[k])
    files += compare.write_csv(out, cmp)
    sims = []
    args.sim = _compare_sim(args, m, cfgs[base])
    if args.sim:
        sims, sf = _simulate(args.sim, [
            (labels[k], d["netlist"], runs[k], cfgs[k], d["format"])
            for k, d in enumerate(m["datasets"])], out, args)
        files += sf
    _write_layers_debug(out, None, None, runs=runs, labels=labels)
    # 3D: the same nets in every netlist, the largest delay changes first
    spec = viewer.ViewSpec(args.view_net, _bbox(args.bbox),
                           set(args.layers.split(",")) if args.layers
                           else None, args.min_share, no3d=args.no_3d)
    if not args.view_net:
        ch = []
        for j, c in enumerate(cmp["names"]):
            if c not in cmp["matched"]:
                continue
            tb = compare.pick_arc(cmp["recs"][base][j])
            d = 0.0
            for k in range(len(runs)):
                tk = compare.pick_arc(cmp["recs"][k][j],
                                      ref=cmp["recs"][base][j])
                if tb and tk and tb["T"]:
                    d = max(d, abs(tk["T"] - tb["T"]) / tb["T"])
            ch.append((d, tb["T"] if tb else 0.0, c))
        ch.sort(key=lambda x: (-x[0], -x[1]))
        keep = set(c for _, _, c in ch[:cfgs[base]["view_nets"]])
        for k, run in enumerate(runs):
            run["view_forced"] = set(
                cmp["own"][k][j] for j, c in enumerate(cmp["names"])
                if c in keep and cmp["own"][k][j])
    # 3D: every netlist with its own structure; one file read with the
    # same scales is packed once
    page_st = []
    for k, st in enumerate(sts):
        for j in range(k):
            o = sts[j]
            if st is not None and o is not None and \
                    os.path.abspath(st.path) == os.path.abspath(o.path) \
                    and (st.xy_scale, st.z_scale, st.own_z) == \
                    (o.xy_scale, o.z_scale, o.own_z):
                st = page_st[j]
                break
        page_st.append(st)
    title = m["title"] or "comparison: " + ", ".join(labels)
    data = viewer.build([(labels[k], runs[k]) for k in range(len(runs))],
                        cfgs[base], spec, title=title,
                        inputs=[d["netlist"] for d in m["datasets"]],
                        compare=cdata, structures=page_st)
    text = report.summary_text([(labels[k], runs[k])
                                for k in range(len(runs))], cfgs[base],
                               extra=notes, checks=data["quality"])
    text += "\n" + "\n".join(compare.summary_lines(cmp, cdata)) + "\n"
    text += _sim_page(data, sims, out, files, base)
    data["meta"]["summary"] = text
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    _report_checks(data["quality"])
    html = os.path.join(out, "index.html")
    n = viewer.write_html(html, data)
    _log("wrote %s (%.1f MB), summary.txt and %d CSV tables in %s" % (
        html, n / 1e6, len(files), out))
    _write_run(args, out, "compare", m["datasets"], r["recorded"],
               title=m["title"], base=labels[base], mode=m["mode"])
    return 0


def cmd_scale(args):
    """Scaled copy of a netlist (what-if as a real netlist); with --verify
    the copy is analyzed again and compared with the prediction."""
    import shutil
    import numpy as np
    from . import report, scale, viewer
    from .diff import diff_runs
    from .layers import Layers, ResClasses
    cfg = _load_cfg(args)
    _apply_zmap(cfg, args)
    args.pos, args.structure, fmt = _inputs(args.netlist, args.pos,
                                            args.structure, args.format)
    args.format = fmt
    sc = scale.load_scaling(args.whatif, args.r, args.c, args.g,
                            args.cc, args.cg)
    nl = _read(args.netlist, cfg, args.pos, fmt)
    st, notes = _load_structure(args.structure, cfg, [nl])
    layers = Layers([nl], cfg, st)
    rc = ResClasses(nl, layers)
    grouping = scale.grouping_for(layers, cfg, sc)
    for m, mem in grouping.members.items():
        _log("  merged layer %s = %s" % (m, ", ".join(mem)))
    fr, fc, unused = scale.factors(nl, rc, layers, sc, grouping)
    for u in unused:
        _log("  warning: scaling for %s matches no resistor class / layer "
             "of this netlist" % u)
    out = args.out
    if not os.path.isdir(out):
        os.makedirs(out)
    base, ext = os.path.splitext(os.path.basename(args.netlist))
    new_path = os.path.join(out, base + "_scaled" + ext)
    if os.path.abspath(new_path) == os.path.abspath(args.netlist):
        raise SystemExit("output would overwrite the input netlist")
    header = scale.describe(sc)
    n = scale.rewrite(args.netlist, new_path, nl, fr, fc, header, fmt)
    _log("wrote %s: %d of %d R and C values changed (%s)" % (
        new_path, n, len(fr) + len(fc), header))
    new_pos = None
    _write_run(args, out, "scale", [{
        "name": "A", "netlist": args.netlist, "pos": args.pos,
        "format": fmt, "structure": args.structure, "z_map": args.z_map}],
        [cfg.recorded])
    if fmt == "spice":
        pos = args.pos
        if pos:
            new_pos = os.path.join(out, base + "_scaled.pos")
            shutil.copyfile(pos, new_pos)
            _log("copied %s -> %s" % (pos, new_pos))
    if not args.verify:
        return 0
    # ---- verification: prediction of the page against a full recompute --
    from .analysis import analyze_netlist
    t = time.time()
    res_a, _ = analyze_netlist(nl, layers, rc, cfg,
                               keep_detail=cfg["max_sinks"])
    nb = _read(new_path, cfg, new_pos, fmt)
    layers_b = Layers([nl, nb], cfg, st)
    rb = _analyze(nb, layers_b, cfg, None)
    # the prediction of the page: T' = sum sR[class] sC[pair] M[class, pair]
    sR = np.array([grouping.r_factor(nm, sc) for nm in rc.names])
    exact = {}
    for r in rb["results"]:
        for a in r.arcs:
            for k, snk in enumerate(a.sink_names):
                exact[(r.name, a.trans, snk)] = (a.T[k], a.reff[k])
    rows = []
    for r in res_a:
        for a in r.arcs:
            if not hasattr(a, "pairs"):
                continue
            sCp = np.array(grouping.code_factors(a.pairs, sc))
            for k, d in a.details.items():
                M = getattr(d, "M", None)
                if M is None:
                    continue
                key = (r.name, a.trans, d.name)
                if key not in exact:
                    continue
                tp = float((sR[:, None] * sCp[None, :] * M).sum())
                rp = float((sR * a.cls_reff[k]).sum())
                te, re_ = exact[key]
                rows.append([r.name, a.trans, d.name, d.T, tp, te, d.reff, rp,
                             re_])
    if not rows:
        _log("verify: no sink to compare")
        return 0
    path = os.path.join(out, "verify.csv")
    with open(path, "w") as fh:
        fh.write("net,trans,sink,elmore_ps,predicted_ps,exact_ps,"
                 "change_predicted_pct,change_exact_pct,error_of_change_pct,"
                 "error_ps,reff_ohm,reff_predicted_ohm,reff_exact_ohm\n")
        errs = []
        for nm, tr, sk, T0, tp, te, r0, rp, re_ in rows:
            dp = 100.0 * (tp - T0) / T0 if T0 > 0 else 0.0
            de = 100.0 * (te - T0) / T0 if T0 > 0 else 0.0
            ec = 100.0 * (tp - te) / abs(te - T0) if abs(te - T0) > 0 \
                else 0.0
            errs.append((abs(tp - te) / te if te > 0 else 0.0, abs(ec), nm,
                         tr, sk, dp, de))
            fh.write("%s,%s,%s,%.6g,%.6g,%.6g,%.4g,%.4g,%.4g,%.4g,%.6g,"
                     "%.6g,%.6g\n" % (nm, tr, sk, T0 * 1e12, tp * 1e12,
                                       te * 1e12, dp, de, ec,
                                       (tp - te) * 1e12, r0, rp, re_))
    e1 = sorted(e[0] for e in errs)
    _log("verify: %d sinks; predicted vs recomputed Elmore: max error "
         "%.3g%%, median %.3g%% (of the delay) (%.1f s)" % (
             len(errs), 100 * e1[-1], 100 * e1[len(e1) // 2],
             time.time() - t))
    for e in sorted(errs, key=lambda e: -e[0])[:5]:
        _log("  %s %s %s: change predicted %+.3g%%, recomputed %+.3g%%" % (
            e[2], e[3], e[4], e[5], e[6]))
    _log("wrote %s" % path)
    # diff page original -> scaled
    ra2 = _analyze(nl, layers_b, cfg, None)
    d = diff_runs(ra2, rb, cfg)
    report.write_diff(out, d)
    spec = viewer.ViewSpec(None, None, None, 0.0)
    data = viewer.build([("A", ra2), ("B", rb)], cfg, spec, st, diff=d,
                        title="%s scaled (%s)" % (base, header),
                        inputs=[args.netlist, new_path,
                                args.structure or ""])
    text = report.summary_text([("A", ra2), ("B", rb)], cfg, diff=d,
                               extra=notes + ["scaling: " + header],
                               checks=data["quality"])
    data["meta"]["summary"] = text
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    html = os.path.join(out, "index.html")
    nbytes = viewer.write_html(html, data)
    _log("wrote %s (%.1f MB): original (A) against the scaled copy (B)"
         % (html, nbytes / 1e6))
    return 0


def _report_checks(checks):
    from .quality import BAD, WARN, counts
    for q in checks:
        nb, nw = counts(q["rows"])
        _log("data check %s: %d FAIL, %d CHECK%s" % (
            q["label"], nb, nw, " (see summary.txt / Summary page)"
            if nb or nw else ""))
        for r in q["rows"]:
            if r["status"] in (BAD, WARN):
                _log("  %s %s: %s %s" % ("FAIL " if r["status"] == BAD
                                         else "CHECK", r["item"], r["value"],
                                         r["detail"][:160]))


STACK_TEMPLATE = """\
# layer_map template (TOML).  Copy what you need into config/config.toml:
# struct_xy_scale above its tables, the entries below its [layer_map]
# header.  Or use this file with -c.
#
# Netlist layers without a stack entry are listed as TODO_<layer>: rename
# the key to the stack layer they belong to (canonical name = [netlist
# layer names]), or delete the line: their z is then guessed from the
# neighbouring layers (see layers_debug.txt) or set by layer_z_map rules.
#
# stack layers: %s

struct_xy_scale = %g

[layer_map]
"""


def cmd_stack(args):
    from .layers import Layers
    cfg = _load_cfg(args)
    _apply_zmap(cfg, args)
    st = read_structure(args.structure)
    print(st.summary())
    for w in st.warnings:
        print("warning: " + w)
    print("")
    print("STACK (file units, z_scale %g)" % cfg["struct_z_scale"])
    print("%-28s %10s %10s" % ("layer", "z_bottom", "z_top"))
    for nm in sorted(st.stack, key=lambda n: -st.stack[n][1]):
        print("%-28s %10g %10g  from %s" % (
            nm, st.stack[nm][0], st.stack[nm][1],
            st.stack_src.get(nm, "; z= stack")))
    print("")
    st.z_scale = float(cfg["struct_z_scale"])
    st.own_z = cfg["struct_layer_z"] == "own"
    for line in st.layer_report()[st.layer_report().index("") + 1:]:
        print(line)
    if args.netlist:
        nl = _read(args.netlist, cfg, args.pos, None)
        sc = auto_xy_scale(st, _net_extent([nl]))
        print("")
        print("netlist extent vs structure: auto struct_xy_scale = %g" % sc)
        layers = Layers([nl], cfg, st)
        print("")
        print("NETLIST LAYERS -> STACK")
        for line in layers.debug_lines()[1:]:
            print(line)
        if args.out:
            from .tomlmini import dump_key, dump_value
            todo = [raw for raw in nl.layers
                    if st.layer_z(layers.lmap(raw)) is None]
            with open(args.out, "w") as f:
                f.write(STACK_TEMPLATE % (", ".join(sorted(st.stack)), sc))
                for raw in todo:
                    f.write("%s = %s\n" % (dump_key("TODO_" + raw),
                                           dump_value([raw])))
            print("\nwrote " + args.out)
    return 0


def cmd_config(args):
    if args.defaults:
        cfg = config_mod.load(None, auto=False)
    else:
        cfg = config_mod.load(args.config)
    path = args.write or args.template
    if path:
        from . import simrun
        if os.path.exists(path):
            shutil.copyfile(path, path + ".bak")
            _log("the old file is kept as %s.bak" % path)
            if args.write and "sim" in simrun.top_keys(path):
                _log("note: %s had a [sim] table: it is in %s.bak (copy it "
                     "back to the end of the file; --template writes one)"
                     % (path, path))
        d = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(d):
            os.makedirs(d)
        text = config_mod.toml_text(cfg, commented=bool(args.template))
        if args.template:
            text = text.rstrip("\n") + "\n\n\n" + simrun.TEMPLATE
        with io.open(path, "w", encoding="ascii", newline="\n") as f:
            f.write(text)
        print("wrote %s (%d settings%s%s)" % (
            path, len(config_mod.SETTINGS),
            ", built-in defaults" if args.defaults else ", values in effect",
            "; the defaults commented out, the [sim] table"
            if args.template else ""))
        return 0
    out = ["# settings files read (later wins):"]
    for path, keys, changed in cfg.files:
        out.append("#   %s (%d settings, %d not the default%s)" % (
            path, len(keys), len(changed),
            ": " + ", ".join(changed) if changed else ""))
    if not cfg.files:
        out.append("#   none: built-in defaults only")
    changed = [k for k, _, _ in config_mod.SETTINGS
               if cfg[k] != config_mod.DEFAULTS[k]]
    out.append("# changed from the default: %s" % (
        ", ".join(changed) if changed else "none"))
    out.append("")
    print("\n".join(out) + config_mod.toml_text(cfg, mark_changed=True))
    return 0


def cmd_run(args):
    """Run a run file again (run.toml of an analyze, diff, compare or
    scale run, see runfile.py)."""
    R = runfile.read(args.file)
    cmd = R["command"] or ("compare" if len(R["datasets"]) > 1 else None)
    if cmd is None:
        raise RunFileError("%s: no command = (analyze, diff, compare or "
                           "scale)" % args.file)
    ns = argparse.Namespace(
        out=args.out or R["out"] or {"analyze": "nlv_out", "diff": "nlv_diff",
                                     "compare": "nlv_compare",
                                     "scale": "nlv_scaled"}[cmd],
        config=R["config"], program_config=R["program_config"],
        title=R["title"] or None, run_settings=[])
    for k, default in runfile.OPTIONS[cmd]:
        v = runfile.option(R, k)
        if v is None:
            v = default if isinstance(default, (bool, float)) else None
        setattr(ns, k, v)
    if R["settings"]:
        ns.run_settings.append(("%s: [settings]" % args.file, R["settings"]))
    ds = R["datasets"]
    if cmd == "compare":
        if len(ds) < 2:
            raise RunFileError("%s: compare needs two or more [[dataset]]"
                               % args.file)
        ns.inputs = [R["path"]]
        ns.name = ns.base = ns.mode = ns.structure = ns.z_map = None
        ns.config = None
        _log("run %s: compare %d netlists" % (args.file, len(ds)))
        return cmd_compare(ns)
    need = 2 if cmd == "diff" else 1
    if len(ds) != need:
        raise RunFileError("%s: %s needs %d [[dataset]], got %d" % (
            args.file, cmd, need, len(ds)))
    own = [d["settings"] for d in ds if d["settings"]]
    if cmd == "diff" and own and not (len(own) == 2 and own[0] == own[1]):
        raise RunFileError("%s: diff reads both netlists with one set of "
                           "settings: put them in [settings]" % args.file)
    for d in ds[:1]:
        if d["config"] and not runfile.is_none(d["config"]):
            ns.run_settings.append(d["config"])
        if d["settings"]:
            ns.run_settings.append(("%s: settings of %s" % (
                args.file, d["name"]), d["settings"]))
    a = ds[0]
    ns.structure, ns.z_map = a["structure"], a["z_map"]
    if cmd == "diff":
        b = ds[1]
        for key in ("structure", "z_map"):
            if b[key] != a[key]:
                _log("note: diff uses one %s for both netlists: %s (of %s)"
                     % (key, a[key], a["name"]))
        ns.a, ns.b = a["netlist"], b["netlist"]
        ns.a_pos, ns.b_pos = a["pos"], b["pos"]
        ns.a_format, ns.b_format = a["format"], b["format"]
    else:
        ns.netlist, ns.pos, ns.format = a["netlist"], a["pos"], a["format"]
    _log("run %s: %s" % (args.file, cmd))
    return {"analyze": cmd_analyze, "diff": cmd_diff,
            "scale": cmd_scale}[cmd](ns)


def cmd_synth(args):
    from . import synth
    files = synth.make(args.out, loads=args.loads, seg=args.seg,
                       kind=args.kind)
    for f in files:
        print(f)
    if args.kind == "demo":
        d = args.out
        print("example (see %s):" % os.path.join(d, "README.txt"))
        for cf, o in (("demo.toml", "_out"), ("demo_own.toml", "_own")):
            print("  %s analyze %s -s %s --z-map %s -c %s -o %s%s" % (
                command(), os.path.join(d, "demo.sp"),
                os.path.join(d, "demo.struct"),
                os.path.join(d, "demo_zmap.txt"), os.path.join(d, cf),
                d.rstrip("/"), o))
        return 0
    if args.kind == "compare":
        d = args.out.rstrip("/")
        print("examples (see %s):" % os.path.join(d, "README.txt"))
        for k in ("version", "process"):
            print("  %s compare %s -o %s_%s_out" % (
                command(), os.path.join(d, k, "compare_%s.toml" % k), d, k))
        return 0
    if args.kind == "groups":
        d = args.out
        print("example (see %s):\n  %s analyze %s -s %s -c %s -o %s_out" % (
            os.path.join(d, "README.txt"), command(),
            os.path.join(d, "groups.spf"), os.path.join(d, "groups.struct"),
            os.path.join(d, "groups.toml"), d.rstrip("/")))
        return 0
    if args.kind == "sim":
        d = args.out
        print("example (see %s):\n  cd %s\n  %s analyze cell.sp -c cell.toml "
              "--sim sim.toml -o out" % (os.path.join(d, "README.txt"), d,
                                         command()))
        return 0
    cfgf = os.path.join(args.out, "bus_cfg.toml" if args.kind == "bus"
                        else "cell_a_cfg.toml")
    print("example:\n  %s analyze %s -s %s -c %s -o %s_out" % (
        command(), files[0], files[2], cfgf, args.out))
    return 0


CFG_HELP = ("settings file (TOML, or YAML for .yaml / .yml), read after "
            "config/config.toml of the program")


def _view_args(p):
    p.add_argument("--net", help="regex: analyze only these nets")
    p.add_argument("--view-net", help="regex: nets shown in 3D (default: "
                   "the view_nets slowest)")
    p.add_argument("--bbox", help="x1,y1,x2,y2 (um): 3D view region; the "
                   "analysis always uses whole nets")
    p.add_argument("--layers", help="comma list of layers shown in 3D")
    p.add_argument("--min-share", type=float, default=0.0,
                   help="3D: drop resistors whose largest delay share is "
                   "below this (e.g. 0.001)")
    p.add_argument("--title")
    p.add_argument("-s", "--structure", help="structure file (3D shapes); "
                   "default: the .cap file next to the netlist (same name, "
                   "else the only one in the folder); none: no file")
    p.add_argument("-c", "--config", help=CFG_HELP)
    p.add_argument("--vdd", help="comma list: nets that are VDD rails "
                   "(default: power nets fed by P devices)")
    p.add_argument("--vss", help="comma list: nets that are VSS rails")
    p.add_argument("--signal", help="comma list: nets that are signals "
                   "even if their name looks like a power net")
    p.add_argument("--path", action="append", metavar="IN:OUT",
                   help="signal path from net IN to net OUT through the "
                   "devices (repeatable; default: every input port net)")
    p.add_argument("--z-map", metavar="FILE",
                   help="z of netlist layers missing from the structure "
                   "stack: one 'REGEX TARGET' rule per line (TARGET: a "
                   "stack layer, two layers = between them, or z bottom "
                   "and z top in um)")


def _names_regex(text):
    names = [t.strip() for t in text.split(",") if t.strip()]
    return "^(?:%s)$" % "|".join(re.escape(n) for n in names)


def _apply_zmap(cfg, args):
    """--z-map FILE: rules 'REGEX TARGET' (one per line, # comments)
    appended to layer_z_map."""
    path = getattr(args, "z_map", None)
    if not path or runfile.is_none(path):
        return
    rules = []
    with io.open(path, "r", errors="replace") as fh:
        for no, line in enumerate(fh, 1):
            t = re.split(r"(?:^|\s)#", line, 1)[0].strip()
            if not t:
                continue
            if len(t.split()) < 2:
                raise config_mod.ConfigError(
                    "%s:%d: expected 'REGEX TARGET', got %r" % (path, no, t))
            rules.append(t)
    cfg["layer_z_map"] = list(cfg.get("layer_z_map") or []) + rules
    _log("z map %s: %d rules" % (path, len(rules)))


def _write_layers_debug(out, layers, st, cfg=None, runs=(), labels=None):
    """layers_debug.txt: netlist layers with their z source, the z map
    rules, the ground layers, the layer groups (layer_merge, cap_groups)
    and the structure layer ids (plotLayer / capLayer) with warnings.
    labels: a comparison, every run with its own layers and settings."""
    if labels is not None:
        lines = []
        for lab, run in zip(labels, runs):
            lines += ["=" * 70, "NETLIST %s" % lab, "=" * 70]
            lines += _layers_debug_lines(run["layers"], run["structure"],
                                         run["cfg"], [run])
            lines.append("")
    else:
        lines = _layers_debug_lines(layers, st, cfg, runs)
    p = os.path.join(out, "layers_debug.txt")
    with open(p, "w") as f:
        f.write("\n".join(lines) + "\n")
    bad = [x for x in lines if x.startswith("WARNING") or
           x.startswith("CHECK")]
    if bad:
        _log("  see %s: %s" % (p, "; ".join(b.split(":")[0] for b in bad)))
    return p


def _layers_debug_lines(layers, st, cfg, runs):
    lines = layers.debug_lines()
    if cfg is not None:
        import numpy as np
        from .analysis import cap_pairs
        from .groups import Grouping
        g = Grouping.from_cfg(layers.names, cfg)
        codes = set()
        for run in runs:
            for nr in run["results"]:
                ng = nr.graph
                if len(ng.cap_val):
                    codes.update(int(c) for c in np.unique(cap_pairs(
                        ng, len(layers.names))[ng.cap_kind != 3]))
        cols = dict(cfg["layer_colors"])
        lines += [""] + g.debug_lines(codes, cols)
    if st is not None:
        lines += [""] + st.layer_report()
    return lines


def _apply_roles(cfg, args):
    """--vdd / --vss / --signal / --path / --z-map into the settings."""
    _apply_zmap(cfg, args)
    for key, opt in (("vdd_nets", "vdd"), ("vss_nets", "vss"),
                     ("signal_nets", "signal")):
        v = getattr(args, opt, None)
        if v:
            cfg[key] = _names_regex(v)
    if getattr(args, "path", None):
        cfg["signal_paths"] = list(args.path)


def parse_args(argv=None):
    """The parsed command line (argparse namespace; None without a
    command)."""
    ap = _parser()
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return None
    return args


def main(argv=None):
    args = parse_args(argv)
    if args is None:
        return 1
    try:
        return args.func(args)
    except (ParseError, StructureError, config_mod.ConfigError,
            ScaleError, GroupError, CompareError, RunFileError,
            SimError) as e:
        _log("error: %s" % e)
        return 2
    except BrokenPipeError:
        # output piped into head / less that stopped reading
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0


def _sim_args(p, what="", where="-c file"):
    p.add_argument("--sim", metavar="SIM.toml", help="simulations %swith "
                   "scaled R / C (decks, commands, measures, runner; see "
                   "README Simulations).  Default: the [sim] table of the "
                   "%s, if it has one; none: no simulations" % (
                       what, where))
    p.add_argument("--sim-run", choices=("wait", "submit", "none", "plan"),
                   default="wait", help="wait: run the jobs without a "
                   "result and wait (default); submit: LSF, submit and "
                   "build the page with the results there; none: only "
                   "results already there; plan: write the job folders, "
                   "run nothing")


def _parser():
    ap = argparse.ArgumentParser(
        prog="netlist_viewer",
        description="RC netlist analysis (Elmore, Reff, sensitivities, "
        "coupling, necks, process ranking, version diff) with a 3D HTML "
        "viewer")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("analyze", help="analyze one netlist")
    p.add_argument("netlist")
    p.add_argument("--pos", help=".pos file of a SPICE netlist; default: "
                   "the .pos next to it (same name, else the only one in the "
                   "folder); none: no file")
    p.add_argument("--format", choices=("spice", "spf"))
    p.add_argument("-o", "--out", default="nlv_out")
    _view_args(p)
    _sim_args(p)
    p.set_defaults(func=cmd_analyze)
    p = sub.add_parser("fakesim", help="a stand-in simulator for trying "
                       "the simulation flow (writes .mt0; see fakesim.py)")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_fakesim)
    p = sub.add_parser("diff", help="compare two versions of a netlist")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--a-pos")
    p.add_argument("--b-pos")
    p.add_argument("--a-format", choices=("spice", "spf"))
    p.add_argument("--b-format", choices=("spice", "spf"))
    p.add_argument("-o", "--out", default="nlv_diff")
    _view_args(p)
    _sim_args(p, "of A and of B ")
    p.set_defaults(func=cmd_diff)
    p = sub.add_parser("compare", help="compare several netlists against "
                       "a base (versions of one layout, or other "
                       "processes): index tables, delay attribution")
    p.add_argument("inputs", nargs="+", metavar="INPUT",
                   help="a comparison file (.toml, see README) or two or "
                   "more netlists")
    p.add_argument("--name", help="comma list: names of the netlists "
                   "(default: the file names)")
    p.add_argument("--base", help="name of the base netlist (default: the "
                   "first)")
    p.add_argument("--mode", choices=("version", "process"),
                   help="version: one layout, other extraction; process: "
                   "one design in other processes (labels of the page)")
    p.add_argument("--no-3d", action="store_true",
                   help="no 3D data: smaller and faster page")
    p.add_argument("-o", "--out", default="nlv_compare")
    _view_args(p)
    _sim_args(p, "of every netlist ", "comparison file or of its config "
              "= / -c")
    p.set_defaults(func=cmd_compare)
    p = sub.add_parser("stack", help="show the stack and layers of a "
                       "structure file; with --netlist check the layer "
                       "names and write a layer_map template")
    p.add_argument("structure")
    p.add_argument("--netlist")
    p.add_argument("--pos")
    p.add_argument("-c", "--config", help=CFG_HELP)
    p.add_argument("--z-map", metavar="FILE",
                   help="z rules for layers missing from the stack (see "
                   "analyze --help)")
    p.add_argument("-o", "--out", help="layer_map template (TOML)")
    p.set_defaults(func=cmd_stack)
    p = sub.add_parser("scale", help="write a copy of a netlist with the "
                       "R / C of layers scaled (the What-if of the page); "
                       "--verify recomputes it and compares")
    p.add_argument("netlist")
    p.add_argument("-w", "--whatif", help="scaling file exported by the "
                   "What-if page (YAML: r:, c:, cg:, cc:, g:, all_r:, "
                   "all_c:, all_cc:, all_cg:, layer_merge:, cap_groups:)")
    p.add_argument("--r", action="append", metavar="LAYER=FACTOR",
                   help="resistance factor of a resistor class or merged "
                   "layer (repeat)")
    p.add_argument("--c", action="append", metavar="LAYER=FACTOR",
                   help="capacitance factor of a layer or merged layer "
                   "(repeat)")
    p.add_argument("--g", action="append", metavar="GROUP=FACTOR",
                   help="capacitance factor of a cap group (repeat)")
    p.add_argument("--cg", action="append", metavar="LAYER=FACTOR",
                   help="Cground factor of a layer or merged layer: its "
                   "capacitors to ground (repeat)")
    p.add_argument("--cc", action="append", metavar="GROUP=FACTOR",
                   help="Ccoupling factor of a coupling group: a cap group "
                   "or a pair 'A <-> B' outside the groups (repeat)")
    p.add_argument("--pos")
    p.add_argument("--format", choices=("spice", "spf"))
    p.add_argument("-s", "--structure", help="structure file (via layer "
                   "names, as for analyze)")
    p.add_argument("-c", "--config", help=CFG_HELP)
    p.add_argument("-o", "--out", default="nlv_scaled")
    p.add_argument("--z-map", metavar="FILE",
                   help="z rules for layers missing from the stack (see "
                   "analyze --help)")
    p.add_argument("--verify", action="store_true",
                   help="analyze the scaled copy, compare it with the "
                   "prediction (verify.csv) and write the diff page")
    p.set_defaults(func=cmd_scale)
    p = sub.add_parser("config", help="print all settings in effect and "
                       "the settings files read; --write FILE writes them "
                       "as a settings file with every setting explained")
    p.add_argument("-c", "--config", help=CFG_HELP)
    p.add_argument("--write", metavar="FILE",
                   help="write a complete settings file (TOML) with the "
                   "values in effect; an existing FILE is kept as "
                   "FILE.bak.  E.g. --write config/config.toml after an "
                   "upgrade adds the new settings and keeps your values")
    p.add_argument("--template", metavar="FILE",
                   help="write a settings file to start from: every "
                   "setting explained, the ones at their default "
                   "commented out (# key = default), and the [sim] table "
                   "of the simulations with every key")
    p.add_argument("--defaults", action="store_true",
                   help="ignore config/config.toml and -c: print or write "
                   "the built-in defaults")
    p.set_defaults(func=cmd_config)
    p = sub.add_parser("run", help="run again from a run file: OUT/run.toml "
                       "of an analyze, diff, compare or scale run (absolute "
                       "paths, options and settings; edit it to change "
                       "them)")
    p.add_argument("file", help="run file (TOML)")
    p.add_argument("-o", "--out", help="output folder (default: out of the "
                   "run file)")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("synth", help="write synthetic test data")
    p.add_argument("-o", "--out", default="synth")
    p.add_argument("--loads", type=int, default=3)
    p.add_argument("--seg", type=float, default=0.25)
    p.add_argument("--kind", choices=("cell", "bus", "demo", "groups",
                                      "compare", "sim"),
                   default="cell",
                   help="cell: driver, loads, neighbour (and version b); "
                   "bus: dense coupling between many nets; demo: the "
                   "cell with the layer / structure cases (z on layer "
                   "lines, plotLayer, z map, ground plane, ...); groups: "
                   "merged layers and cap groups; compare: sets for the "
                   "compare command (versions, processes); sim: the "
                   "simulation flow with the stand-in simulator fakesim")
    p.set_defaults(func=cmd_synth)
    return ap


if __name__ == "__main__":
    sys.exit(main())
