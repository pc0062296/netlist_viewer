"""Structure file reader (3D geometry of metal / via / poly / ... shapes).

The file has three parts:

  ; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
  ; z=10.22
  ;  M13
  ; z=7.3
  ; VIA12
  ; z=7.12
  ; VIA12, layerx
  ; z=6
  ; M12, M12a, M12b
  ...
      z boundaries (top down or bottom up) and between two of them the
      layers present in that slab.  A layer listed in several slabs spans
      all of them (VIA12 above: 6 .. 7.3, layerx: 6 .. 7.12).  Text after
      the number of a z line is a comment; 'z=0 --- groundplane ----'
      also marks the ground plane.

  ; LAYERS (FROM THE TECHNOLOGY FILE)...
  layer M1 ... ID=1 ...
  conformalLayer n_gpoly_var:qwer ... ID=333 ...
      <kind> <name> ... ID=<n>: the layer numbers used in the body.
  layer a_dr ID=2 capLayer=1 plotLayer=1
      the shapes of ID 2 are drawn with the name and z of another id:
      plotLayer > capLayer > own ID, the first with a z in the stack.
  layer a 0.1 0.2 ID=1 ...
      two numbers right after the name: z bottom and z top of the layer.
      They win over the '; z=' stack above; both are compared and the
      differences are listed in layers_debug.txt (and as a warning).

  ;*************** BODY ******************
  (setLayer 41
  100 20 110 30)                  rectangle x1 y1 x2 y2 (z from the stack)
  (setLayer 2
  200 40 220 50
  200 60 220 70)                  several rectangles, one per line
  (setLayer 55
  poly 2.2 3.2
  (123 20
  125 21
  123 21))                        polygon x y ..., z from 2.2 to 3.2
  (setLayer 33
  200 40 1 220 44 3)              box x1 y1 z1 x2 y2 z2

  A header line before a block tags the shapes of the blocks that follow
  it, up to the next header:

  simpleFloat / complexFloat      floating metal (no signal)
  net VDD                         shapes of net VDD
  node 1 1&p1 ...                 shapes of node 1&p1 of net 1
                                  (read as: node <net> <node> ...)
  deviceRegion ; device111        device channel, named by the text
                                  after ';' (or after the keyword)
  dielectricLayer name ; 3.9      background dielectric: the block that
  (x1 y1 z1 x2 y2 z2 ...)         follows is skipped
  RCchecksum ...                  end of the body; the rest is not read

  Other header words are kept as a tag of kind 'other' with a warning.
  Text after ';' on a body line is a comment.

x/y are scaled by struct_xy_scale (auto: matched to the netlist extent),
z by struct_z_scale.
"""

import io
import math
import re
from array import array

import numpy as np

# a z line of the stack; text after the number is a comment
# ('z=0 --- groundplane ----')
_Z_RE = re.compile(r"^z\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
                   r"(.*)$")
_NAME_RE = re.compile(r"^[A-Za-z_][\w:.\-+$]*$")
_LAYER_RE = re.compile(r"^\s*(\w+)\s+(\S+).*?\bID\s*=\s*(-?\d+)")
_TOK_RE = re.compile(r"\(|\)|[^\s()]+")
_PLOT_RE = re.compile(r"\bplotLayer\s*=\s*(-?\d+)", re.I)
# z of a layer line and of the '; z=' stack agree within this (file units)
_Z_TOL = 1e-6
_CAP_RE = re.compile(r"\bcapLayer\s*=\s*(-?\d+)", re.I)
_NUM_START = frozenset("0123456789-+.")

# tag kinds
FLOAT, NET, NODE, DEVICE, OTHER = "float", "net", "node", "device", "other"
HEADERS = {"simplefloat": FLOAT, "complexfloat": FLOAT, "net": NET,
           "node": NODE, "deviceregion": DEVICE,
           "dielectriclayer": "dielectric", "rcchecksum": "end"}


class StructureError(Exception):
    pass


