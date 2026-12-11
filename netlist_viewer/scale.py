"""Write a copy of a netlist with the resistance and capacitance of some
layers scaled (the what-if of the page, as a real netlist).

Only the values of R and C element lines change; every other line,
attribute and continuation stays as it is, so the new file can replace
the old one in a simulation deck and be compared with it line by line.
The rules are the ones of the What-if page:

  resistor   x r[class] x r[merged layer of the class] x all_r
             (class = layer or via layer name)
  capacitor  to ground (or a ground layer / ground_z node), or the other
             layer unknown:   x c[layer]        (Ctotal of the layer)
             two layers:      x (c[layer1] + c[layer2]) / 2
             then             x g[cap group of the layer pair]
             ground:          x cg[own layer] x all_cg     (Cground)
             else:            x cc[coupling group] x all_cc (Ccoupling)
             and              x all_c
  c[layer] = c[layer name] x c[merged layer name], cg the same; the
  coupling group of a pair is its cap group, else 'A <-> B' (merged
  names, the lower layer first, as the page shows it)

Scaling file (YAML, exported by the What-if page):

  r: {M2: 0.7, VIA1: 1.2, a: 1.1}     # layers or merged layers
  c: {M2: 1.3}                         # Ctotal of layers
  cg: {M1: 0.9}                        # Cground of layers
  cc: {cf: 1.2, 'M1 <-> M2': 1.1}     # Ccoupling of coupling groups (a
                                       # pair in either order)
  g: {cf: 1.2}                         # cap groups (every pair of it)
  all_r: 1.0
  all_c: 1.0
  all_cc: 1.0
  all_cg: 1.0
  layer_merge: {a: ['a\\d+']}        # the groups of the page (optional;
  cap_groups: {cf: ['a_poly <-> nsd']} # else those of the settings)
"""

import io
import os
import re

import numpy as np
import yaml

from .netlist import _NUM_RE
from .groups import swap_pair

_TOK = re.compile(r"\S+")


class ScaleError(Exception):
    pass


TABLES = ("r", "c", "g", "cc", "cg")
GLOBALS = ("all_r", "all_c", "all_cc", "all_cg")


def empty_scaling():
    """A scaling that changes nothing."""
    sc = dict((k, {}) for k in TABLES)
    sc.update((k, 1.0) for k in GLOBALS)
    sc["merge"] = sc["cap"] = None
    return sc


def load_scaling(path=None, r_args=(), c_args=(), g_args=(), cc_args=(),
                 cg_args=()):
    """{'r': {name_lower: f}, 'c', 'g', 'cc', 'cg': the same, 'all_r',
    'all_c', 'all_cc', 'all_cg': f, 'merge': table or None, 'cap': table
    or None}."""
    sc = empty_scaling()
    if path:
        with open(path) as fh:
            data = yaml.safe_load(fh) or {}
        if not isinstance(data, dict):
            raise ScaleError("%s: expected a mapping (r:, c:, cg:, cc:, g:, "
                             "all_r:, all_c:, all_cc:, all_cg:)" % path)
        for key in TABLES:
            for k, v in (data.get(key) or {}).items():
                sc[key][str(k).lower()] = float(v)
        for key in GLOBALS:
            if data.get(key) is not None:
                sc[key] = float(data[key])
        for key, dst in (("layer_merge", "merge"), ("cap_groups", "cap")):
            if data.get(key) is not None:
                if not isinstance(data[key], dict):
                    raise ScaleError("%s: %s must be a mapping" % (path, key))
                sc[dst] = data[key]
    for key, args in (("r", r_args), ("c", c_args), ("g", g_args),
                      ("cc", cc_args), ("cg", cg_args)):
        for a in args or ():
            if "=" not in a:
                raise ScaleError("--%s needs NAME=FACTOR, got %r" % (key, a))
            k, v = a.split("=", 1)
            sc[key][k.strip().lower()] = float(v)
    return sc


def describe(sc):
    parts = []
    for key, lab in (("r", "R"), ("c", "Ctotal"), ("cg", "Cground"),
                     ("cc", "Ccoupling"), ("g", "C group")):
        if sc.get(key):
            parts.append(lab + " " + ", ".join(
                "%s x%g" % kv for kv in sorted(sc[key].items())))
    for key, lab in (("all_r", "all R"), ("all_c", "all C"),
                     ("all_cc", "all Ccoupling"), ("all_cg", "all Cground")):
        if sc.get(key, 1.0) != 1.0:
            parts.append("%s x%g" % (lab, sc[key]))
    return "; ".join(parts) or "no change"


