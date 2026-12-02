"""Command line interface.

  netlist_viewer analyze NETLIST [-s STRUCT] [-c CFG] [-o OUT] ...
  netlist_viewer diff A B [-s STRUCT] [-c CFG] [-o OUT] ...
  netlist_viewer stack STRUCT [--netlist N] [-o layer_map.yaml]
  netlist_viewer config [-c CFG]
  netlist_viewer synth -o DIR [--loads N]
"""

import argparse
import os
import sys
import time

from . import config as config_mod
from .netlist import ParseError, read_netlist
from .structure import StructureError, auto_xy_scale, read_structure


def _log(msg):
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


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
    _log("read %s (%.1f s)" % (st.summary(), time.time() - t))
    for w in st.warnings:
        _log("  warning: " + w)
    return st, notes + ["structure: " + st.summary()] + \
        ["structure warning: " + w for w in st.warnings]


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


def cmd_analyze(args):
    from . import report, viewer
    from .layers import Layers
    cfg = config_mod.load(args.config)
    nl = _read(args.netlist, cfg, args.pos, args.format)
    st, notes = _load_structure(args.structure, cfg, [nl])
    layers = Layers([nl], cfg, st)
    if layers.unknown_z:
        notes.append("layers without z in the structure stack (fallback "
                     "order used): " + ", ".join(layers.unknown_z))
    run = _analyze(nl, layers, cfg, args.net)
    out = args.out
    if not os.path.isdir(out):
        os.makedirs(out)
    files = report.write_tables(out, run)
    spec = viewer.ViewSpec(args.view_net, _bbox(args.bbox),
                           set(args.layers.split(",")) if args.layers
                           else None, args.min_share)
    data = viewer.build([("A", run)], cfg, spec, st,
                        title=args.title or os.path.basename(args.netlist),
                        inputs=[args.netlist, args.structure or ""])
    text = report.summary_text([("A", run)], cfg, extra=notes,
                               checks=data["quality"])
    data["meta"]["summary"] = text
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    _report_checks(data["quality"])
    html = os.path.join(out, "index.html")
    n = viewer.write_html(html, data)
    _log("wrote %s (%.1f MB), summary.txt and %d CSV tables in %s" % (
        html, n / 1e6, len(files), out))
    return 0


def cmd_diff(args):
    from . import report, viewer
    from .diff import diff_runs
    from .layers import Layers
    cfg = config_mod.load(args.config)
    na = _read(args.a, cfg, args.a_pos, args.a_format)
    nb = _read(args.b, cfg, args.b_pos, args.b_format)
    st, notes = _load_structure(args.structure, cfg, [na, nb])
    layers = Layers([na, nb], cfg, st)
    ra = _analyze(na, layers, cfg, args.net)
    rb = _analyze(nb, layers, cfg, args.net)
    t = time.time()
    d = diff_runs(ra, rb, cfg)
    _log("diff: %d matched arcs (%.1f s)" % (len(d["arcs"]), time.time() - t))
    out = args.out
    if not os.path.isdir(out):
        os.makedirs(out)
    files = report.write_tables(out, ra, "A") + \
        report.write_tables(out, rb, "B") + report.write_diff(out, d)
    spec = viewer.ViewSpec(args.view_net, _bbox(args.bbox),
                           set(args.layers.split(",")) if args.layers
                           else None, args.min_share)
    data = viewer.build([("A", ra), ("B", rb)], cfg, spec, st, diff=d,
                        title=args.title or "%s vs %s" % (
                            os.path.basename(args.a),
                            os.path.basename(args.b)),
                        inputs=[args.a, args.b, args.structure or ""])
    text = report.summary_text([("A", ra), ("B", rb)], cfg, diff=d,
                               extra=notes, checks=data["quality"])
    data["meta"]["summary"] = text
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text)
    _report_checks(data["quality"])
    html = os.path.join(out, "index.html")
    n = viewer.write_html(html, data)
    _log("wrote %s (%.1f MB), summary.txt and %d CSV tables in %s" % (
        html, n / 1e6, len(files), out))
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