class Structure(object):
    """stack: name -> (z_bottom, z_top) in file units
    layer_name: id -> name; layer_kind: id -> kind keyword
    boxes: arrays lid, x1, y1, x2, y2, z1, z2 (z nan: from the stack)
    polys: list of (lid, z1, z2, vertices (n, 2) array)
    tags: list of dicts kind (float / net / node / device / other), sub
        (header word), net, node, name; b_tag / p_tag: tag index of every
        box / polygon, -1 for none
    """

    def __init__(self, path):
        self.path = path
        self.stack = {}
        self.stack_order = []
        self.layer_name = {}
        self.layer_kind = {}
        self.warnings = []
        self.xy_scale = 1.0
        self.z_scale = 1.0
        self.unknown_words = 0
        self.n_lines = 0
        self.tags = []
        self.p_tag = []
        self.n_dielectric = 0
        self.checksum = None
        self.unknown_headers = {}
        self.ground_z_raw = None    # z of a 'z=... groundplane' line
        self.layer_plot = {}        # id -> plotLayer id
        self.layer_cap = {}         # id -> capLayer id
        self.layer_draw = {}        # id -> (drawn as id or None, how)
        self.layer_line_z = {}      # id -> (z bottom, z top) of its line
        self.stack_comment = {}     # name -> z from the '; z=' lines
        self.stack_src = {}         # name -> 'layer line' / '; z= stack'
        self.z_compare = []         # (name, line z, '; z=' z, status)
        self.z_line_notes = []
        self.own_z = False          # shapes: own z before plotLayer z
        self.shape_count = {}
        self.notes = []

    def tag_counts(self):
        """Shapes per tag kind ('' for untagged)."""
        out = {}
        kinds = [t["kind"] for t in self.tags]
        tb = np.asarray(self.b_tag, dtype=np.int64)
        tp = np.asarray(self.p_tag, dtype=np.int64)
        for t in np.concatenate([tb, tp]) if len(tb) + len(tp) else []:
            k = kinds[t] if t >= 0 else ""
            out[k] = out.get(k, 0) + 1
        return out

    def _has_z(self, i):
        nm = self.layer_name.get(i)
        return nm is not None and (nm in self.stack or
                                   nm.lower() in self._ci)

    def resolve_layers(self):
        """layer_draw[id] = (id, how): the layer whose name and stack z
        draw the shapes of layer id, the first of its plotLayer, its
        capLayer and its own ID that has a z in the stack (followed
        through further plotLayer / capLayer entries); (None, None) when
        none has one."""
        def res(i, seen):
            if i in seen:
                return None, None
            seen = seen | frozenset([i])
            for how, t in (("plotLayer", self.layer_plot.get(i)),
                           ("capLayer", self.layer_cap.get(i)),
                           ("ID", i)):
                if t is None:
                    continue
                if t == i:
                    if self._has_z(i):
                        return i, how
                    continue
                if t not in self.layer_name:
                    continue
                r = res(t, seen)[0]
                if r is not None:
                    return r, how
            return None, None
        self.layer_draw = dict((i, res(i, frozenset()))
                               for i in self.layer_name)

    def draw_id(self, i):
        """Layer id that draws the shapes of layer id i (its own id when
        no layer of the plotLayer > capLayer > ID chain has a z: then the
        first one that exists names the shapes with explicit z)."""
        d = self.layer_draw.get(i)
        if d is not None and d[0] is not None:
            return d[0]
        for t in (self.layer_plot.get(i), self.layer_cap.get(i)):
            if t is not None and t in self.layer_name:
                return t
        return i

    def shape_z(self, i):
        """(z bottom, z top) in um of the shapes of layer id i without
        explicit z: the z of the layer that draws them (plotLayer >
        capLayer > ID); with own_z (struct_layer_z = own) the layer's own
        z when it has one.  None: no z."""
        if self.own_z:
            z = self.layer_z(self.layer_name.get(i, "id%d" % i))
            if z is not None:
                return z
        d = self.draw_id(i)
        return self.layer_z(self.layer_name.get(d, "id%d" % d))

    def ground_z(self):
        """z (um) of the ground plane marked in the stack, or None."""
        if self.ground_z_raw is None:
            return None
        return self.ground_z_raw * self.z_scale

    def layer_report(self):
        """Lines for layers_debug.txt: the stack and every layer id with
        its plotLayer / capLayer, the layer that draws it and its z."""
        out = ["STRUCTURE STACK (%s, z in um, z_scale %g)" % (
            self.path, self.z_scale)]
        for nm in sorted(self.stack, key=lambda n: -self.stack[n][1]):
            z = self.layer_z(nm)
            out.append("  %-28s %10.5g %10.5g  from %s" % (
                nm, z[0], z[1], self.stack_src.get(nm, "; z= stack")))
        if self.ground_z_raw is not None:
            out.append("  ground plane at z = %g" % self.ground_z())
        out.append("")
        out += self.z_check_lines()
        out.append("STRUCTURE LAYER IDS (drawn as: plotLayer > capLayer > "
                   "ID, the first with a stack z; z of the shapes: %s)" % (
                       "own z first (struct_layer_z = own)" if self.own_z
                       else "of the layer that draws them (struct_layer_z "
                       "= plotLayer)"))
        out.append("  %-6s %-24s %-14s %-6s %-6s %7s  %s" % (
            "ID", "name", "kind", "plot", "cap", "shapes", "drawn as"))
        bad = []
        for i in sorted(self.layer_name):
            d, how = self.layer_draw.get(i, (None, None))
            n = self.shape_count.get(i, 0)
            if d is None:
                what = "NO Z (no stack z for the layer, its plotLayer or " \
                    "capLayer)"
                if n:
                    bad.append(i)
            else:
                z = self.shape_z(i)
                zd = self.layer_z(self.layer_name[d])
                what = "%s (ID %d, by %s) z %.5g .. %.5g" % (
                    self.layer_name[d], d, how, z[0], z[1])
                if d != i:
                    own = self.layer_z(self.layer_name[i])
                    if self.own_z and own is not None:
                        what += " (own z; %s has %.5g .. %.5g)" % (
                            self.layer_name[d], zd[0], zd[1])
                    elif own is not None and own != zd:
                        what += " (own z %.5g .. %.5g not used: " \
                            "struct_layer_z = plotLayer)" % own
            pl, cp = self.layer_plot.get(i), self.layer_cap.get(i)
            out.append("  %-6d %-24s %-14s %-6s %-6s %7d  %s" % (
                i, self.layer_name[i], self.layer_kind.get(i, ""),
                "-" if pl is None else pl, "-" if cp is None else cp, n,
                what))
        out.append("")
        if bad:
            out.append("WARNING: layers with shapes but no z; their shapes "
                       "without explicit z are not drawn:")
            for i in bad:
                pl, cp = self.layer_plot.get(i), self.layer_cap.get(i)
                why = []
                for lab, t in (("plotLayer", pl), ("capLayer", cp)):
                    if t is None:
                        continue
                    why.append("%s=%d %s" % (
                        lab, t, "(no such ID)" if t not in self.layer_name
                        else "(%s: not in the stack)" % self.layer_name[t]))
                why.append("own name %s not in the stack" %
                           self.layer_name[i])
                out.append("  ID %d %s, %d shapes: %s" % (
                    i, self.layer_name[i], self.shape_count.get(i, 0),
                    "; ".join(why)))
        else:
            out.append("every layer with shapes has a z")
        return out

    def z_check_lines(self):
        """The z of the layer lines against the '; z=' stack."""
        if not self.layer_line_z and not self.z_line_notes:
            return ["STACK Z CHECK: no z on the layer lines (layer NAME z0 "
                    "z1 ID=...); the '; z=' stack is used", ""]
        out = ["STACK Z CHECK: z on the layer lines (layer NAME z0 z1 "
               "ID=...) against the '; z=' stack, in file units; the "
               "layer line is used",
               "  %-28s %-22s %-22s  %s" % ("layer", "layer line",
                                            "; z= stack", "check")]

        def zt(z):
            return "-" if z is None else "%.6g .. %.6g" % z
        order = {"MISMATCH": 0, "layer line only": 1, "; z= only": 2,
                 "same": 3}
        bad = []
        for nm, lz, sz, status in sorted(
                self.z_compare, key=lambda r: (order.get(r[3], 9),
                                              r[0].lower())):
            text = status
            if status == "MISMATCH":
                text += " (bottom %+.6g, top %+.6g)" % (
                    lz[0] - sz[0], lz[1] - sz[1])
                bad.append("%s (layer line %s, ; z= %s)" % (nm, zt(lz),
                                                           zt(sz)))
            out.append("  %-28s %-22s %-22s  %s" % (nm, zt(lz), zt(sz),
                                                    text))
        for n in self.z_line_notes:
            out.append("CHECK: " + n)
        if bad:
            out.append("WARNING: layer line z differs from the '; z=' "
                       "stack (the layer line is used): " + ", ".join(bad))
        else:
            out.append("layer line z and '; z=' stack agree where both "
                       "are given")
        out.append("")
        return out

    def tag_nets(self):
        """Net names (as written) of the net / node / device tags."""
        return sorted(set(t["net"] for t in self.tags if t["net"]))

    # ---- geometry in um ----------------------------------------------
    def layer_z(self, name):
        """(z_bottom, z_top) in um of a stack layer, or None."""
        z = self.stack.get(name)
        if z is None:
            z = self._ci.get(name.lower())
        if z is None:
            return None
        return (z[0] * self.z_scale, z[1] * self.z_scale)

    def raw_extent(self):
        if len(self.b_lid) == 0 and not self.polys:
            return None
        xs = [self.b_x1, self.b_x2]
        ys = [self.b_y1, self.b_y2]
        for p in self.polys:
            xs.append(p[3][:, 0])
            ys.append(p[3][:, 1])
        x = np.concatenate(xs)
        y = np.concatenate(ys)
        return (float(x.min()), float(y.min()), float(x.max()),
                float(y.max()))

    def shapes(self, bbox=None, layer_ok=None, limit=None):
        """Shapes in um as a dict of arrays, clipped to bbox
        (x1, y1, x2, y2) and to layers with layer_ok(name) true.

        boxes: lid, x1, y1, x2, y2, z1, z2
        polys: list of (lid, z1, z2, vertices)
        """
        s, zs = self.xy_scale, self.z_scale
        dmap = dict((i, self.draw_id(i)) for i in self.layer_name)
        olid = self.b_lid
        lid = np.array([dmap.get(int(i), int(i)) for i in olid],
                       dtype=np.int64) if len(olid) else olid
        x1, y1 = self.b_x1 * s, self.b_y1 * s
        x2, y2 = self.b_x2 * s, self.b_y2 * s
        z1, z2 = self.b_z1.copy(), self.b_z2.copy()
        zb = np.full(len(lid), np.nan)
        zt = np.full(len(lid), np.nan)
        keep_layer = {}
        for i in np.unique(lid):
            nm = self.layer_name.get(int(i), "id%d" % i)
            keep_layer[int(i)] = layer_ok(nm) if layer_ok else True
        for i in np.unique(olid):
            z = self.shape_z(int(i))
            if z is not None:
                m = olid == i
                zb[m] = z[0]
                zt[m] = z[1]
        z1 = np.where(np.isnan(z1), zb, z1 * zs)
        z2 = np.where(np.isnan(z2), zt, z2 * zs)
        lo = np.minimum(z1, z2)
        hi = np.maximum(z1, z2)
        xa, xb = np.minimum(x1, x2), np.maximum(x1, x2)
        ya, yb = np.minimum(y1, y2), np.maximum(y1, y2)
        m = ~np.isnan(lo)
        if keep_layer:
            m &= np.array([keep_layer.get(int(i), True) for i in lid],
                          dtype=bool) if len(lid) else m
        if bbox is not None:
            m &= (xb >= bbox[0]) & (xa <= bbox[2]) & \
                (yb >= bbox[1]) & (ya <= bbox[3])
        no_z = int(np.isnan(lo).sum())
        idx = np.nonzero(m)[0]
        out = {"lid": lid[idx], "x1": xa[idx], "y1": ya[idx],
               "x2": xb[idx], "y2": yb[idx], "z1": lo[idx], "z2": hi[idx],
               "tag": self.b_tag[idx], "olid": olid[idx]}
        polys = []
        ptag = []
        polid = []
        for k, (pl0, pz1, pz2, v) in enumerate(self.polys):
            pl = dmap.get(pl0, pl0)
            nm = self.layer_name.get(pl, "id%d" % pl)
            if layer_ok and not layer_ok(nm):
                continue
            if math.isnan(pz1):
                z = self.shape_z(pl0)
                if z is None:
                    no_z += 1
                    continue
                a, b = z
            else:
                a, b = pz1 * zs, pz2 * zs
            vv = v * s
            if bbox is not None:
                if vv[:, 0].max() < bbox[0] or vv[:, 0].min() > bbox[2] or \
                        vv[:, 1].max() < bbox[1] or vv[:, 1].min() > bbox[3]:
                    continue
            polys.append((pl, min(a, b), max(a, b), vv))
            ptag.append(self.p_tag[k])
            polid.append(pl0)
        truncated = 0
        if limit is not None and len(idx) + len(polys) > limit:
            # keep the largest shapes
            area = (out["x2"] - out["x1"]) * (out["y2"] - out["y1"])
            nb = max(0, limit - len(polys))
            if nb < len(idx):
                order = np.argsort(-area)[:nb]
                order.sort()
                truncated = len(idx) - nb
                for k in out:
                    out[k] = out[k][order]
            if len(polys) > limit:
                truncated += len(polys) - limit
                polys = polys[:limit]
                ptag = ptag[:limit]
                polid = polid[:limit]
        out["polys"] = polys
        out["ptag"] = np.asarray(ptag, dtype=np.int64)
        out["polid"] = np.asarray(polid, dtype=np.int64)
        out["no_z"] = no_z
        out["truncated"] = truncated
        return out

    def summary(self):
        s = ("%s: %d stack layers, %d layer ids, %d boxes, %d polygons"
             % (self.path, len(self.stack), len(self.layer_name),
                len(self.b_lid), len(self.polys)))
        tc = self.tag_counts()
        parts = ["%d %s" % (tc[k], lab) for k, lab in (
            (NET, "net"), (NODE, "node"), (FLOAT, "floating"),
            (DEVICE, "device region"), (OTHER, "other tag"),
            ("", "untagged")) if tc.get(k)]
        if self.tags:
            s += "\n  shapes: " + ", ".join(parts)
        if self.n_dielectric:
            s += "\n  dielectric blocks skipped: %d" % self.n_dielectric
        if self.checksum is not None:
            s += "\n  RCchecksum %s" % self.checksum
        return s


