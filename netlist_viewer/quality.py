"""Data check: how complete and consistent the inputs are, so that the
analysis and the 3D view can be trusted (coordinates, layers, z stack,
structure overlap, mapping of resistors and coupling onto shapes, opens,
values)."""

import numpy as np

OK, WARN, BAD, INFO = "ok", "warn", "bad", "info"


def _share_status(frac, warn=0.99, bad=0.8):
    if frac >= warn:
        return OK
    return WARN if frac >= bad else BAD


def _pct(x):
    return "%.1f%%" % (100.0 * x)


def _examples(names, n=5):
    names = list(names)
    s = ", ".join(names[:n])
    return s + (", ..." if len(names) > n else "")


def same_point_groups(nl, rc):
    """Groups of nodes (lists of node ids) of one net at the same x, y on
    the same layer, largest first."""
    ok = np.nonzero(np.isfinite(nl.node_x) & np.isfinite(nl.node_y))[0]
    if len(ok) < 2:
        return []
    key = np.stack([nl.node_net[ok].astype(float), nl.node_x[ok],
                    nl.node_y[ok], rc.node_canon[ok].astype(float)], axis=1)
    _, inv, cnt = np.unique(key, axis=0, return_inverse=True,
                            return_counts=True)
    inv = inv.reshape(-1)
    multi = np.nonzero(cnt > 1)[0]
    if not len(multi):
        return []
    order = np.argsort(inv, kind="stable")
    starts = np.concatenate([[0], np.cumsum(cnt)])
    groups = [list(ok[order[starts[k]:starts[k + 1]]]) for k in multi]
    groups.sort(key=lambda g: -len(g))
    return groups


class Check(object):
    def __init__(self):
        self.rows = []

    def add(self, status, area, item, value, detail=""):
        self.rows.append({"status": status, "area": area, "item": item,
                          "value": value, "detail": detail})


