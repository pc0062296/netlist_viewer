"""Netlist data model and readers.

Two input formats (same as netlist_cmp):

SPICE netlist + .pos file
    .SUBCKT block I ZN VSS VDD
    Rp1 ZN&p1 ZN&p2 100 [$lvl=..]  node "<net>&<suffix>"; no '&' = net
    C1 ZN&p1 0 1e-17 [$lvl1=.. $lvl2=..]
    XM1 d g s b nch L=..           instance; terminals = instance pins
    .pos: N <node> <x> <y> <layer>    (';N ...' lines are read too)

SPF (DSPF)
    *|DELIMITER #
    *LAYER_MAP / *<lvl> <name>
    *|NET ZN 9e-17
    *|P (ZN X 0 0.1 0.2) // $lvl=1
    *|I (XM0#d XM0 d X 0 0.03 0.04) // $lvl=19
    *|S (ZN#1 0.2 0.5) // $lvl=5
    RA1 ZN#1 ZN#2 15566 $lvl=14
    C1 ZN#1 A#3 1e-17 $lvl1=5 $lvl2=7
    XM0 XM0#d XM0#g XM0#s XM0#b nmos

Layer attributes on R and C lines are optional.  A resistor carries one
layer ($lvl or $layer); a capacitor carries one layer per terminal
($lvl1/$lvl2 or $layer1/$layer2, a single $lvl applies to both).  Without
them the layers of the nodes (.pos / *|S / *|I / *|P) are used.
"""

import io
import math
import os
import re

import numpy as np

_NUM_RE = re.compile(r"^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([a-zA-Z]*)$")
_SUFFIX = {"t": 1e12, "g": 1e9, "k": 1e3, "m": 1e-3, "u": 1e-6,
           "n": 1e-9, "p": 1e-12, "f": 1e-15, "a": 1e-18}
_ATTR_RE = re.compile(r"\$(\w+)\s*=\s*([^\s()]+)")
_PAREN_RE = re.compile(r"\(([^()]*)\)")


class ParseError(Exception):
    pass


def spice_number(text):
    """'1.5k' -> 1500.0; '2meg' -> 2e6; '1e-15F' -> 1e-15."""
    m = _NUM_RE.match(text)
    if not m:
        raise ValueError(text)
    val = float(m.group(1))
    suf = m.group(2).lower()
    if suf:
        if suf.startswith("meg"):
            val *= 1e6
        elif suf.startswith("mil"):
            val *= 25.4e-6
        elif suf[0] in _SUFFIX:
            val *= _SUFFIX[suf[0]]
    return val


class Instance(object):
    __slots__ = ("name", "model", "pins", "dtype")

    def __init__(self, name, model, pins, dtype):
        self.name = name
        self.model = model
        self.pins = pins      # list of (terminal name, node id)
        self.dtype = dtype    # 'p', 'n' or 'o' (other)