def read_structure(path):
    st = Structure(path)
    b_lid = array("l")
    b_tag = array("l")
    b = [array("d") for _ in range(6)]      # x1 y1 x2 y2 z1 z2
    polys = []
    p_tag = []
    section = None
    zs = []                 # z boundaries in order
    slabs = {}              # name -> [zmin, zmax]
    pending = []            # names after the last z line
    nan = math.nan
    tag_of = {}
    P = {"cur": None,       # current setLayer id
         "depth": 0,
         "poly_z": None,    # (z1, z2) after 'poly'
         "poly_depth": None,
         "poly_v": None,
         "tag": -1,         # tag of the shapes that follow
         "skip": 0,         # 1: skip the next block, 2: skip blocks
                            # without setLayer (after a dielectric)
         "skipping": False, # inside a skipped block
         "decide": False}   # next token decides if the block is skipped
    bad = {"outside": 0, "outside_at": None, "count": 0, "count_at": None,
           "inblock": 0}

    def flush_numbers(nums, no):
        n = len(nums)
        if n == 0:
            return
        cur = P["cur"]
        if cur is None:
            bad["outside"] += 1
            if bad["outside_at"] is None:
                bad["outside_at"] = no
            return
        tg = P["tag"]
        if n % 4 == 0 and n % 6 != 0:
            for k in range(0, n, 4):
                b_lid.append(cur)
                b_tag.append(tg)
                b[0].append(nums[k])
                b[1].append(nums[k + 1])
                b[2].append(nums[k + 2])
                b[3].append(nums[k + 3])
                b[4].append(nan)
                b[5].append(nan)
        elif n % 6 == 0:
            for k in range(0, n, 6):
                b_lid.append(cur)
                b_tag.append(tg)
                b[0].append(nums[k])
                b[1].append(nums[k + 1])
                b[4].append(nums[k + 2])
                b[2].append(nums[k + 3])
                b[3].append(nums[k + 4])
                b[5].append(nums[k + 5])
        else:
            bad["count"] += 1
            if bad["count_at"] is None:
                bad["count_at"] = (no, n)

    def tag_index(key):
        i = tag_of.get(key)
        if i is None:
            i = len(st.tags)
            tag_of[key] = i
            st.tags.append({"kind": key[0], "sub": key[1], "net": key[2],
                            "node": key[3], "name": key[4]})
        return i

    def header(text, comment, no):
        """A header line at the start of a block; False at RCchecksum."""
        words = text.split()
        kw = words[0]
        kind = HEADERS.get(kw.lower())
        args = words[1:]
        if P["depth"] > 0:
            # a header inside an open block: the block was not closed
            bad["inblock"] += 1
            P["depth"] = 0
            P["cur"] = None
            P["poly_z"] = P["poly_v"] = P["poly_depth"] = None
            P["skipping"] = False
        P["skip"] = 0
        P["decide"] = False
        if kind == "end":
            st.checksum = " ".join(args + ([comment] if comment else []))
            return False
        if kind == "dielectric":
            st.n_dielectric += 1
            P["tag"] = -1
            P["skip"] = 1
            return True
        name = comment if comment else " ".join(args)
        if kind == FLOAT:
            key = (FLOAT, kw, "", "", name)
        elif kind == NET:
            key = (NET, kw, args[0] if args else "", "",
                   comment)
        elif kind == NODE:
            key = (NODE, kw, args[0] if args else "",
                   args[1] if len(args) > 1 else "",
                   " ".join(args[2:]) + (" ; " + comment if comment
                                         else ""))
        elif kind == DEVICE:
            key = (DEVICE, kw, "", "", name)
        else:
            st.unknown_headers[kw] = st.unknown_headers.get(kw, 0) + 1
            key = (OTHER, kw, "", "", name)
        P["tag"] = tag_index(key)
        return True

    def close_slab(z):
        if zs and pending:
            lo, hi = min(zs[-1], z), max(zs[-1], z)
            for nm in pending:
                r = slabs.get(nm)
                if r is None:
                    slabs[nm] = [lo, hi]
                    st.stack_order.append(nm)
                else:
                    r[0] = min(r[0], lo)
                    r[1] = max(r[1], hi)
        del pending[:]

    def tokens(s, no):
        nums = []
        toks = _TOK_RE.findall(s)
        i = 0
        nt = len(toks)
        while i < nt:
            t = toks[i]
            if P["decide"]:
                # first token of a top level block after a dielectric
                P["decide"] = False
                if t.lower() == "setlayer":
                    P["skip"] = 0
                    P["skipping"] = False
                else:
                    P["skipping"] = True
            if t == "(":
                P["depth"] += 1
                if P["depth"] == 1 and P["skip"]:
                    if P["skip"] == 1:
                        P["skipping"] = True
                        P["skip"] = 2
                    else:
                        P["decide"] = True
                if P["skipping"]:
                    i += 1
                    continue
                if P["poly_z"] is not None and P["poly_v"] is None:
                    P["poly_v"] = []
                    P["poly_depth"] = P["depth"]
                i += 1
                continue
            if t == ")":
                if P["skipping"] or P["decide"]:
                    P["depth"] -= 1
                    if P["depth"] <= 0:
                        P["depth"] = 0
                        P["skipping"] = False
                        P["decide"] = False
                    i += 1
                    continue
                if P["poly_v"] is not None and \
                        P["depth"] == P["poly_depth"]:
                    pv = P["poly_v"]
                    if P["cur"] is None:
                        bad["outside"] += 1
                        if bad["outside_at"] is None:
                            bad["outside_at"] = no
                    elif len(pv) >= 6 and len(pv) % 2 == 0:
                        polys.append((P["cur"], P["poly_z"][0],
                                      P["poly_z"][1],
                                      np.asarray(pv).reshape(-1, 2)))
                        p_tag.append(P["tag"])
                    else:
                        st.warnings.append(
                            "%s:%d: polygon with %d numbers skipped"
                            % (path, no, len(pv)))
                    P["poly_v"] = P["poly_z"] = P["poly_depth"] = None
                else:
                    flush_numbers(nums, no)
                    nums = []
                P["depth"] -= 1
                if P["depth"] <= 0:
                    P["depth"] = 0
                    P["cur"] = None
                i += 1
                continue
            if P["skipping"]:
                i += 1
                continue
            tl = t.lower()
            if tl == "setlayer":
                flush_numbers(nums, no)
                nums = []
                if i + 1 >= nt:
                    raise StructureError("%s:%d: setLayer without id"
                                         % (path, no))
                try:
                    P["cur"] = int(toks[i + 1])
                except ValueError:
                    raise StructureError("%s:%d: bad layer id %r"
                                         % (path, no, toks[i + 1]))
                i += 2
                continue
            if tl == "poly":
                flush_numbers(nums, no)
                nums = []
                try:
                    P["poly_z"] = (float(toks[i + 1]), float(toks[i + 2]))
                except (ValueError, IndexError):
                    raise StructureError("%s:%d: poly needs z1 z2"
                                         % (path, no))
                i += 3
                continue
            try:
                v = float(t)
            except ValueError:
                st.unknown_words += 1
                i += 1
                continue
            if P["poly_v"] is not None:
                P["poly_v"].append(v)
            else:
                nums.append(v)
            i += 1
        if P["poly_v"] is None:
            flush_numbers(nums, no)

    with io.open(path, "r", errors="replace") as fh:
        no = 0
        for raw in fh:
            no += 1
            s = raw.strip()
            if not s:
                continue
            if s[0] == ";":
                body = s.lstrip(";").strip()
                up = body.upper()
                if section != "body":
                    if "BODY" in up and "*" in s:
                        section = "body"
                        continue
                    if "STACK" in up and "FROM" in up:
                        section = "stack"
                        continue
                    if up.startswith("LAYERS") or ("LAYERS" in up and
                                                   "FROM" in up):
                        section = "layers"
                        continue
                if section == "stack":
                    m = _Z_RE.match(body)
                    if m:
                        z = float(m.group(1))
                        close_slab(z)
                        zs.append(z)
                        if "ground" in m.group(2).lower():
                            st.ground_z_raw = z
                        continue
                    for nm in re.split(r"[,\s]+", body):
                        nm = nm.rstrip(".")
                        if nm and _NAME_RE.match(nm) and zs:
                            pending.append(nm)
                continue
            if section == "stack":
                section = None
            if section != "body":
                w0 = s.split(None, 1)[0].split("(", 1)[0].lower()
                if s[0] == "(" or w0 in HEADERS:
                    section = "body"
                else:
                    if section == "layers" or "ID=" in s:
                        m = _LAYER_RE.match(s)
                        if m:
                            lid = int(m.group(3))
                            st.layer_name[lid] = m.group(2)
                            st.layer_kind[lid] = m.group(1)
                            zz = _line_z(s[m.end(2):])
                            if zz is not None and len(zz) == 2:
                                st.layer_line_z[lid] = zz
                            elif zz is not None:
                                st.z_line_notes.append(
                                    "line %d, layer %s: one number after "
                                    "the name (z bottom and z top "
                                    "expected); ignored" % (no, m.group(2)))
                            for rx, dst in ((_PLOT_RE, st.layer_plot),
                                            (_CAP_RE, st.layer_cap)):
                                mm = rx.search(s)
                                if mm:
                                    dst[lid] = int(mm.group(1))
                    continue
            # ---- body ----
            comment = ""
            if ";" in s:
                s, comment = s.split(";", 1)
                s = s.strip()
                comment = comment.strip()
                if not s:
                    continue
            c0 = s[0]
            if c0 in _NUM_START and "(" not in s and ")" not in s:
                # a line of numbers (the common case)
                if P["decide"]:
                    P["decide"] = False
                    P["skipping"] = True
                if P["skipping"]:
                    continue
                try:
                    nums = [float(t) for t in s.split()]
                except ValueError:
                    nums = None
                if nums is not None:
                    if P["poly_v"] is not None:
                        P["poly_v"].extend(nums)
                    else:
                        flush_numbers(nums, no)
                    continue
            if c0 != "(" and c0 != ")" and c0 not in _NUM_START:
                w0 = s.split(None, 1)[0]
                k = w0.find("(")
                if k > 0:
                    w0 = w0[:k]
                wl = w0.lower()
                if wl in HEADERS or (P["depth"] == 0 and
                                     wl not in ("setlayer", "poly")):
                    k = s.find("(")
                    head, rest = (s, "") if k < 0 else (s[:k], s[k:])
                    if head.strip():
                        if not header(head, comment, no):
                            break
                        if rest:
                            tokens(rest, no)
                        continue
            tokens(s, no)
        st.n_lines = no
    if pending:
        st.warnings.append("stack: layers after the last z line have no "
                           "bottom: %s" % ", ".join(pending))
    if P["depth"] > 0:
        st.warnings.append("%s: %d parenthesis(es) still open at the end "
                           "of the body" % (path, P["depth"]))
    if bad["outside"]:
        st.warnings.append("%s: %d line(s) of coordinates outside a "
                           "setLayer block skipped (first at line %d)"
                           % (path, bad["outside"], bad["outside_at"]))
    if bad["count"]:
        st.warnings.append("%s: %d line(s) with a number count other than "
                           "4 (x1 y1 x2 y2) or 6 (x1 y1 z1 x2 y2 z2) "
                           "skipped (first at line %d: %d numbers)"
                           % ((path, bad["count"]) + bad["count_at"]))
    if bad["inblock"]:
        st.warnings.append("%s: %d header(s) inside an open block; the "
                           "block was closed there" % (path, bad["inblock"]))
    if st.unknown_headers:
        st.warnings.append("%s: unknown block headers kept as tags: %s"
                           % (path, ", ".join(
                               "%s (%d)" % kv for kv in
                               sorted(st.unknown_headers.items()))))
    st.stack_comment = dict((k, (v[0], v[1])) for k, v in slabs.items())
    st.stack = dict(st.stack_comment)
    st.stack_src = dict((k, "; z= stack") for k in st.stack)
    _merge_line_z(st)
    st._ci = dict((k.lower(), v) for k, v in st.stack.items())
    st.b_lid = np.asarray(b_lid, dtype=np.int64)
    st.b_tag = np.asarray(b_tag, dtype=np.int64)
    st.b_x1, st.b_y1, st.b_x2, st.b_y2, st.b_z1, st.b_z2 = \
        [np.asarray(a, dtype=float) for a in b]
    st.polys = polys
    st.p_tag = p_tag
    if st.unknown_words:
        st.warnings.append("%s: %d unknown words in the body were skipped"
                           % (path, st.unknown_words))
    used = set(int(i) for i in np.unique(st.b_lid)) | \
        set(p[0] for p in polys)
    missing_id = sorted(i for i in used if i not in st.layer_name)
    if missing_id:
        st.warnings.append("layer ids without a LAYERS entry: %s" %
                           ", ".join(str(i) for i in missing_id))
        for i in missing_id:
            st.layer_name[i] = "id%d" % i
    st.resolve_layers()
    st.shape_count = {}
    for i in st.b_lid:
        st.shape_count[int(i)] = st.shape_count.get(int(i), 0) + 1
    for p in polys:
        st.shape_count[p[0]] = st.shape_count.get(p[0], 0) + 1
    no_z = sorted("%s (ID %d)" % (st.layer_name[i], i) for i in used
                  if st.layer_draw.get(i, (None,))[0] is None)
    if no_z:
        st.warnings.append("layers used in the body without a stack z "
                           "(also not through plotLayer / capLayer; only "
                           "shapes with explicit z are kept, see "
                           "layers_debug.txt): %s" % ", ".join(no_z))
    alias = sorted("%s -> %s (%s)" % (st.layer_name[i],
                                      st.layer_name[d[0]], d[1])
                   for i, d in st.layer_draw.items()
                   if i in used and d[0] is not None and d[0] != i)
    if alias:
        st.notes.append("layers drawn as another layer: " + ", ".join(alias))
    return st