def grouping_for(layers, cfg, sc):
    """The layer groups of the scaling file, else of the settings."""
    from .groups import Grouping
    merge = sc["merge"] if sc.get("merge") is not None else \
        cfg.get("layer_merge")
    cap = sc["cap"] if sc.get("cap") is not None else cfg.get("cap_groups")
    return Grouping(layers.names, merge, cap)


def cap_ends(nl, rc, layers):
    """Per capacitor of the netlist (own layer, other layer) as the
    analysis sees it from the signal side: -2 = ground (no second node,
    a node of a ground layer or at / below ground_z), -1 = unknown."""
    n = len(nl.c_val)
    la = np.asarray(rc.cap_la) if n else np.zeros(0, np.int64)
    lb = np.asarray(rc.cap_lb) if n else np.zeros(0, np.int64)
    if not n:
        return la, lb
    gnode = layers.ground_nodes(nl, rc) if hasattr(layers, "ground_nodes") \
        else np.zeros(len(nl.node_net), dtype=bool)
    glay = np.append(np.asarray(layers.is_ground, dtype=bool), False) \
        if hasattr(layers, "is_ground") else np.zeros(len(layers.names) + 1,
                                                       dtype=bool)
    b = nl.c_b
    hb = b >= 0
    gb = ~hb | (hb & gnode[np.where(hb, b, 0)]) | (glay[lb] & (lb >= 0))
    ga = gnode[nl.c_a] | (glay[la] & (la >= 0))
    own = np.where(~gb & ga, lb, la)
    oth = np.where(gb | ga, -2, lb)
    return own, oth


def factors(nl, rc, layers, sc, grouping=None, cfg=None):
    """Scale factor per resistor and per capacitor of the netlist and the
    names of the scaling file that match nothing."""
    if grouping is None:
        grouping = grouping_for(layers, cfg or {}, sc)
    rf = np.array([grouping.r_factor(n, sc) for n in rc.names]) \
        if len(rc.names) else np.zeros(0)
    fr = rf[rc.cls] if len(rc.cls) else np.zeros(0)
    own, oth = cap_ends(nl, rc, layers)
    codes = np.array([grouping.code(int(a), int(b)) for a, b in
                      zip(own, oth)], dtype=np.int64)
    if len(codes):
        uc, inv = np.unique(codes, return_inverse=True)
        fc = np.array(grouping.code_factors(uc, sc))[inv]
    else:
        fc = np.zeros(0)
    names = set(n.lower() for n in layers.names) | set(
        m.lower() for m in grouping.members) | set(["?"])
    labels = set(g.lower() for g, _ in grouping.groups)
    for c in (uc if len(codes) else []):
        if grouping.decode(c)[1] != -2:
            lab = grouping.pair_label(c).lower()
            labels.add(lab)
            labels.add(swap_pair(lab))
    unused = []
    for key, pool in (("r", set(n.lower() for n in rc.names) | set(
            m.lower() for m in grouping.members)), ("c", names),
            ("cg", names), ("cc", labels),
            ("g", set(g.lower() for g, _ in grouping.groups))):
        for k in sc.get(key, {}):
            if k not in pool:
                unused.append("%s:%s" % (key, k))
    return fr, fc, unused


def _fmt(v):
    return "%.9g" % v


def _value_index(toks, key):
    """Index of the value token of an element line (tokens without '+')
    and whether it is written as key=value."""
    for i, t in enumerate(toks[3:], 3):
        if t.startswith("$") or t.startswith("//"):
            break
        if "=" in t:
            k, _, v = t.partition("=")
            if k.lower() == key:
                return i, True
            continue
        if _NUM_RE.match(t):
            return i, False
        break
    return None, False