class Netlist(object):
    """Flat arrays of nodes, resistors and capacitors.

    node_net[i]   net id of node i
    node_x/y      coordinates in um (nan when unknown)
    node_layer    raw layer id (index into layers) or -1
    r_a, r_b      node ids; r_val ohm; r_layer raw layer id or -1
    c_a, c_b      node ids (c_b == -1: ground); c_val farad;
    c_la, c_lb    raw layer ids or -1
    """

    def __init__(self, path, fmt):
        self.path = path
        self.fmt = fmt
        self.title = os.path.basename(path)
        self.nets = []
        self.net_id = {}
        self.node_names = []
        self.node_id = {}
        self._node_net = []
        self._node_x = []
        self._node_y = []
        self._node_layer = []
        self.layers = []
        self.layer_id = {}
        self.port_nodes = set()
        self.port_nets = set()
        self.r_name = []
        self._r = []          # (a, b, val, layer)
        self.c_name = []
        self._c = []          # (a, b, val, la, lb)
        self.instances = []
        self.spf_net_cap = {}
        self.warnings = []
        self.detailed_nets = set()

    # ---- building ------------------------------------------------------
    def net(self, name):
        i = self.net_id.get(name)
        if i is None:
            i = len(self.nets)
            self.nets.append(name)
            self.net_id[name] = i
        return i

    def layer(self, name):
        if name is None:
            return -1
        i = self.layer_id.get(name)
        if i is None:
            i = len(self.layers)
            self.layers.append(name)
            self.layer_id[name] = i
        return i

    def add_node(self, name, net):
        i = self.node_id.get(name)
        if i is None:
            i = len(self.node_names)
            self.node_names.append(name)
            self.node_id[name] = i
            self._node_net.append(net)
            self._node_x.append(math.nan)
            self._node_y.append(math.nan)
            self._node_layer.append(-1)
        return i

    def set_pos(self, i, x, y, layer):
        self._node_x[i] = x
        self._node_y[i] = y
        if layer >= 0:
            self._node_layer[i] = layer

    def finalize(self):
        self.node_net = np.asarray(self._node_net, dtype=np.int64)
        self.node_x = np.asarray(self._node_x, dtype=float)
        self.node_y = np.asarray(self._node_y, dtype=float)
        self.node_layer = np.asarray(self._node_layer, dtype=np.int64)
        if self._r:
            r = np.asarray(self._r, dtype=float)
            self.r_a = r[:, 0].astype(np.int64)
            self.r_b = r[:, 1].astype(np.int64)
            self.r_val = r[:, 2].copy()
            self.r_layer = r[:, 3].astype(np.int64)
        else:
            self.r_a = self.r_b = self.r_layer = np.zeros(0, np.int64)
            self.r_val = np.zeros(0)
        if self._c:
            c = np.asarray(self._c, dtype=float)
            self.c_a = c[:, 0].astype(np.int64)
            self.c_b = c[:, 1].astype(np.int64)
            self.c_val = c[:, 2].copy()
            self.c_la = c[:, 3].astype(np.int64)
            self.c_lb = c[:, 4].astype(np.int64)
        else:
            self.c_a = self.c_b = self.c_la = self.c_lb = np.zeros(0, np.int64)
            self.c_val = np.zeros(0)
        del self._node_net, self._node_x, self._node_y, self._node_layer
        del self._r, self._c
        self.port_nodes = np.asarray(sorted(self.port_nodes), dtype=np.int64)
        return self

    # ---- queries -------------------------------------------------------
    def summary(self):
        return ("%s (%s): %d nets (%d detailed), %d nodes, %d R, %d C, "
                "%d instances, %d layers" % (
                    self.title, self.fmt, len(self.nets),
                    len(self.detailed_nets), len(self.node_names),
                    len(self.r_val), len(self.c_val), len(self.instances),
                    len(self.layers)))


# ---------------------------------------------------------------------------
# helpers shared by the readers
# ---------------------------------------------------------------------------

def _logical_lines(fh):
    """Lines with '+' continuations joined; yields (line number, text)."""
    buf = None
    start = 0
    for no, raw in enumerate(fh, 1):
        line = raw.rstrip("\r\n")
        s = line.lstrip()
        if s.startswith("+"):
            if buf is not None:
                buf += " " + s[1:]
            continue
        if buf is not None:
            yield start, buf
        buf = line
        start = no
    if buf is not None:
        yield start, buf


def _split_attrs(tokens):
    """Split a token list at the first '$...' or '//' token: the tokens
    before it, and all '$key=value' attributes of the rest of the line
    (a '$' that is not an attribute starts an inline comment)."""
    for i, t in enumerate(tokens):
        if t.startswith("$") or t.startswith("//"):
            attrs = {}
            for m in _ATTR_RE.finditer(" ".join(tokens[i:])):
                attrs[m.group(1).lower()] = m.group(2)
            return tokens[:i], attrs
    return tokens, {}


def _value_token(tokens, attrs, key):
    """Element value: the token after the two nodes, or key=value."""
    for t in tokens[3:]:
        if "=" in t:
            k, _, v = t.partition("=")
            if k.lower() == key:
                return spice_number(v)
            continue
        return spice_number(t)
    raise ValueError("no value")


def _dtype(model, cfg):
    if re.search(cfg["pmos_models"], model):
        return "p"
    if re.search(cfg["nmos_models"], model):
        return "n"
    return "o"


# ---------------------------------------------------------------------------
# SPICE + .pos
# ---------------------------------------------------------------------------

