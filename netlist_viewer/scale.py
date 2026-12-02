"""Write a copy of a netlist with the resistance and capacitance of some
layers scaled (the what-if of the page, as a real netlist).

Only the values of R and C element lines change; every other line,
attribute and continuation stays as it is, so the new file can replace
the old one in a simulation deck and be compared with it line by line.
The rules are the ones of the What-if page:

  resistor   x r[class] * all_r        (class = layer or via layer name)
  capacitor  ground or same layer: x c[layer] * all_c
             between two layers:   x (c[layer1] + c[layer2]) / 2 * all_c

Scaling file (YAML, exported by the What-if page):

  r: {M2: 0.7, VIA1: 1.2}
  c: {M2: 1.3}
  all_r: 1.0
  all_c: 1.0
"""

import io
import os
import re

import numpy as np
import yaml

from .netlist import _NUM_RE

_TOK = re.compile(r"\S+")


class ScaleError(Exception):
    pass


def load_scaling(path=None, r_args=(), c_args=()):
    """{'r': {name_lower: f}, 'c': {...}, 'all_r': f, 'all_c': f}."""
    sc = {"r": {}, "c": {}, "all_r": 1.0, "all_c": 1.0}
    if path:
        with open(path) as fh:
            data = yaml.safe_load(fh) or {}
        if not isinstance(data, dict):
            raise ScaleError("%s: expected a mapping (r:, c:, all_r:, "
                             "all_c:)" % path)
        for key in ("r", "c"):
            for k, v in (data.get(key) or {}).items():
                sc[key][str(k).lower()] = float(v)
        for key in ("all_r", "all_c"):
            if data.get(key) is not None:
                sc[key] = float(data[key])
    for key, args in (("r", r_args), ("c", c_args)):
        for a in args or ():
            if "=" not in a:
                raise ScaleError("--%s needs LAYER=FACTOR, got %r" % (key, a))
            k, v = a.split("=", 1)
            sc[key][k.strip().lower()] = float(v)
    return sc


def describe(sc):
    parts = []
    if sc["r"]:
        parts.append("R " + ", ".join("%s x%g" % kv
                                      for kv in sorted(sc["r"].items())))
    if sc["c"]:
        parts.append("C " + ", ".join("%s x%g" % kv
                                      for kv in sorted(sc["c"].items())))
    if sc["all_r"] != 1.0:
        parts.append("all R x%g" % sc["all_r"])
    if sc["all_c"] != 1.0:
        parts.append("all C x%g" % sc["all_c"])
    return "; ".join(parts) or "no change"


def factors(nl, rc, layers, sc):
    """Scale factor per resistor and per capacitor of the netlist."""
    rf = np.array([sc["r"].get(n.lower(), 1.0) for n in rc.names]) \
        if len(rc.names) else np.zeros(0)
    fr = (rf[rc.cls] if len(rc.cls) else np.zeros(0)) * sc["all_r"]
    names = list(layers.names) + ["?"]
    cf = np.array([sc["c"].get(n.lower(), 1.0) for n in names])
    nL = len(layers.names)
    own = np.where(rc.cap_la >= 0, rc.cap_la, nL)
    oth = np.where((nl.c_b >= 0) & (rc.cap_lb >= 0), rc.cap_lb, own)
    fc = 0.5 * (cf[own] + cf[oth]) * sc["all_c"] if len(own) else \
        np.zeros(0)
    unused = []
    for key, pool in (("r", set(n.lower() for n in rc.names)),
                      ("c", set(n.lower() for n in names))):
        for k in sc[key]:
            if k not in pool:
                unused.append("%s:%s" % (key, k))
    return fr, fc, unused


def _fmt(v):
    return "%.6g" % v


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


def rewrite(path, out_path, nl, fr, fc, header, fmt):
    """Copy path to out_path with the R / C values scaled."""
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
        f = float(fac[lst[name][k]])
        if f == 1.0:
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
        fh.write("\n".join(lines) + "\n")
    return changed


def _suffix(text):
    from .netlist import spice_number
    m = _NUM_RE.match(text)
    base = float(m.group(1))
    return spice_number(text) / base if base != 0 else 1.0
