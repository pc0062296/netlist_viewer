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
      all of them (VIA12 above: 6 .. 7.3, layerx: 6 .. 7.12).

  ; LAYERS (FROM THE TECHNOLOGY FILE)...
  layer M1 ... ID=1 ...
  conformalLayer n_gpoly_var:qwer ... ID=333 ...
      <kind> <name> ... ID=<n>: the layer numbers used in the body.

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

x/y are scaled by struct_xy_scale (auto: matched to the netlist extent),
z by struct_z_scale.
"""

import io
import math
import re
from array import array

import numpy as np

_Z_RE = re.compile(r"^z\s*=\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)$")
_NAME_RE = re.compile(r"^[A-Za-z_][\w:.\-+$]*$")
_LAYER_RE = re.compile(r"^\s*(\w+)\s+(\S+).*?\bID\s*=\s*(-?\d+)")
_TOK_RE = re.compile(r"\(|\)|[^\s()]+")


class StructureError(Exception):
    pass


class Structure(object):
    """stack: name -> (z_bottom, z_top) in file units
    layer_name: id -> name; layer_kind: id -> kind keyword
    boxes: arrays lid, x1, y1, x2, y2, z1, z2 (z nan: from the stack)
    polys: list of (lid, z1, z2, vertices (n, 2) array)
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
        lid = self.b_lid
        x1, y1 = self.b_x1 * s, self.b_y1 * s
        x2, y2 = self.b_x2 * s, self.b_y2 * s
        z1, z2 = self.b_z1.copy(), self.b_z2.copy()
        zb = np.full(len(lid), np.nan)
        zt = np.full(len(lid), np.nan)
        keep_layer = {}
        for i in np.unique(lid):
            nm = self.layer_name.get(int(i), "id%d" % i)
            ok = layer_ok(nm) if layer_ok else True
            keep_layer[int(i)] = ok
            z = self.layer_z(nm)
            if z is not None:
                m = lid == i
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
               "x2": xb[idx], "y2": yb[idx], "z1": lo[idx], "z2": hi[idx]}
        polys = []
        for (pl, pz1, pz2, v) in self.polys:
            nm = self.layer_name.get(pl, "id%d" % pl)
            if layer_ok and not layer_ok(nm):
                continue
            if math.isnan(pz1):
                z = self.layer_z(nm)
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
        out["polys"] = polys
        out["no_z"] = no_z
        out["truncated"] = truncated
        return out

    def summary(self):
        return ("%s: %d stack layers, %d layer ids, %d boxes, %d polygons"
                % (self.path, len(self.stack), len(self.layer_name),
                   len(self.b_lid), len(self.polys)))


def read_structure(path):
    st = Structure(path)
    b_lid = array("l")
    b = [array("d") for _ in range(6)]      # x1 y1 x2 y2 z1 z2
    polys = []
    section = None
    zs = []                 # z boundaries in order
    slabs = {}              # name -> [zmin, zmax]
    pending = []            # names after the last z line
    cur = None              # current setLayer id
    depth = 0
    poly_z = None           # (z1, z2) after 'poly'
    poly_depth = None
    poly_v = None
    nan = math.nan

    def flush_numbers(nums, no):
        n = len(nums)
        if n == 0:
            return
        if cur is None:
            raise StructureError("%s:%d: coordinates outside setLayer"
                                 % (path, no))
        if n % 4 == 0 and n % 6 != 0:
            for k in range(0, n, 4):
                b_lid.append(cur)
                b[0].append(nums[k])
                b[1].append(nums[k + 1])
                b[2].append(nums[k + 2])
                b[3].append(nums[k + 3])
                b[4].append(nan)
                b[5].append(nan)
        elif n % 6 == 0:
            for k in range(0, n, 6):
                b_lid.append(cur)
                b[0].append(nums[k])
                b[1].append(nums[k + 1])
                b[4].append(nums[k + 2])
                b[2].append(nums[k + 3])
                b[3].append(nums[k + 4])
                b[5].append(nums[k + 5])
        else:
            raise StructureError(
                "%s:%d: %d numbers on one line; expected 4 (x1 y1 x2 y2) "
                "or 6 (x1 y1 z1 x2 y2 z2)" % (path, no, n))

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
                        continue
                    for nm in re.split(r"[,\s]+", body):
                        nm = nm.rstrip(".")
                        if nm and _NAME_RE.match(nm) and zs:
                            pending.append(nm)
                continue
            if section == "stack":
                section = None
            if section == "layers" or (section is None and "ID=" in s):
                m = _LAYER_RE.match(s)
                if m:
                    lid = int(m.group(3))
                    st.layer_name[lid] = m.group(2)
                    st.layer_kind[lid] = m.group(1)
                continue
            if section != "body":
                if s.startswith("("):
                    section = "body"
                else:
                    continue
            # ---- body ----
            if poly_v is None and "(" not in s and ")" not in s and \
                    s[0] not in "ps":
                try:
                    nums = [float(t) for t in s.split()]
                except ValueError:
                    st.unknown_words += 1
                    continue
                flush_numbers(nums, no)
                continue
            nums = []
            toks = _TOK_RE.findall(s)
            i = 0
            nt = len(toks)
            while i < nt:
                t = toks[i]
                if t == "(":
                    depth += 1
                    if poly_z is not None and poly_v is None:
                        poly_v = []
                        poly_depth = depth
                    i += 1
                    continue
                if t == ")":
                    if poly_v is not None and depth == poly_depth:
                        if len(poly_v) >= 6 and len(poly_v) % 2 == 0:
                            polys.append((cur, poly_z[0], poly_z[1],
                                          np.asarray(poly_v).reshape(-1, 2)))
                        else:
                            st.warnings.append(
                                "%s:%d: polygon with %d numbers skipped"
                                % (path, no, len(poly_v)))
                        poly_v = None
                        poly_z = None
                        poly_depth = None
                    else:
                        flush_numbers(nums, no)
                        nums = []
                    depth -= 1
                    if depth <= 0:
                        depth = 0
                        cur = None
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
                        cur = int(toks[i + 1])
                    except ValueError:
                        raise StructureError("%s:%d: bad layer id %r"
                                             % (path, no, toks[i + 1]))
                    i += 2
                    continue
                if tl == "poly":
                    flush_numbers(nums, no)
                    nums = []
                    try:
                        poly_z = (float(toks[i + 1]), float(toks[i + 2]))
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
                if poly_v is not None:
                    poly_v.append(v)
                else:
                    nums.append(v)
                i += 1
            if poly_v is None:
                flush_numbers(nums, no)
        st.n_lines = no
    if pending:
        st.warnings.append("stack: layers after the last z line have no "
                           "bottom: %s" % ", ".join(pending))
    st.stack = dict((k, (v[0], v[1])) for k, v in slabs.items())
    st._ci = dict((k.lower(), v) for k, v in st.stack.items())
    st.b_lid = np.asarray(b_lid, dtype=np.int64)
    st.b_x1, st.b_y1, st.b_x2, st.b_y2, st.b_z1, st.b_z2 = \
        [np.asarray(a, dtype=float) for a in b]
    st.polys = polys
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
    no_z = sorted(st.layer_name[i] for i in used
                  if st.layer_name[i] not in st.stack and
                  st.layer_name[i].lower() not in st._ci)
    if no_z:
        st.warnings.append("layers used in the body but not in the stack "
                           "(only shapes with explicit z are kept): %s" %
                           ", ".join(no_z))
    return st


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