def read_spice(path, cfg, pos_path=None):
    nl = Netlist(path, "spice")
    delim = cfg["spice_delimiter"]
    grounds = set(cfg["ground_nodes"])
    mos_terms = cfg["mos_terminals"]
    raw_c = []
    raw_inst = []

    def node(name):
        i = nl.node_id.get(name)
        if i is not None:
            return i
        net = name.split(delim, 1)[0] if delim and delim in name else name
        return nl.add_node(name, nl.net(net))

    with io.open(path, "r", errors="replace") as fh:
        for no, line in _logical_lines(fh):
            s = line.strip()
            if not s or s[0] in "*;":
                continue
            tokens, attrs = _split_attrs(s.split())
            if not tokens:
                continue
            head = tokens[0]
            c0 = head[0].upper()
            try:
                if head.startswith("."):
                    kw = head.lower()
                    if kw == ".subckt" and len(tokens) >= 2:
                        for p in tokens[2:]:
                            if "=" not in p:
                                nl.port_nets.add(p)
                    continue
                if c0 == "R":
                    if len(tokens) < 4:
                        raise ValueError("short line")
                    a, b = tokens[1], tokens[2]
                    if a in grounds or b in grounds:
                        nl.warnings.append("%s:%d resistor to ground ignored"
                                           % (path, no))
                        continue
                    val = _value_token(tokens, attrs, "r")
                    lay = attrs.get("lvl", attrs.get("layer"))
                    nl.r_name.append(head)
                    nl._r.append((node(a), node(b), val,
                                  nl.layer(lay) if lay is not None else -1))
                elif c0 == "C":
                    if len(tokens) < 4:
                        raise ValueError("short line")
                    val = _value_token(tokens, attrs, "c")
                    raw_c.append((head, tokens[1], tokens[2], val, attrs))
                elif c0 in "XM":
                    nodes = [t for t in tokens[1:] if "=" not in t]
                    if len(nodes) < 2:
                        raise ValueError("instance without model")
                    raw_inst.append((head, nodes[-1], nodes[:-1]))
            except ValueError as e:
                raise ParseError("%s:%d: cannot read %r (%s)" % (
                    path, no, s[:80], e))

    for name, a, b, val, attrs in raw_c:
        _add_cap(nl, name, a, b, val, attrs, grounds, node)
    for name, model, nodes in raw_inst:
        dt = _dtype(model, cfg)
        pins = []
        for k, nm in enumerate(nodes):
            if dt != "o" and k < len(mos_terms):
                term = mos_terms[k]
            else:
                term = "p%d" % (k + 1)
            pins.append((term, node(nm)))
        nl.instances.append(Instance(name, model, pins, dt))
    noport = []
    for p in nl.port_nets:
        i = nl.node_id.get(p)
        if i is not None:
            nl.port_nodes.add(i)
        elif p in nl.net_id:
            noport.append(p)
    if noport:
        nl.warnings.append("%s: ports without a node of the same name (no "
                           "port driver / sink for them): %s" % (
                               path, ", ".join(sorted(noport)[:20])))

    if pos_path is None:
        cand = os.path.splitext(path)[0] + ".pos"
        if os.path.exists(cand):
            pos_path = cand
        elif os.path.exists(path + ".pos"):
            pos_path = path + ".pos"
    if pos_path:
        read_pos(nl, pos_path)
    else:
        nl.warnings.append("%s: no .pos file, nodes have no coordinates"
                           % path)
    for i in range(len(nl.nets)):
        nl.detailed_nets.add(i)
    return nl.finalize()


def read_pos(nl, path):
    unknown = 0
    twice = 0
    seen = {}
    with io.open(path, "r", errors="replace") as fh:
        for no, line in enumerate(fh, 1):
            s = line.strip()
            if s.startswith(";"):
                s = s[1:].strip()
            if not s or s[0] not in "Nn":
                continue
            t = s.split()
            if t[0] not in ("N", "n") or len(t) < 4:
                continue
            i = nl.node_id.get(t[1])
            if i is None:
                unknown += 1
                continue
            try:
                x = float(t[2])
                y = float(t[3])
            except ValueError:
                raise ParseError("%s:%d: bad coordinates %r" % (path, no, s))
            lay = nl.layer(t[4]) if len(t) >= 5 else -1
            prev = seen.get(i)
            if prev is not None and prev != (x, y, lay):
                twice += 1
            seen[i] = (x, y, lay)
            nl.set_pos(i, x, y, lay)
    if unknown:
        nl.warnings.append("%s: %d nodes not in the netlist were skipped"
                           % (path, unknown))
    if twice:
        nl.warnings.append("%s: %d nodes are listed again with another "
                           "position or layer (the last line is used)"
                           % (path, twice))