def cmd_stack(args):
    from .layers import Layers
    cfg = config_mod.load(args.config)
    st = read_structure(args.structure)
    print(st.summary())
    for w in st.warnings:
        print("warning: " + w)
    print("")
    print("STACK (file units, z_scale %g)" % cfg["struct_z_scale"])
    print("%-28s %10s %10s" % ("layer", "z_bottom", "z_top"))
    for nm in sorted(st.stack, key=lambda n: -st.stack[n][1]):
        print("%-28s %10g %10g" % (nm, st.stack[nm][0], st.stack[nm][1]))
    print("")
    print("LAYER IDS used in the body")
    import numpy as np
    cnt = {}
    for l in st.b_lid:
        cnt[int(l)] = cnt.get(int(l), 0) + 1
    for p in st.polys:
        cnt[p[0]] = cnt.get(p[0], 0) + 1
    for lid in sorted(cnt):
        nm = st.layer_name.get(lid, "?")
        z = st.stack.get(nm)
        print("  ID %-6d %-28s %-16s shapes %-8d %s" % (
            lid, nm, st.layer_kind.get(lid, ""), cnt[lid],
            "z %g..%g" % z if z else "NO Z IN STACK"))
    if args.netlist:
        nl = _read(args.netlist, cfg, args.pos, None)
        sc = auto_xy_scale(st, _net_extent([nl]))
        print("")
        print("netlist extent vs structure: auto struct_xy_scale = %g" % sc)
        layers = Layers([nl], cfg, st)
        print("")
        print("NETLIST LAYERS -> STACK")
        for line in layers.lines():
            print("  " + line)
        if args.out:
            with open(args.out, "w") as f:
                f.write("# layer_map template: canonical (stack) name: "
                        "[netlist layer names]\n")
                f.write("# netlist layers without a stack entry are listed "
                        "under TODO; move them to\n# the right stack layer "
                        "or leave them (fallback z order).\n")
                f.write("struct_xy_scale: %g\n" % sc)
                f.write("layer_map:\n")
                for raw in nl.layers:
                    c = layers.lmap(raw)
                    if st.layer_z(c) is None:
                        f.write("  TODO_%s: [%s]\n" % (raw, raw))
                f.write("#\n# stack layers: %s\n" % ", ".join(
                    sorted(st.stack)))
            print("\nwrote " + args.out)
    return 0


def cmd_config(args):
    cfg = config_mod.load(args.config)
    print("\n".join(config_mod.settings_lines(cfg)))
    return 0


def cmd_synth(args):
    from . import synth
    files = synth.make(args.out, loads=args.loads, seg=args.seg,
                       kind=args.kind)
    for f in files:
        print(f)
    cfgf = os.path.join(args.out, "bus_cfg.yaml" if args.kind == "bus"
                        else "cell_a_cfg.yaml")
    print("example:\n  python -m netlist_viewer analyze %s -s %s -c %s -o "
          "%s_out" % (files[0], files[2], cfgf, args.out))
    return 0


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
    p.add_argument("-s", "--structure", help="structure file (3D shapes)")
    p.add_argument("-c", "--config", help="YAML settings")


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="netlist_viewer",
        description="RC netlist analysis (Elmore, Reff, sensitivities, "
        "coupling, necks, process ranking, version diff) with a 3D HTML "
        "viewer")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("analyze", help="analyze one netlist")
    p.add_argument("netlist")
    p.add_argument("--pos", help=".pos file of a SPICE netlist")
    p.add_argument("--format", choices=("spice", "spf"))
    p.add_argument("-o", "--out", default="nlv_out")
    _view_args(p)
    p.set_defaults(func=cmd_analyze)
    p = sub.add_parser("diff", help="compare two versions of a netlist")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--a-pos")
    p.add_argument("--b-pos")
    p.add_argument("--a-format", choices=("spice", "spf"))
    p.add_argument("--b-format", choices=("spice", "spf"))
    p.add_argument("-o", "--out", default="nlv_diff")
    _view_args(p)
    p.set_defaults(func=cmd_diff)
    p = sub.add_parser("stack", help="show the stack and layers of a "
                       "structure file; with --netlist check the layer "
                       "names and write a layer_map template")
    p.add_argument("structure")
    p.add_argument("--netlist")
    p.add_argument("--pos")
    p.add_argument("-c", "--config")
    p.add_argument("-o", "--out", help="layer_map template (YAML)")
    p.set_defaults(func=cmd_stack)
    p = sub.add_parser("config", help="print all settings in effect")
    p.add_argument("-c", "--config")
    p.set_defaults(func=cmd_config)
    p = sub.add_parser("synth", help="write synthetic test data")
    p.add_argument("-o", "--out", default="synth")
    p.add_argument("--loads", type=int, default=3)
    p.add_argument("--seg", type=float, default=0.25)
    p.add_argument("--kind", choices=("cell", "bus"), default="cell",
                   help="cell: driver, loads, neighbour (and version b); "
                   "bus: dense coupling between many nets")
    p.set_defaults(func=cmd_synth)
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 1
    try:
        return args.func(args)
    except (ParseError, StructureError, config_mod.ConfigError) as e:
        _log("error: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