def _line_z(text):
    """z bottom, z top from the two numbers right after the name on a
    layer line; (z,) for a single number; None for none."""
    vals = []
    for w in text.split()[:2]:
        try:
            v = float(w)
        except ValueError:
            break
        if math.isnan(v) or math.isinf(v):
            break
        vals.append(v)
    if len(vals) == 2:
        return (min(vals), max(vals))
    return tuple(vals) if vals else None


def _zsame(a, b):
    tol = _Z_TOL * max(1.0, abs(a[0]), abs(a[1]))
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol


def _merge_line_z(st):
    """The z of the layer lines replaces the '; z=' stack z of the same
    name (case-insensitive); both are compared in st.z_compare."""
    by_name = {}
    for lid in sorted(st.layer_line_z):
        nm = st.layer_name[lid]
        z = st.layer_line_z[lid]
        old = by_name.get(nm)
        if old is None:
            by_name[nm] = (lid, z)
        elif not _zsame(old[1], z):
            st.z_line_notes.append(
                "layer %s: ID %d has z %g .. %g, ID %d has %g .. %g; the "
                "first is used" % (nm, old[0], old[1][0], old[1][1], lid,
                                   z[0], z[1]))
    ci = dict((k.lower(), k) for k in st.stack_comment)
    done = set()
    bad = []
    for nm, (lid, z) in by_name.items():
        key = ci.get(nm.lower())
        sz = st.stack_comment.get(key) if key is not None else None
        if sz is None:
            status = "layer line only"
        elif _zsame(sz, z):
            status = "same"
        else:
            status = "MISMATCH"
            bad.append(nm)
        st.z_compare.append((nm, z, sz, status))
        if key is not None:
            done.add(key)
            if key != nm:
                del st.stack[key]
                st.stack_src.pop(key, None)
        if nm not in st.stack:
            st.stack_order.append(nm)
        st.stack[nm] = z
        st.stack_src[nm] = "layer line"
    if by_name:
        for k, sz in st.stack_comment.items():
            if k not in done:
                st.z_compare.append((k, None, sz, "; z= only"))
    if bad:
        st.warnings.append(
            "stack z: the z on the layer line of %d layer(s) differs from "
            "the '; z=' stack; the layer line is used (see "
            "layers_debug.txt): %s" % (len(bad), ", ".join(sorted(bad))))
    if by_name:
        st.notes.append("stack z from the layer lines for %d layer(s)" %
                        len(by_name))


def auto_xy_scale(st, net_extent):
    """Power of ten that makes the structure extent match the netlist
    extent (both (x1, y1, x2, y2))."""
    se = st.raw_extent()
    if se is None or net_extent is None:
        return 1.0
    ssize = max(se[2] - se[0], se[3] - se[1])
    nsize = max(net_extent[2] - net_extent[0], net_extent[3] - net_extent[1])
    if ssize <= 0 or nsize <= 0:
        return 1.0
    best = 1.0
    best_err = None
    for e in range(-6, 3):
        s = 10.0 ** e
        err = abs(math.log10(ssize * s / nsize))
        if best_err is None or err < best_err - 1e-9:
            best, best_err = s, err
    return best