def rewrite(path, out_path, nl, fr, fc, header, fmt, extra=None,
            gnd="0"):
    """Copy path to out_path with the R / C values scaled.  extra:
    capacitors to add, [[capacitor index, node, farad]]: each one to
    the ground node gnd, written after the line of that capacitor (same
    subcircuit, same *|NET section)."""
    add = {}
    for k, node, v in extra or ():
        add.setdefault(int(k), []).append((int(node), float(v)))
    rpos = {}
    for k, nm in enumerate(nl.r_name):
        rpos.setdefault(nm, []).append(k)
    cpos = {}
    for k, nm in enumerate(nl.c_name):
        cpos.setdefault(nm, []).append(k)
    seen_r = {}
    seen_c = {}
    # SPF: *|NET totals follow the scaled capacitors of each net
    net_ratio = {}
    if fmt == "spf" and len(nl.c_val):
        na = nl.node_net[nl.c_a]
        nb = np.where(nl.c_b >= 0, nl.node_net[np.where(nl.c_b >= 0,
                                                        nl.c_b, 0)], -1)
        old = np.bincount(na, weights=nl.c_val, minlength=len(nl.nets))
        new = np.bincount(na, weights=nl.c_val * fc, minlength=len(nl.nets))
        two = (nb >= 0) & (nb != na)
        old += np.bincount(nb[two], weights=nl.c_val[two],
                           minlength=len(nl.nets))
        new += np.bincount(nb[two], weights=(nl.c_val * fc)[two],
                           minlength=len(nl.nets))
        for k, lst in add.items():
            for node, v in lst:
                new[nl.node_net[node]] += v
        for i, n in enumerate(nl.nets):
            if old[i] > 0:
                net_ratio[n] = new[i] / old[i]
    with io.open(path, "r", errors="replace") as fh:
        lines = fh.read().splitlines()
    groups = []                          # [first, last] physical lines
    for i, line in enumerate(lines):
        if line.lstrip().startswith("+") and groups:
            groups[-1][1] = i
        else:
            groups.append([i, i])
    changed = 0
    dropped = 0                          # capacitors commented out
    after = {}                           # line -> lines to write after it
    for g0, g1 in groups:
        first = lines[g0].strip()
        if not first:
            continue
        if fmt == "spf" and first.upper().startswith("*|NET"):
            t = first.split()
            if len(t) >= 3 and t[1] in net_ratio and _NUM_RE.match(t[2]):
                ms = list(_TOK.finditer(lines[g0]))
                v = float(_NUM_RE.match(t[2]).group(1)) * net_ratio[t[1]]
                m = ms[2]
                lines[g0] = lines[g0][:m.start()] + _fmt(v) + \
                    lines[g0][m.end():]
            continue
        c0 = first[0].upper()
        if c0 not in "RC" or first.startswith("*"):
            continue
        # tokens (text, line, start, end) over the physical lines of the
        # element; the '+' of a continuation line is not a token
        toks = []
        for li in range(g0, g1 + 1):
            for j, m in enumerate(_TOK.finditer(lines[li])):
                txt, a0 = m.group(), m.start()
                if li > g0 and j == 0 and txt.startswith("+"):
                    txt, a0 = txt[1:], a0 + 1
                    if not txt:
                        continue
                toks.append((txt, li, a0, m.end()))
        words = [t[0] for t in toks]
        name = words[0]
        if c0 == "R":
            lst, seen, fac = rpos, seen_r, fr
        else:
            lst, seen, fac = cpos, seen_c, fc
        k = seen.get(name, 0)
        seen[name] = k + 1
        if name not in lst or k >= len(lst[name]):
            continue
        if c0 == "C" and lst[name][k] in add:
            ci = lst[name][k]
            for node, v in add[ci]:
                tok = nl.node_names[node]
                for w in words[1:3]:
                    if nl.node_id.get(w) == node:
                        tok = w
                after.setdefault(g1, []).append(
                    "Cnlv%d_%d %s %s %s" % (ci, len(after.get(g1, [])), tok,
                                           gnd, _fmt(v)))
        f = float(fac[lst[name][k]])
        if f == 1.0:
            continue
        if f == 0.0 and c0 == "C":
            # a capacitor left out: its lines commented out, not a
            # value 0 (a node with nothing else is then gone, not
            # floating)
            for li in range(g0, g1 + 1):
                lines[li] = "*" + lines[li]
            dropped += 1
            continue
        vi, kv = _value_index(words, "r" if c0 == "R" else "c")
        if vi is None:
            continue
        txt, li, a, b = toks[vi]
        if kv:
            key, _, val = txt.partition("=")
            new = key + "=" + _fmt(float(_NUM_RE.match(val).group(1)) *
                                   _suffix(val) * f)
        else:
            new = _fmt(float(_NUM_RE.match(txt).group(1)) * _suffix(txt) * f)
        lines[li] = lines[li][:a] + new + lines[li][b:]
        changed += 1
    with io.open(out_path, "w", encoding="ascii", errors="replace",
                 newline="\n") as fh:
        fh.write("* netlist_viewer scale: %s\n" % header)
        fh.write("* scaled copy of %s\n" % os.path.basename(path))
        if dropped:
            fh.write("* %d capacitors commented out\n" % dropped)
        if after:
            fh.write("* %d capacitors to ground added (Cnlv...)\n" % sum(
                len(v) for v in after.values()))
            out = []
            for i, line in enumerate(lines):
                out.append(line)
                out.extend(after.get(i, ()))
            lines = out
        fh.write("\n".join(lines) + "\n")
    return changed


def _suffix(text):
    from .netlist import spice_number
    m = _NUM_RE.match(text)
    base = float(m.group(1))
    return spice_number(text) / base if base != 0 else 1.0