def check_run(run, label, cfg, structure=None, mapping=None, faces=None):
    """Rows of the data check of one analyzed netlist.  mapping: per
    resistor class {length, mapped_length, count, mapped} of the nets in
    the 3D view; faces: list of (coupling C, cover own, cover aggressor)."""
    nl, rc, layers = run["nl"], run["rc"], run["layers"]
    res = run["results"]
    idx = run.get("idx")
    c = Check()
    a = "%s netlist" % label
    n = len(nl.node_names)
    xy = np.isfinite(nl.node_x) & np.isfinite(nl.node_y)
    f = float(xy.sum()) / n if n else 1.0
    c.add(_share_status(f), a, "nodes with coordinates", _pct(f),
          "" if f >= 1 else "%d without, e.g. %s (no position in 3D)" % (
              n - int(xy.sum()), _examples(np.array(nl.node_names)[~xy])))
    lay = nl.node_layer >= 0
    f = float(lay.sum()) / n if n else 1.0
    zsrc = ""
    if f < 1:
        layers.node_z(nl, rc)
        zc = getattr(nl, "node_z_src", {})
        zsrc = "; z from " + ", ".join(
            "%s %d" % (k, zc[k]) for k in ("wire layer", "neighbours",
                                           "median") if zc.get(k))
    c.add(_share_status(f), a, "nodes with a layer", _pct(f),
          "" if f >= 1 else "%d without, e.g. %s%s" % (
              n - int(lay.sum()), _examples(np.array(nl.node_names)[~lay]),
              zsrc))
    dup = same_point_groups(nl, rc)
    if dup:
        nn = sum(len(g) for g in dup)
        c.add(INFO, a, "nodes at the same point", "%d at %d points" % (
            nn, len(dup)), "same net, x, y and layer, drawn on top of each "
            "other (the hover lists them all), e.g. %s" % "; ".join(
                "/".join(nl.node_names[i] for i in g[:3]) +
                ("/..." if len(g) > 3 else "") for g in dup[:3]))
    unk = [k for k, nm in enumerate(rc.names) if nm == "?"]
    nq = int(np.isin(rc.cls, unk).sum()) if unk else 0
    c.add(OK if nq == 0 else WARN, a, "resistors with a layer class",
          _pct(1 - float(nq) / max(len(rc.cls), 1)),
          "" if nq == 0 else "%d resistors without layer (class '?')" % nq)
    pair = [nm for k, nm in enumerate(rc.names) if "-" in nm and nm != "?"]
    if pair:
        cnt = dict((nm, int((rc.cls == rc.index[nm]).sum())) for nm in pair)
        c.add(WARN if structure is not None else INFO, a,
              "resistors between two layers without one via layer",
              str(sum(cnt.values())),
              "classes %s: no single via layer of the stack between the two "
              "layers (they keep the name A-B and are not drawn on via "
              "shapes)" % _examples("%s (%d)" % kv for kv in sorted(
                  cnt.items(), key=lambda kv: -kv[1])))
    if idx is not None and idx.cross_r:
        c.add(WARN, a, "resistors joining two nets", str(idx.cross_r),
              "ignored in the analysis; check the node naming "
              "(spice_delimiter)")
    bad_r = int((nl.r_val <= 0).sum())
    bad_c = int((nl.c_val <= 0).sum())
    c.add(OK if bad_r == 0 else WARN, a, "resistors with R > 0",
          str(len(nl.r_val) - bad_r),
          "" if bad_r == 0 else "%d with R <= 0 (treated as shorts)" % bad_r)
    c.add(OK if bad_c == 0 else WARN, a, "capacitors with C > 0",
          str(len(nl.c_val) - bad_c),
          "" if bad_c == 0 else "%d with C <= 0" % bad_c)
    if len(nl.c_val):
        lown = rc.cap_la
        f = float((lown >= 0).sum()) / len(lown)
        c.add(_share_status(f), a, "capacitors with a layer", _pct(f),
              "" if f >= 1 else "%d without layer attribute or node layer"
              % int((lown < 0).sum()))
        cc = nl.c_b >= 0
        if cc.any():
            ob = nl.c_b[cc]
            nopos = ~(np.isfinite(nl.node_x[ob]) & np.isfinite(nl.node_y[ob]))
            f = 1.0 - float(nopos.sum()) / len(ob)
            c.add(_share_status(f, 0.99, 0.5), a,
                  "coupling capacitors with both ends placed", _pct(f),
                  "" if f >= 1 else "%d whose other node has no coordinates "
                  "(drawn as a short stick, not mapped to a face)"
                  % int(nopos.sum()))
    shorts = sum(r.graph.n_short for r in res)
    c.add(INFO, a, "shorts merged", str(shorts),
          "resistors <= short_threshold (%g ohm)" % cfg["short_threshold"])
    no_arc = [r.name for r in res if not r.graph.is_power and not r.arcs and
              len(r.graph.e_r)]
    c.add(OK if not no_arc else WARN, a, "signal nets with driver and sink",
          "%d of %d" % (sum(1 for r in res if r.arcs),
                        sum(1 for r in res if not r.graph.is_power)),
          "" if not no_arc else "no arc (no device diffusion pin and no "
          "port driving gates) for %s" % _examples(no_arc))
    opens = []
    for r in res:
        for arc in r.arcs:
            for k in np.nonzero(arc.open)[0]:
                opens.append("%s %s %s" % (r.name, arc.trans,
                                           arc.sink_names[k]))
    c.add(OK if not opens else BAD, a, "sinks connected to their driver",
          "all" if not opens else "%d open" % len(opens),
          "" if not opens else "not connected through resistors: %s" %
          _examples(opens))
    pw = [r for r in res if r.graph.is_power]
    nport = [r.name for r in pw if r.power is not None and not r.power.ok]
    if pw:
        c.add(OK if not nport else WARN, a, "power nets with port and pins",
              "%d of %d" % (len(pw) - len(nport), len(pw)),
              "" if not nport else "no port or no device pin: %s" %
              _examples(nport))
    for w in nl.warnings[:10]:
        c.add(INFO, a, "reader note", "", w)
    if idx is not None and getattr(idx, "cs_ground", None) is not None:
        g = idx.cs_ground
        gl = [nm for i, nm in enumerate(layers.names)
              if getattr(layers, "is_ground", None) is not None and
              layers.is_ground[i]]
        rule = "ground plane %s%s" % (
            "off" if layers.ground_z is None else "z <= %g + %g um" % (
                layers.ground_z, layers.ground_tol),
            ", ground_layers '%s'" % layers.ground_rx.pattern
            if layers.ground_rx is not None else "")
        if g.any():
            caps = np.unique(idx.cs_cap[g])
            oth = idx.cs_other[g]
            lays = sorted(set(layers.names[l] for l in
                              rc.node_canon[oth] if l >= 0))
            c.add(INFO, a, "capacitors to ground layers", "%d (%.4g fF)" % (
                len(caps), float(nl.c_val[caps].sum()) * 1e15),
                "counted as ground, not coupling: other end on %s (%s)" % (
                    ", ".join(lays) or "nodes below the ground plane", rule))
        else:
            c.add(INFO, a, "capacitors to ground layers", "0",
                  "ground layers: %s (%s)" % (", ".join(gl) or "none", rule))
    # ---- layers and structure -------------------------------------------
    a = "%s layers" % label
    if structure is None:
        c.add(INFO, a, "structure file", "none",
              "z of the layers from a fallback order by name; no shapes")
    else:
        unknown = layers.unknown_z
        c.add(OK if not unknown else WARN, a,
              "netlist layers found in the stack",
              "%d of %d" % (len(layers.names) - len(unknown),
                            len(layers.names)),
              "" if not unknown else "(the other %d are not drawn on "
              "shapes, map them with layer_map; their z: %s)" % (
                  len(unknown), _examples(
                      ["%s (%s)" % (u, layers.z_src.get(u, ""))
                       for u in unknown], 10)))
        for w in structure.warnings:
            c.add(WARN, a, "structure file", "", w)
        tc = structure.tag_counts()
        if structure.tags or structure.n_dielectric:
            c.add(INFO, a, "structure shape tags", ", ".join(
                "%d %s" % (tc[k], lab) for k, lab in (
                    ("net", "net"), ("node", "node"),
                    ("float", "floating"), ("device", "device region"),
                    ("other", "other"), ("", "untagged")) if tc.get(k)),
                  "%d dielectric block(s) skipped; floating shapes and "
                  "device regions are never used to place resistors or "
                  "coupling" % structure.n_dielectric)
        snets = structure.tag_nets()
        if snets:
            have = set(n.lower() for n in nl.nets)
            miss = [n for n in snets if n.lower() not in have]
            hit = len(snets) - len(miss)
            c.add(OK if hit else WARN, a,
                  "structure nets found in the netlist",
                  "%d of %d" % (hit, len(snets)),
                  "" if not miss else
                  ("not in this netlist: %s" % _examples(miss, 10)) +
                  ("" if hit else "; net tags are not used to place "
                   "resistors on shapes (names differ?)"))
        se = structure.raw_extent()
        if se is not None:
            s = structure.xy_scale
            se = (se[0] * s, se[1] * s, se[2] * s, se[3] * s)
            m = xy
            if m.any():
                nx0, nx1 = float(nl.node_x[m].min()), float(nl.node_x[m].max())
                ny0, ny1 = float(nl.node_y[m].min()), float(nl.node_y[m].max())
                inside = m & (nl.node_x >= se[0] - 1e-9) & \
                    (nl.node_x <= se[2] + 1e-9) & \
                    (nl.node_y >= se[1] - 1e-9) & (nl.node_y <= se[3] + 1e-9)
                ssz = max(se[2] - se[0], se[3] - se[1])
                nsz = max(nx1 - nx0, ny1 - ny0)
                if ssz > 0 and nsz > 0:
                    ratio = ssz / nsz
                    from .structure import auto_xy_scale
                    sug = auto_xy_scale(structure, (nx0, ny0, nx1, ny1))
                    ok = 0.1 <= ratio <= 10
                    c.add(OK if ok else BAD, a,
                          "structure size vs netlist size", "%.3g x" % ratio,
                          "" if ok else "the structure is %.3g times the "
                          "netlist extent: x/y unit %g um looks wrong, "
                          "struct_xy_scale %g would match" % (ratio, s, sug))
                f = float(inside.sum()) / float(m.sum())
                c.add(_share_status(f, 0.95, 0.5), a,
                      "netlist nodes inside the structure extent", _pct(f),
                      "structure x %.4g..%.4g y %.4g..%.4g um (x/y unit %g "
                      "um), netlist x %.4g..%.4g y %.4g..%.4g um" % (
                          se[0], se[2], se[1], se[3], s, nx0, nx1, ny0, ny1))
    if mapping:
        a = "%s 3D mapping" % label
        tl = sum(v["length"] for v in mapping.values())
        ml = sum(v["mapped_length"] for v in mapping.values())
        if tl > 0:
            f = ml / tl
            c.add(_share_status(f, 0.9, 0.5), a,
                  "wire length on a structure shape", _pct(f),
                  "nets of the 3D view; wires off any shape are drawn with "
                  "a default width and not coloured on the structure")
        for nm in sorted(mapping):
            v = mapping[nm]
            if v["length"] > 0:
                f = v["mapped_length"] / v["length"]
                if f < 0.9:
                    c.add(_share_status(f, 0.9, 0.5), a,
                          "%s wires on a shape" % nm, _pct(f),
                          "%.4g of %.4g um" % (v["mapped_length"],
                                               v["length"]))
            elif v["count"]:
                f = float(v["mapped"]) / v["count"]
                if f < 0.9:
                    c.add(WARN if f >= 0.5 else INFO, a,
                          "%s vias on a shape" % nm, _pct(f),
                          "%d of %d" % (v["mapped"], v["count"]))
    if faces:
        a = "%s 3D mapping" % label
        tot = sum(x[0] for x in faces)
        if tot > 0:
            fo = sum(x[0] * x[1] for x in faces) / tot
            fa = sum(x[0] * x[2] for x in faces) / tot
            c.add(_share_status(min(fo, fa), 0.8, 0.5), a,
                  "coupling mapped to structure faces",
                  "own %s, aggressor %s" % (_pct(fo), _pct(fa)),
                  "weighted by coupling capacitance, nets of the 3D view")
    return c.rows


def text_lines(rows):
    tag = {OK: "OK   ", WARN: "CHECK", BAD: "FAIL ", INFO: "info "}
    out = []
    for r in rows:
        line = "  %s  %-14s %-46s %s" % (tag[r["status"]], r["area"][-14:],
                                         r["item"], r["value"])
        out.append(line.rstrip())
        if r["detail"] and r["status"] != OK:
            out.append("         " + r["detail"])
    return out


def counts(rows):
    return (sum(1 for r in rows if r["status"] == BAD),
            sum(1 for r in rows if r["status"] == WARN))