def _add_cap(nl, name, a, b, val, attrs, grounds, node):
    if "lvl1" in attrs or "lvl2" in attrs:
        la, lb = attrs.get("lvl1"), attrs.get("lvl2")
    elif "layer1" in attrs or "layer2" in attrs:
        la, lb = attrs.get("layer1"), attrs.get("layer2")
    else:
        la = lb = attrs.get("lvl", attrs.get("layer"))
    ga = a in grounds
    gb = b in grounds
    if ga and gb:
        return
    if ga:
        a, b = b, a
        la, lb = lb, la
    na = node(a)
    nb = -1 if (ga or gb) else node(b)
    nl.c_name.append(name)
    nl._c.append((na, nb, val, nl.layer(la) if la is not None else -1,
                  nl.layer(lb) if (lb is not None and nb >= 0) else -1))


# ---------------------------------------------------------------------------
# SPF (DSPF)
# ---------------------------------------------------------------------------

def read_spf(path, cfg):
    nl = Netlist(path, "spf")
    delim = "#"
    grounds = set(cfg["ground_nodes"])
    mos_terms = cfg["mos_terminals"]
    lvl_names = {}
    pin_term = {}          # node name -> instance pin name (from *|I)
    raw_r = []             # (name, a, b, val, attrs, net)
    raw_c = []             # (name, a, b, val, attrs, net)
    raw_inst = []
    declared = {}          # node name -> (net, x, y, lvl)
    cur_net = None
    in_layer_map = False

    with io.open(path, "r", errors="replace") as fh:
        for no, line in _logical_lines(fh):
            s = line.strip()
            if not s:
                continue
            if s.startswith("*"):
                if s.startswith("*|"):
                    in_layer_map = False
                    key, _, rest = s[2:].partition(" ")
                    key = key.upper()
                    rest = rest.strip()
                    if key == "DELIMITER" and rest:
                        delim = rest.split()[0]
                    elif key == "GROUND_NET" and rest:
                        grounds.add(rest.split()[0])
                    elif key == "NET":
                        t = rest.split()
                        if not t:
                            raise ParseError("%s:%d: *|NET without name"
                                             % (path, no))
                        cur_net = t[0]
                        nl.detailed_nets.add(nl.net(cur_net))
                        if len(t) > 1:
                            try:
                                nl.spf_net_cap[cur_net] = spice_number(t[1])
                            except ValueError:
                                pass
                    elif key in ("P", "I", "S"):
                        m = _PAREN_RE.search(rest)
                        if not m or cur_net is None:
                            raise ParseError("%s:%d: cannot read %r"
                                             % (path, no, s[:80]))
                        f = m.group(1).split()
                        lv = _lvl_of(rest)
                        try:
                            if key == "P":
                                nm = f[0]
                                xy = f[3:5]
                                nl.port_nets.add(cur_net)
                            elif key == "I":
                                nm = f[0]
                                xy = f[5:7]
                                pin_term[nm] = f[2]
                            else:
                                nm = f[0]
                                xy = f[1:3]
                            x = float(xy[0]) if len(xy) == 2 else math.nan
                            y = float(xy[1]) if len(xy) == 2 else math.nan
                        except (ValueError, IndexError):
                            raise ParseError("%s:%d: cannot read %r"
                                             % (path, no, s[:80]))
                        declared[nm] = (cur_net, x, y, lv, key == "P")
                    continue
                if s.upper().startswith("*LAYER_MAP"):
                    in_layer_map = True
                    continue
                if in_layer_map:
                    t = s[1:].split()
                    if len(t) >= 2 and t[0].isdigit():
                        lvl_names[t[0]] = t[1]
                        continue
                    in_layer_map = False
                continue
            in_layer_map = False
            tokens, attrs = _split_attrs(s.split())
            if not tokens:
                continue
            head = tokens[0]
            c0 = head[0].upper()
            try:
                if head.startswith("."):
                    if head.lower() == ".subckt":
                        for p in tokens[2:]:
                            if "=" not in p:
                                nl.port_nets.add(p)
                    continue
                if c0 == "R":
                    val = _value_token(tokens, attrs, "r")
                    raw_r.append((head, tokens[1], tokens[2], val, attrs,
                                  cur_net))
                elif c0 == "C":
                    val = _value_token(tokens, attrs, "c")
                    raw_c.append((head, tokens[1], tokens[2], val, attrs,
                                  cur_net))
                elif c0 in "XM":
                    nodes = [t for t in tokens[1:] if "=" not in t]
                    if len(nodes) >= 2:
                        raw_inst.append((head, nodes[-1], nodes[:-1]))
            except (ValueError, IndexError) as e:
                raise ParseError("%s:%d: cannot read %r (%s)" % (
                    path, no, s[:80], e))

    def lname(v):
        if v is None:
            return None
        return lvl_names.get(v, v if not v.isdigit() else "lvl" + v)

    # nodes declared in net sections
    for nm, (net, x, y, lv, is_port) in declared.items():
        i = nl.add_node(nm, nl.net(net))
        nl.set_pos(i, x, y, nl.layer(lname(lv)) if lv is not None else -1)
        if is_port:
            nl.port_nodes.add(i)

    _inst_names = set(r[0] for r in raw_inst)

    def node(name, ctx_net):
        i = nl.node_id.get(name)
        if i is not None:
            return i
        if name in nl.net_id:
            return nl.add_node(name, nl.net_id[name])
        if delim in name:
            pre = name.split(delim, 1)[0]
            if pre in nl.net_id and pre not in _inst_names:
                return nl.add_node(name, nl.net_id[pre])
        if ctx_net is not None:
            return nl.add_node(name, nl.net(ctx_net))
        net = name.split(delim, 1)[0] if delim in name else name
        return nl.add_node(name, nl.net(net))

    for name, a, b, val, attrs, net in raw_r:
        if a in grounds or b in grounds:
            continue
        lay = lname(attrs.get("lvl", attrs.get("layer")))
        nl.r_name.append(name)
        nl._r.append((node(a, net), node(b, net), val, nl.layer(lay)))

    def cnode(name, ctx_net):
        # the second node of a coupling cap may belong to another net:
        # do not assign it to the current net unless declared there
        i = nl.node_id.get(name)
        if i is not None:
            return i
        return node(name, None)

    for name, a, b, val, attrs, net in raw_c:
        if "lvl1" in attrs or "lvl2" in attrs:
            la, lb = attrs.get("lvl1"), attrs.get("lvl2")
        elif "layer1" in attrs or "layer2" in attrs:
            la, lb = attrs.get("layer1"), attrs.get("layer2")
        else:
            la = lb = attrs.get("lvl", attrs.get("layer"))
        ga, gb = a in grounds, b in grounds
        if ga and gb:
            continue
        if ga:
            a, b, la, lb = b, a, lb, la
        na = node(a, net) if nl.node_id.get(a) is None else nl.node_id[a]
        nb = -1 if (ga or gb) else cnode(b, net)
        nl.c_name.append(name)
        nl._c.append((na, nb, val, nl.layer(lname(la)),
                      nl.layer(lname(lb)) if nb >= 0 else -1))

    unconnected = 0
    for name, model, nodes in raw_inst:
        dt = _dtype(model, cfg)
        pins = []
        for k, nm in enumerate(nodes):
            if nm in grounds:
                continue
            term = pin_term.get(nm)
            if term is None:
                term = mos_terms[k] if (dt != "o" and k < len(mos_terms)) \
                    else "p%d" % (k + 1)
            i = nl.node_id.get(nm)
            if i is None and nm in nl.net_id:
                i = nl.add_node(nm, nl.net_id[nm])
            if i is None:
                unconnected += 1
                continue
            pins.append((term, i))
        nl.instances.append(Instance(name, model, pins, dt))
    if unconnected:
        nl.warnings.append("%s: %d instance pins are not in any net"
                           % (path, unconnected))
    for p in nl.port_nets:
        i = nl.node_id.get(p)
        if i is not None:
            nl.port_nodes.add(i)
    return nl.finalize()


def _lvl_of(text):
    m = re.search(r"\$lvl\s*=\s*(\w+)", text)
    if m:
        return m.group(1)
    m = re.search(r"\$layer\s*=\s*([^\s()]+)", text)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------

def detect_format(path):
    with io.open(path, "r", errors="replace") as fh:
        for k, line in enumerate(fh):
            s = line.strip().upper()
            if s.startswith("*|DSPF") or s.startswith("*|NET") or \
                    s.startswith("*|DELIMITER") or s.startswith("*LAYER_MAP"):
                return "spf"
            if k > 2000:
                break
    ext = os.path.splitext(path)[1].lower()
    if ext in (".spf", ".dspf"):
        return "spf"
    return "spice"


def read_netlist(path, cfg, pos=None, fmt=None):
    if not os.path.exists(path):
        raise ParseError("%s: no such file" % path)
    fmt = fmt or detect_format(path)
    if fmt == "spf":
        return read_spf(path, cfg)
    return read_spice(path, cfg, pos)
