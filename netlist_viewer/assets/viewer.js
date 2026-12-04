/* netlist_viewer page script: 3D view (three.js), reports (plotly). */
(function () {
  "use strict";
  var DATA = JSON.parse(document.getElementById("nlv-data").textContent);
  var T3 = window.THREE;

  // ------------------------------------------------------------ utilities
  function $(id) { return document.getElementById(id); }
  function dec(s, type) {
    if (!s) { return null; }
    var bin = atob(s), n = bin.length, buf = new Uint8Array(n), i;
    for (i = 0; i < n; i++) { buf[i] = bin.charCodeAt(i); }
    if (type === "u1") { return buf; }
    if (type === "u2") { return new Uint16Array(buf.buffer); }
    if (type === "i2") { return new Int16Array(buf.buffer); }
    if (type === "i4") { return new Int32Array(buf.buffer); }
    return new Float32Array(buf.buffer);
  }
  function arr(obj, key, type) {
    var k = "_" + key;
    if (!obj[k]) { obj[k] = dec(obj[key], type); }
    return obj[k];
  }
  function fmt(v, d) {
    if (v === null || v === undefined || isNaN(v)) { return "-"; }
    d = d || 4;
    var a = Math.abs(v);
    if (a !== 0 && (a < 1e-3 || a >= 1e6)) { return v.toExponential(d - 1); }
    return String(parseFloat(v.toPrecision(d)));
  }
  function pct(v) {
    if (v === null || v === undefined || isNaN(v)) { return "-"; }
    return (100 * v).toFixed(Math.abs(v) < 0.1 ? 2 : 1) + "%";
  }
  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function cssv(name) {
    return getComputedStyle(document.body).getPropertyValue(name).trim();
  }
  function isDark() { return cssv("--surface-1").toLowerCase() === "#191919"; }
  function opt(sel, items, value) {
    sel.innerHTML = items.map(function (it) {
      return "<option value=\"" + esc(it[0]) + "\">" + esc(it[1]) + "</option>";
    }).join("");
    if (value !== undefined) { sel.value = value; }
  }
  function hexRgb(h) {
    var n = parseInt(h.replace("#", ""), 16);
    return [(n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255];
  }

  // heat ramp blue (low) -> red (high), interpolated in OKLCH; >= 3.6:1
  // contrast on the light and the dark surface, no white end
  var RAMP = ["#386dd5", "#5467d9", "#6b61da", "#7f5bd7", "#9255d1",
    "#a34fc8", "#b248bb", "#c142ac", "#ce3c9a", "#d93786", "#e2336f",
    "#e93255", "#ee3533"];
  var RAMP_RGB = RAMP.map(hexRgb);
  var DIVERGING = [[0, "#1b64be"], [0.25, "#84b9f3"], [0.5, "#efefef"],
    [0.75, "#f5a0a0"], [1, "#ec4647"]];
  var DIVERGING_DARK = [[0, "#338ced"], [0.25, "#1b4f8a"], [0.5, "#383838"],
    [0.75, "#8a3536"], [1, "#eb6263"]];
  function rampAt(t, out) {
    if (!(t >= 0)) { t = 0; }
    if (t > 1) { t = 1; }
    var x = t * (RAMP_RGB.length - 1), i = Math.floor(x), f = x - i;
    if (i >= RAMP_RGB.length - 1) { i = RAMP_RGB.length - 2; f = 1; }
    var a = RAMP_RGB[i], b = RAMP_RGB[i + 1];
    out[0] = a[0] + (b[0] - a[0]) * f;
    out[1] = a[1] + (b[1] - a[1]) * f;
    out[2] = a[2] + (b[2] - a[2]) * f;
    return out;
  }
  function seqScale() {
    var r = RAMP.slice();
    return r.map(function (c, i) { return [i / (r.length - 1), c]; });
  }

  var layerIndex = {};
  DATA.layers.forEach(function (l, i) { layerIndex[l.name] = i; });

  // ------------------------------------------------------------ tabs/theme
  var current = "t3d";
  document.querySelectorAll("#tabs button").forEach(function (b) {
    b.addEventListener("click", function () { showTab(b.dataset.tab); });
  });
  function showTab(id) {
    current = id;
    document.querySelectorAll("#tabs button").forEach(function (b) {
      b.classList.toggle("on", b.dataset.tab === id);
    });
    document.querySelectorAll(".tab").forEach(function (s) {
      s.classList.toggle("on", s.id === id);
    });
    if (id === "t3d") { resize(); }
    if (id === "trep") { renderReport(); }
    if (id === "tport") { renderPortfolio(); }
    if (id === "tcpl") { renderCoupling(); }
    if (id === "twhat") { renderWhatif(); }
    if (id === "tdiff") { renderDiff(); }
    if (id === "tsum") { renderSummary(); }
  }
  if (!DATA.diff) { $("tab-diff-btn").style.display = "none"; }
  $("theme-sel").addEventListener("change", function () {
    var v = this.value;
    if (v === "auto") { document.documentElement.removeAttribute("data-theme"); }
    else { document.documentElement.setAttribute("data-theme", v); }
    onTheme();
  });
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)")
      .addEventListener("change", onTheme);
  }
  function onTheme() {
    if (scene) {
      scene.background = new T3.Color(cssv("--surface-1"));
      if (nets3d().length) { recolorAll(); refilter(); legend(); }
      recolorStructure();
      render();
    }
    if (current !== "t3d") { showTab(current); }
  }

  // ======================================================================
  // 3D view
  // ======================================================================
  var S = {
    ds: 0, focus: 0, arc: 0, det: 0, shown: {},
    metric: "delay", cmetric: "cdelay", nmetric: "none", others: "grey",
    scale: "lin", thrR: 0, thrC: 0, cmax: 1, xs: 1, ys: 1, zs: 5, ws: 1,
    drawR: "lines", lwR: 3, lwC: 1.5, nodeSize: 6,
    lab: "off", labWhich: "all", labRx: null, labOverlap: true, labMax: 2000, labPicked: {},
    show: { r: true, cc: false, cg: false, cf: false, nodes: false, pins: true, st: true },
    rows: {}, region: null, ccShownOnly: false, pickPoint: null, path: 0, pair: null,
    faceSide: "both", faceCover: 0.8
  };
  var renderer, scene, camera, controls, root, boxGeo;
  var stGroup = null, stLayers = [];
  var planes = [];
  var vmaxR = 1, vmaxC = 1, vminR = 0, vmaxF = 1;
  var ROWS = [], rowIndex = {};
  var tmpM = new T3.Matrix4(), tmpQ = new T3.Quaternion(),
    tmpV = new T3.Vector3(), tmpS = new T3.Vector3(),
    zAxis = new T3.Vector3(0, 0, 1), tmpC = new T3.Color(), rgb = [0, 0, 0];

  function initThree() {
    var el = $("view3d");
    labCanvas = document.createElement("canvas");
    labCanvas.id = "labels";
    $("view-wrap").insertBefore(labCanvas, $("legend"));
    renderer = new T3.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(window.devicePixelRatio || 1);
    renderer.localClippingEnabled = true;
    el.appendChild(renderer.domElement);
    scene = new T3.Scene();
    scene.background = new T3.Color(cssv("--surface-1"));
    camera = new T3.PerspectiveCamera(40, 1, 0.001, 1e6);
    camera.up.set(0, 0, 1);
    controls = new T3.OrbitControls(camera, renderer.domElement);
    controls.addEventListener("change", render);
    scene.add(new T3.AmbientLight(0xffffff, 1.6));
    var dl = new T3.DirectionalLight(0xffffff, 1.6);
    dl.position.set(0.6, -1, 2);
    scene.add(dl);
    var dl2 = new T3.DirectionalLight(0xffffff, 0.6);
    dl2.position.set(-1, 0.8, 0.5);
    scene.add(dl2);
    root = new T3.Group();
    scene.add(root);
    boxGeo = new T3.BoxGeometry(1, 1, 1);
    for (var i = 0; i < 6; i++) { planes.push(new T3.Plane(new T3.Vector3(), 1e9)); }
    window.addEventListener("resize", resize);
    renderer.domElement.addEventListener("pointermove", onMove);
    renderer.domElement.addEventListener("pointerleave", function () {
      $("hover").style.display = "none";
    });
    renderer.domElement.addEventListener("click", onClick);
    resize();
  }
  function resize() {
    if (!renderer) { return; }
    var el = $("view3d"), w = el.clientWidth, h = el.clientHeight;
    if (w < 10 || h < 10) { return; }
    renderer.setSize(w, h);
    lineMats.forEach(function (m) { m.resolution.set(w, h); });
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    render();
  }
  var pending = false;
  function render() {
    if (!renderer || pending) { return; }
    pending = true;
    requestAnimationFrame(function () {
      pending = false;
      renderer.render(scene, camera);
      drawLabels();
    });
  }
  function clipMat(m) { m.clippingPlanes = planes; return m; }
  var lineMats = [];
  function lineMat(w) {
    var m = new T3.LineMaterial({ vertexColors: true, linewidth: w, worldUnits: false });
    clipMat(m);
    var el = $("view3d");
    m.resolution.set(el.clientWidth || 1, el.clientHeight || 1);
    lineMats.push(m);
    return m;
  }

  // ---------------------------------------------------------- data access
  function ds() { return DATA.datasets[S.ds]; }
  function nets3d() {
    var c = ds()._nets3d;
    if (!c) {
      c = ds().nets.filter(function (n) { return n.has3d; });
      c.sort(function (a, b) {
        var ra = a.role === "aggressor" ? 1 : 0, rb = b.role === "aggressor" ? 1 : 0;
        var ta = a.metrics && a.metrics.T_ps || 0, tb = b.metrics && b.metrics.T_ps || 0;
        return (ra - rb) || ((a.power ? 1 : 0) - (b.power ? 1 : 0)) || (tb - ta);
      });
      ds()._nets3d = c;
    }
    return c;
  }
  function fillDs(sel) {
    opt(sel, DATA.datasets.map(function (d, i) {
      return [i, d.label + ": " + d.file.split("/").pop()];
    }));
  }
  function arcList(net) {
    var out = (net.arcs || []).map(function (a, i) {
      return [i, a.trans + "  (" + a.drivers.slice(0, 2).join(", ") +
        (a.drivers.length > 2 ? ", ..." : "") + ")"];
    });
    if (net.powerres && net.powerres.ok) { out.push([-1, "power: IR map"]); }
    return out;
  }
  function focusNet() { return nets3d()[S.focus] || null; }
  function slowestArc(n) {
    var best = -1, bt = -1;
    (n.arcs || []).forEach(function (a, i) {
      var s = a.sinks[a.worst];
      if (s && s.T > bt && a.details.length) { bt = s.T; best = i; }
    });
    if (best < 0 && n.powerres && n.powerres.ok) { return -1; }
    return best < 0 ? 0 : best;
  }
  function arcOf(n, focus) {
    var ai = focus ? S.arc : slowestArc(n);
    return ai < 0 ? null : ((n.arcs || [])[ai] || null);
  }
  function detOf(n, focus) {
    var a = arcOf(n, focus);
    if (!a || !a.details.length) { return null; }
    return a.details[focus ? Math.min(S.det, a.details.length - 1) : 0];
  }
  function powerMode(n, focus) {
    var ai = focus ? S.arc : slowestArc(n);
    return ai < 0 && n.powerres && n.powerres.ok;
  }

  // ---------------------------------------------------------- layer rows
  function rowKey(name) { return String(name).toLowerCase(); }
  function buildRows() {
    var rows = {}, order = [];
    function add(name, zb, zt) {
      var k = rowKey(name);
      if (!rows[k]) { rows[k] = { key: k, name: name, zb: zb, zt: zt, hasR: 0, hasC: 0, hasS: 0 }; order.push(rows[k]); }
      else if (rows[k].zb === null && zb !== null) { rows[k].zb = zb; rows[k].zt = zt; }
      return rows[k];
    }
    DATA.layers.forEach(function (l) { add(l.name, l.zb, l.zt); });
    if (DATA.structure) {
      DATA.structure.layers.forEach(function (l) { add(l.name, l.zb, l.zt).hasS += 1; });
    }
    var rcl = ds().rclasses;
    var clsRow = rcl.map(function (nm) {
      var r = rows[rowKey(nm)];
      if (!r) {
        var parts = nm.split("-"), z = null;
        if (parts.length === 2 && rows[rowKey(parts[0])] && rows[rowKey(parts[1])]) {
          var a = rows[rowKey(parts[0])], b = rows[rowKey(parts[1])];
          if (a.zt !== null && b.zb !== null) { z = 0.5 * (Math.min(a.zt, b.zt) + Math.max(a.zb, b.zb)); }
        }
        r = add(nm, z, z);
      }
      return r.key;
    });
    nets3d().forEach(function (n) {
      var cls = arr(n.elems, "cls", "u2"), seen = {};
      for (var i = 0; i < cls.length; i++) { seen[cls[i]] = 1; }
      Object.keys(seen).forEach(function (c) { rows[clsRow[c]].hasR += 1; });
      var cg = arr(n.elems, "Cg");
      for (i = 0; i < cls.length; i++) { if (cg && cg[i] > 0) { rows[clsRow[cls[i]]].hasC += 1; } }
      if (n.cc) {
        var lv = arr(n.cc, "lv", "i2");
        for (i = 0; i < lv.length; i++) { if (lv[i] >= 0) { rows[rowKey(DATA.layers[lv[i]].name)].hasC += 1; } }
      }
    });
    order.sort(function (a, b) {
      var za = a.zb === null ? -1e9 : a.zb, zb = b.zb === null ? -1e9 : b.zb;
      return zb - za || (a.name < b.name ? -1 : 1);
    });
    ROWS = order.filter(function (r) { return r.hasR || r.hasC || r.hasS; });
    rowIndex = rows;
    ROWS.forEach(function (r) {
      if (!S.rows[r.key]) { S.rows[r.key] = { r: true, c: true, s: true }; }
    });
    ds()._clsRow = clsRow;
    ds()._layRow = DATA.layers.map(function (l) { return rowKey(l.name); });
  }
  function rowOn(key, col) {
    var r = S.rows[key];
    return !r || r[col];
  }
  function renderLayerTable() {
    var h = "<table class=\"lt\"><thead><tr><th class=\"l\">layer</th>" +
      "<th data-col=\"r\" title=\"resistors: all on / off\">R</th>" +
      "<th data-col=\"c\" title=\"capacitors: all on / off\">C</th>" +
      "<th data-col=\"s\" title=\"structure: all on / off\">S</th>" +
      "<th class=\"l\" style=\"text-align:right\">z</th></tr></thead><tbody>";
    ROWS.forEach(function (r) {
      var st = S.rows[r.key];
      function tg(col, has) {
        return "<td><button class=\"tg3" + (st[col] && has ? " on" : "") + "\" data-k=\"" + esc(r.key) +
          "\" data-col=\"" + col + "\"" + (has ? "" : " disabled") + " title=\"" + esc(r.name) + " " +
          { r: "resistors", c: "capacitors", s: "structure" }[col] + "\">" + (st[col] && has ? "&#10003;" : "") +
          "</button></td>";
      }
      h += "<tr><td class=\"nm\" data-k=\"" + esc(r.key) + "\" title=\"only " + esc(r.name) + "\">" + esc(r.name) + "</td>" +
        tg("r", r.hasR) + tg("c", r.hasC) + tg("s", r.hasS) +
        "<td class=\"z\">" + (r.zb === null ? "" : fmt(r.zb, 3)) + "</td></tr>";
    });
    h += "</tbody></table>";
    $("laytab").innerHTML = h;
    $("laytab").querySelectorAll("button.tg3").forEach(function (b) {
      b.addEventListener("click", function () {
        var st = S.rows[b.dataset.k];
        st[b.dataset.col] = !st[b.dataset.col];
        afterLayerChange();
      });
    });
    $("laytab").querySelectorAll("th[data-col]").forEach(function (th) {
      th.addEventListener("click", function () {
        var col = th.dataset.col, any = ROWS.some(function (r) { return S.rows[r.key][col]; });
        ROWS.forEach(function (r) { S.rows[r.key][col] = !any; });
        afterLayerChange();
      });
    });
    $("laytab").querySelectorAll("td.nm").forEach(function (td) {
      td.addEventListener("click", function () { soloRow(td.dataset.k); });
    });
    var on = ROWS.filter(function (r) { var s = S.rows[r.key]; return s.r || s.c || s.s; }).length;
    $("sum-lay").textContent = on === ROWS.length ? "all " + ROWS.length : on + " of " + ROWS.length;
  }
  var soloFrom = null;
  function soloRow(key) {
    var only = ROWS.every(function (r) {
      var s = S.rows[r.key];
      return r.key === key ? (s.r && s.c && s.s) : !(s.r || s.c || s.s);
    });
    if (only && soloFrom) {
      S.rows = soloFrom; soloFrom = null;
    } else {
      soloFrom = JSON.parse(JSON.stringify(S.rows));
      ROWS.forEach(function (r) {
        var v = r.key === key;
        S.rows[r.key] = { r: v, c: v, s: v };
      });
    }
    afterLayerChange();
  }
  function afterLayerChange() {
    renderLayerTable();
    refilter();
    structureVisibility();
    recolorStructure();
    status();
    render();
  }

  // ---------------------------------------------------------- chips
  var CHIPS = [["r", "R network"], ["cc", "C coupling"], ["cg", "C to ground"], ["cf", "C on faces"],
    ["nodes", "nodes"], ["pins", "drivers / sinks"], ["st", "structure"]];
  function renderChips() {
    $("chips").innerHTML = CHIPS.map(function (c) {
      var dis = (c[0] === "st" || c[0] === "cf") && !DATA.structure;
      return "<button class=\"chip" + (S.show[c[0]] && !dis ? " on" : "") + "\" data-k=\"" + c[0] + "\"" +
        (dis ? " disabled" : "") + ">" + c[1] + "</button>";
    }).join("");
    $("chips").querySelectorAll("button").forEach(function (b) {
      b.addEventListener("click", function () {
        S.show[b.dataset.k] = !S.show[b.dataset.k];
        renderChips(); refilter(); structureVisibility(); recolorStructure(); legend(); status(); render();
      });
    });
    var on = CHIPS.filter(function (c) { return S.show[c[0]]; }).map(function (c) {
      return { r: "R", cc: "Cc", cg: "Cg", cf: "faces", nodes: "nodes", pins: "pins", st: "struct" }[c[0]];
    });
    $("sum-show").textContent = on.join(", ");
  }

  // ---------------------------------------------------------- nets panel
  function renderNetList() {
    var q = $("net-q").value, rx = null;
    try { rx = q ? new RegExp(q, "i") : null; } catch (e) { rx = null; }
    var h = "";
    nets3d().forEach(function (n, i) {
      if (rx && !rx.test(n.name)) { return; }
      var t = n.power ? "power" : (n.metrics && n.metrics.T_ps !== undefined ? fmt(n.metrics.T_ps, 3) + " ps" : "");
      h += "<div class=\"netrow" + (i === S.focus ? " focus" : "") + "\">" +
        "<input type=\"checkbox\" data-i=\"" + i + "\" title=\"show\"" + (S.shown[i] ? " checked" : "") + ">" +
        "<input type=\"radio\" name=\"focusnet\" data-i=\"" + i + "\" title=\"focus (coloured by the analysis)\"" +
        (i === S.focus ? " checked" : "") + ">" +
        "<span class=\"nm\" title=\"" + esc(n.name) + "\">" + esc(n.name) + "</span>" +
        "<span class=\"tg\">" + (n.role === "aggressor" ? "aggr " : "") + t + "</span></div>";
    });
    $("netlist").innerHTML = h || "<div class=\"hint\" style=\"padding:4px\">no match</div>";
    $("netlist").querySelectorAll("input[type=checkbox]").forEach(function (cb) {
      cb.addEventListener("change", function () {
        var i = +cb.dataset.i;
        if (cb.checked) { S.shown[i] = true; } else if (i !== S.focus) { delete S.shown[i]; } else { cb.checked = true; }
        netsChanged();
      });
    });
    $("netlist").querySelectorAll("input[type=radio]").forEach(function (rb) {
      rb.addEventListener("change", function () { setFocus(+rb.dataset.i); });
    });
    var shown = Object.keys(S.shown).length;
    $("sum-nets").textContent = shown + " of " + nets3d().length + " shown";
  }
  function setFocus(i, keepView) {
    S.focus = i;
    S.shown[i] = true;
    $("sel-net").value = i;
    fillArcs(); fillSinks(); fillMetrics();
    if (!S.pair) { fillPair(); }
    netsChanged();
    if (!keepView) { fitView("iso"); }
  }
  function netsChanged() {
    if (S.pair && !(S.shown[S.pair.a] && S.shown[S.pair.b] && Object.keys(S.shown).length === 2 && S.focus === S.pair.a)) {
      S.pair = null; $("pair-sum").innerHTML = "";
    }
    renderNetList();
    rebuildAll();
  }
  function aggressorsOfFocus() {
    var f = focusNet(), names = {}, out = [];
    if (!f) { return out; }
    (f.aggr || []).forEach(function (a) { names[a[0]] = 1; });
    nets3d().forEach(function (n, i) { if (names[n.name]) { out.push(i); } });
    return out;
  }

  // ---------------------------------------------------------- coupling pair
  function fillPair() {
    var items = nets3d().map(function (n, i) { return [i, n.name]; });
    opt($("pair-a"), items, S.focus);
    var b = 0;
    var f = focusNet();
    if (f && f.aggr && f.aggr.length) {
      var names = nets3d().map(function (n) { return n.name; });
      for (var k = 0; k < f.aggr.length; k++) {
        var j = names.indexOf(f.aggr[k][0]);
        if (j >= 0 && j !== S.focus) { b = j; break; }
      }
    }
    opt($("pair-b"), items, b);
  }
  function setPair(ia, ib) {
    if (ia === ib) { alert("Pick two different nets."); return; }
    S.pair = { a: ia, b: ib, bn: nets3d()[ib].name };
    S.shown = {}; S.shown[ia] = true; S.shown[ib] = true;
    if (!S.show.cc) { S.show.cc = true; renderChips(); }
    setFocus(ia, true);
    pairSummary();
    setRegion(shownBox(), true);
  }
  function clearPair() {
    S.pair = null;
    $("pair-sum").innerHTML = "";
    netsChanged();
  }
  function pairSummary() {
    var el = $("pair-sum");
    if (!S.pair) { el.innerHTML = ""; return; }
    var T = ds().coupling, A = nets3d()[S.pair.a], B = nets3d()[S.pair.b];
    if (!T) { el.innerHTML = ""; return; }
    var ia = T.names.indexOf(A.name), ib = T.names.indexOf(B.name), gi = T.names.indexOf("GND");
    function side(v, a) {
      var tot = 0, totc = 0, d = 0, rows = {};
      for (var k = 0; k < T.c.length; k++) {
        if (T.vn[k] !== v) { continue; }
        if (T.an[k] !== gi) { totc += T.c[k]; }
        if (T.an[k] !== a) { continue; }
        tot += T.c[k]; d += T.d[k] || 0;
        var key = (T.vl[k] >= 0 ? T.layers[T.vl[k]] : "?") + " - " + (T.al[k] >= 0 ? T.layers[T.al[k]] : "?");
        rows[key] = (rows[key] || 0) + T.c[k];
      }
      return { c: tot, all: totc, d: d, rows: rows };
    }
    var ab = ia >= 0 && ib >= 0 ? side(ia, ib) : null, ba = ia >= 0 && ib >= 0 ? side(ib, ia) : null;
    if (!ab || !(ab.c > 0 || ba.c > 0)) { el.innerHTML = "<div class=\"hint\">no coupling between " + esc(A.name) + " and " + esc(B.name) + "</div>"; return; }
    var TA = A.metrics && A.metrics.T_ps, TB = B.metrics && B.metrics.T_ps;
    var h = "<div><span class=\"big\">" + fmt(ab.c, 4) + " fF</span> between " + esc(A.name) + " and " + esc(B.name) + "</div>";
    h += "<table>";
    h += "<tr><td>share of " + esc(A.name) + "'s coupling</td><td class=\"r\">" + pct(ab.c / ab.all) + "</td></tr>";
    if (ba.all > 0) { h += "<tr><td>share of " + esc(B.name) + "'s coupling</td><td class=\"r\">" + pct(ba.c / ba.all) + "</td></tr>"; }
    h += "<tr><td>delay cost on " + esc(A.name) + "</td><td class=\"r\">" + fmt(ab.d, 4) + " ps" + (TA ? " (" + pct(ab.d / TA) + ")" : "") + "</td></tr>";
    if (ba.d) { h += "<tr><td>delay cost on " + esc(B.name) + "</td><td class=\"r\">" + fmt(ba.d, 4) + " ps" + (TB ? " (" + pct(ba.d / TB) + ")" : "") + "</td></tr>"; }
    var lr = Object.keys(ab.rows).sort(function (p, q) { return ab.rows[q] - ab.rows[p]; }).slice(0, 6);
    lr.forEach(function (k) { h += "<tr><td>layers " + esc(A.name) + " " + esc(k) + "</td><td class=\"r\">" + fmt(ab.rows[k], 4) + " fF</td></tr>"; });
    h += "</table><div class=\"hint\">Delay cost at the slowest sink, Miller factor " + DATA.meta.miller_factor + ".</div>";
    el.innerHTML = h;
  }

  // ---------------------------------------------------------- selectors
  function setupSelectors() {
    fillDs($("sel-ds"));
    $("sel-ds").addEventListener("change", function () {
      hideAllNets();
      S.ds = +this.value; S.shown = {}; S.focus = 0; S.region = null;
      startDataset();
    });
    $("sel-net").addEventListener("change", function () { setFocus(+this.value); });
    $("sel-arc").addEventListener("change", function () {
      S.arc = +this.value; fillSinks(); fillMetrics(); rebuildAll();
    });
    $("sel-sink").addEventListener("change", function () { S.det = +this.value; rebuildAll(); });
    $("sel-metric").addEventListener("change", function () { S.metric = this.value; rebuildAll(); });
    $("sel-cmetric").addEventListener("change", function () { S.cmetric = this.value; rebuildAll(); });
    $("sel-nmetric").addEventListener("change", function () {
      S.nmetric = this.value;
      if (S.nmetric !== "none" && !S.show.nodes) { S.show.nodes = true; renderChips(); }
      rebuildAll();
    });
    $("sel-others").addEventListener("change", function () { S.others = this.value; rebuildAll(); });
    document.querySelectorAll("input[name=scale]").forEach(function (r) {
      r.addEventListener("change", function () { S.scale = this.value; recolorAll(); legend(); render(); });
    });
    $("thr").addEventListener("input", function () {
      S.thrR = +this.value / 100; $("thr-v").textContent = this.value + "%";
      refilter(); recolorStructure(); status(); render();
    });
    $("thrc").addEventListener("input", function () {
      S.thrC = +this.value / 100; $("thrc-v").textContent = this.value + "%";
      refilter(); status(); render();
    });
    $("cmax").addEventListener("input", function () {
      S.cmax = +this.value / 100; $("cmax-v").textContent = this.value + "%";
      recolorAll(); legend(); render();
    });
    $("cc-shown").addEventListener("change", function () { S.ccShownOnly = this.checked; refilter(); status(); render(); });
    $("pair-go").addEventListener("click", function () { setPair(+$("pair-a").value, +$("pair-b").value); });
    $("pair-swap").addEventListener("click", function () {
      var a = $("pair-a").value; $("pair-a").value = $("pair-b").value; $("pair-b").value = a;
      if (S.pair) { setPair(+$("pair-a").value, +$("pair-b").value); }
    });
    $("pair-clear").addEventListener("click", clearPair);
    $("path").addEventListener("input", function () {
      S.path = +this.value / 100; $("path-v").textContent = +this.value ? this.value + "%" : "off";
      refilter(); recolorStructure(); status(); render();
    });
    $("face-side").addEventListener("change", function () { S.faceSide = this.value; refilter(); legend(); status(); render(); });
    $("face-cov").addEventListener("input", function () {
      S.faceCover = +this.value / 100; $("face-cov-v").textContent = this.value + "%";
      refilter(); legend(); status(); render();
    });
    $("net-q").addEventListener("input", renderNetList);
    $("n-focus").addEventListener("click", function () {
      S.shown = {}; S.shown[S.focus] = true; netsChanged();
    });
    $("n-aggr").addEventListener("click", function () {
      aggressorsOfFocus().forEach(function (i) { S.shown[i] = true; });
      if (!S.show.cc) { S.show.cc = true; renderChips(); }
      netsChanged();
    });
    $("n-all").addEventListener("click", function () {
      nets3d().forEach(function (n, i) { S.shown[i] = true; }); netsChanged();
    });
    $("st-mode").addEventListener("change", function () { recolorStructure(); render(); });
    $("st-op").addEventListener("input", function () {
      $("st-op-v").textContent = this.value;
      stLayers.forEach(function (l) { l.meshes.forEach(function (m) { m.material.opacity = +$("st-op").value; }); });
      $("sum-st").textContent = "opacity " + this.value;
      render();
    });
    ["xs", "ys", "zs"].forEach(function (id) {
      $(id).addEventListener("input", function () { readScales(); updateClip(); refilter(); render(); });
    });
    $("scale-reset").addEventListener("click", function () {
      $("xs").value = 0; $("ys").value = 0; $("zs").value = 0.7;
      readScales(); updateClip(); refilter(); fitView(lastMode); render();
    });
    $("draw-r").addEventListener("change", function () {
      S.drawR = this.value; $("ws-row").style.display = S.drawR === "boxes" ? "" : "none";
      refilter(); render();
    });
    $("node-size").addEventListener("input", function () {
      S.nodeSize = +this.value; $("node-size-v").textContent = this.value;
      shownObjs().forEach(function (o) { if (o.nodes) { o.nodes.material.size = S.nodeSize; } o.cn.material.size = S.nodeSize; });
      render();
    });
    $("lab-show").addEventListener("change", function () {
      S.lab = this.value;
      if (S.lab !== "off" && !S.show.nodes && S.labWhich !== "pins" && S.labWhich !== "picked") {
        S.show.nodes = true; renderChips(); refilter();
      }
      collectLabels(); $("sum-lab").textContent = S.lab === "off" ? "off" : S.lab + ", " + S.labWhich; render();
    });
    $("lab-which").addEventListener("change", function () {
      S.labWhich = this.value; collectLabels();
      $("sum-lab").textContent = S.lab === "off" ? "off" : S.lab + ", " + S.labWhich; render();
    });
    $("lab-rx").addEventListener("input", function () {
      try { S.labRx = this.value ? new RegExp(this.value, "i") : null; } catch (e) { S.labRx = null; }
      collectLabels(); render();
    });
    $("lab-overlap").addEventListener("change", function () { S.labOverlap = this.checked; render(); });
    $("lab-max").addEventListener("change", function () { S.labMax = Math.max(1, +this.value || 2000); collectLabels(); render(); });
    $("lab-clear").addEventListener("click", function () { S.labPicked = {}; collectLabels(); render(); });
    $("lw-r").addEventListener("input", function () {
      S.lwR = +this.value; $("lw-r-v").textContent = this.value;
      shownObjs().forEach(function (o) { o.rl.material.linewidth = S.lwR; });
      render();
    });
    $("lw-c").addEventListener("input", function () {
      S.lwC = +this.value; $("lw-c-v").textContent = this.value;
      shownObjs().forEach(function (o) { o.cl.material.linewidth = S.lwC; });
      render();
    });
    $("ws").addEventListener("input", function () {
      S.ws = Math.pow(10, +this.value);
      $("ws-v").textContent = fmt(S.ws, 3);
      refilter(); render();
    });
    $("reg-fit").addEventListener("click", function () { setRegion(shownBox(), true); });
    $("reg-all").addEventListener("click", function () { setRegion(null, true); });
    $("reg-pick").addEventListener("click", function () {
      if (!S.pickPoint) { alert("Click an element in the 3D view first."); return; }
      regionAround(S.pickPoint, +$("reg-r").value);
    });
    $("v-iso").addEventListener("click", function () { fitView("iso"); });
    $("v-top").addEventListener("click", function () { fitView("top"); });
    $("v-front").addEventListener("click", function () { fitView("front"); });
    $("v-side").addEventListener("click", function () { fitView("side"); });
    $("side-toggle").addEventListener("click", function () {
      var s = $("side");
      s.classList.toggle("hidden");
      this.innerHTML = s.classList.contains("hidden") ? "&raquo;" : "&laquo;";
      resize();
    });
    readScales();
    $("ws-row").style.display = "none";
    $("sum-st").textContent = "opacity " + $("st-op").value;
  }
  function readScales() {
    S.xs = Math.pow(10, +$("xs").value); S.ys = Math.pow(10, +$("ys").value); S.zs = Math.pow(10, +$("zs").value);
    root.scale.set(S.xs, S.ys, S.zs);
    $("xs-v").textContent = fmt(S.xs, 3); $("ys-v").textContent = fmt(S.ys, 3); $("zs-v").textContent = fmt(S.zs, 3);
    $("sum-view").textContent = "x" + fmt(S.xs, 2) + " y" + fmt(S.ys, 2) + " z" + fmt(S.zs, 2);
  }
  function fillFocusList() {
    opt($("sel-net"), nets3d().map(function (n, i) {
      var t = n.power ? "power" : (n.metrics && n.metrics.T_ps !== undefined ? fmt(n.metrics.T_ps, 3) + " ps" : "");
      return [i, n.name + (t ? "  [" + t + "]" : "") + (n.role === "aggressor" ? "  (aggressor)" : "")];
    }), S.focus);
  }
  function fillArcs() {
    var items = arcList(focusNet());
    opt($("sel-arc"), items);
    S.arc = items.length ? +items[0][0] : 0;
    $("sel-arc").value = S.arc;
  }
  function fillSinks() {
    var a = arcOf(focusNet(), true);
    if (!a) {
      var p = focusNet().powerres;
      opt($("sel-sink"), [[0, p && p.worst ? "worst pin " + p.worst : "-"]]);
      S.det = 0;
      return;
    }
    opt($("sel-sink"), a.details.map(function (d, i) { return [i, d.name + "  (" + fmt(d.T, 3) + " ps)"]; }));
    S.det = 0;
  }
  var METRICS_SIG = [
    ["delay", "delay contribution (ps)"],
    ["arrival", "cumulative delay: Elmore at the wire (ps)"],
    ["dv", "delta delay across the wire (ps)"],
    ["ucum", "cumulative Reff: driver -> wire (ohm)"],
    ["du", "delta Reff across the wire (ohm per A)"],
    ["cdelay", "capacitance delay cost on the wire (ps)"],
    ["env", "max delay share over all sinks"],
    ["reff", "Reff contribution (ohm)"],
    ["cur", "share of the sink current"],
    ["R", "resistance (ohm)"],
    ["rpl", "resistance per length (ohm/um)"],
    ["ccap", "capacitance on the wire (fF)"],
    ["neck", "neck / single-via candidates"],
    ["one", "single colour"]];
  var METRICS_PWR = [
    ["ir", "IR dissipation share (equal pin currents)"],
    ["ircur", "current (A per 1 A total)"],
    ["prr", "Reff contribution to the worst pin (ohm)"],
    ["R", "resistance (ohm)"],
    ["rpl", "resistance per length (ohm/um)"],
    ["ccap", "capacitance on the wire (fF)"],
    ["one", "single colour"]];
  function fillMetrics() {
    var power = powerMode(focusNet(), true);
    var list = power ? METRICS_PWR : METRICS_SIG;
    var keep = list.some(function (m) { return m[0] === S.metric; });
    opt($("sel-metric"), list, keep ? S.metric : list[0][0]);
    S.metric = $("sel-metric").value;
    var nl = power ? [["none", "none"], ["v", "IR drop per amp (ohm)"], ["c", "capacitance (fF)"]] :
      [["none", "none"], ["arr", "cumulative delay (ps)"], ["ucum", "cumulative Reff (ohm)"], ["c", "capacitance (fF)"]];
    var nk = nl.some(function (m) { return m[0] === S.nmetric; });
    opt($("sel-nmetric"), nl, nk ? S.nmetric : "none");
    S.nmetric = $("sel-nmetric").value;
    var a = arcOf(focusNet(), true), d = detOf(focusNet(), true);
    $("sum-focus").textContent = focusNet().name + (a ? " " + a.trans : power ? " power" : "") + (d ? " > " + d.name : "");
  }

  // ---------------------------------------------------------- net objects
  function netObj(i) {
    var n = nets3d()[i];
    if (!n._o) { n._o = { n: n, i: i, g: buildGeom(n), grp: null }; }
    return n._o;
  }
  function buildGeom(n) {
    var e = n.elems, cnt = e.n;
    var x1 = arr(e, "x1"), y1 = arr(e, "y1"), z1 = arr(e, "z1"),
      x2 = arr(e, "x2"), y2 = arr(e, "y2"), z2 = arr(e, "z2"),
      w = arr(e, "w"), kind = arr(e, "kind", "u1"), cls = arr(e, "cls", "u2");
    var rcl = ds().rclasses;
    var thick = rcl.map(function (nm) {
      var li = layerIndex[nm];
      return li === undefined ? null : DATA.layers[li].zt - DATA.layers[li].zb;
    });
    var g = { n: cnt, cx: new Float32Array(cnt), cy: new Float32Array(cnt), cz: new Float32Array(cnt),
      len: new Float32Array(cnt), w: w, h: new Float32Array(cnt), ang: new Float32Array(cnt),
      vert: new Uint8Array(cnt), x1: x1, y1: y1, z1: z1, x2: x2, y2: y2, z2: z2, kind: kind,
      cls: cls, R: arr(e, "R"), names: e._names || (e._names = e.names.split("\n")),
      L: new Float32Array(cnt), shape: arr(e, "shape", "i4"), neck: new Uint8Array(cnt) };
    var bb = [1e30, 1e30, 1e30, -1e30, -1e30, -1e30];
    for (var i = 0; i < cnt; i++) {
      var dx = x2[i] - x1[i], dy = y2[i] - y1[i], dz = z2[i] - z1[i];
      var dxy = Math.sqrt(dx * dx + dy * dy);
      g.L[i] = dxy;
      g.cx[i] = 0.5 * (x1[i] + x2[i]); g.cy[i] = 0.5 * (y1[i] + y2[i]); g.cz[i] = 0.5 * (z1[i] + z2[i]);
      if (Math.abs(dz) > 1e-9 && dxy < Math.max(w[i], 1e-6) * 2) {
        g.vert[i] = 1; g.h[i] = Math.abs(dz);
      } else {
        var th = thick[cls[i]];
        g.h[i] = th ? th * 0.7 : 0.05; g.len[i] = dxy; g.ang[i] = Math.atan2(dy, dx);
      }
      bb[0] = Math.min(bb[0], x1[i], x2[i]); bb[3] = Math.max(bb[3], x1[i], x2[i]);
      bb[1] = Math.min(bb[1], y1[i], y2[i]); bb[4] = Math.max(bb[4], y1[i], y2[i]);
      bb[2] = Math.min(bb[2], z1[i], z2[i]); bb[5] = Math.max(bb[5], z1[i], z2[i]);
    }
    g.bb = bb;
    (n.necks || []).forEach(function (k) { if (k.view >= 0 && k.view < cnt) { g.neck[k.view] = 1; } });
    return g;
  }
  function ensureMeshes(o) {
    if (o.grp) { return; }
    var n = o.n, g = o.g;
    o.grp = new T3.Group();
    o.elem = new T3.InstancedMesh(boxGeo, clipMat(new T3.MeshLambertMaterial({ color: 0xffffff })), Math.max(1, g.n));
    o.elem.instanceMatrix.setUsage(T3.DynamicDrawUsage);
    o.elem.frustumCulled = false;
    o.elem.count = 0;
    o.elem.userData = { o: o, kind: "elem" };
    o.grp.add(o.elem);
    o.rl = new T3.LineSegments2(new T3.LineSegmentsGeometry(), lineMat(S.lwR));
    o.rl.frustumCulled = false;
    o.rl.userData = { o: o, kind: "rline" };
    o.rl.visible = false;
    o.grp.add(o.rl);
    o.cl = new T3.LineSegments2(new T3.LineSegmentsGeometry(), lineMat(S.lwC));
    o.cl.frustumCulled = false;
    o.cl.userData = { o: o, kind: "cc" };
    o.cl.visible = false;
    o.grp.add(o.cl);
    o.gp = new T3.Points(new T3.BufferGeometry(), clipMat(new T3.PointsMaterial({ size: 6, sizeAttenuation: false, vertexColors: true })));
    o.gp.frustumCulled = false;
    o.gp.userData = { o: o, kind: "cg" };
    o.grp.add(o.gp);
    var nd = n.nodes;
    if (nd && nd.n) {
      o.nodes = new T3.Points(new T3.BufferGeometry(), clipMat(new T3.PointsMaterial({ size: S.nodeSize,
        sizeAttenuation: false, vertexColors: true })));
      o.nodes.frustumCulled = false;
      o.nodes.userData = { o: o, kind: "node" };
      o.grp.add(o.nodes);
    }
    o.cn = new T3.Points(new T3.BufferGeometry(), clipMat(new T3.PointsMaterial({ size: S.nodeSize,
      sizeAttenuation: false, vertexColors: true })));
    o.cn.frustumCulled = false;
    o.cn.userData = { o: o, kind: "cnode" };
    o.grp.add(o.cn);
    o.pins = new T3.InstancedMesh(boxGeo, clipMat(new T3.MeshLambertMaterial({ color: 0xffffff })), 4096);
    o.pins.frustumCulled = false;
    o.pins.count = 0;
    o.pins.userData = { o: o, kind: "pin" };
    o.pinList = [];
    o.fm = new T3.Mesh(new T3.BufferGeometry(), clipMat(new T3.MeshBasicMaterial({ vertexColors: true,
      side: T3.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 })));
    o.fm.frustumCulled = false;
    o.fm.userData = { o: o, kind: "face" };
    o.fm.visible = false;
    o.grp.add(o.fm);
    o.grp.add(o.pins);
    root.add(o.grp);
  }
  function shownObjs() {
    var out = [];
    Object.keys(S.shown).forEach(function (k) {
      var o = netObj(+k);
      ensureMeshes(o);
      out.push(o);
    });
    return out;
  }
  function hideAllNets() {
    if (!DATA.datasets[S.ds]._nets3d) { return; }
    nets3d().forEach(function (n) { if (n._o && n._o.grp) { n._o.grp.visible = false; } });
  }

  // ---------------------------------------------------------- values
  function elemValues(o, focus) {
    var n = o.n, g = o.g, cnt = g.n, v = new Float32Array(cnt), i;
    var a = arcOf(n, focus), d = detOf(n, focus), p = n.powerres, m = S.metric;
    var power = powerMode(n, focus);
    var res = { label: "", unit: "", share: null };
    if (power && (m === "delay" || m === "cdelay" || m === "env" || m === "reff" || m === "cur" ||
      m === "arrival" || m === "dv" || m === "ucum" || m === "du")) { m = "ir"; }
    if (!power && (m === "ir" || m === "ircur" || m === "prr")) { m = "delay"; }
    if (m === "delay" && d) { v.set(arr(d, "cr")); res.unit = "ps"; res.share = d.T; res.label = "Delay contribution to " + d.name; }
    else if (m === "arrival" && a && a.vlo) {
      var lo = arr(a, "vlo"), hi = arr(a, "vhi");
      for (i = 0; i < cnt; i++) { v[i] = 0.5 * (lo[i] + hi[i]); }
      res.unit = "ps"; res.share = d ? d.T : null; res.label = "Cumulative delay (Elmore at the wire)";
    } else if (m === "dv" && a && a.dv) { v.set(arr(a, "dv")); res.unit = "ps"; res.label = "Delta delay across the wire"; }
    else if (m === "ucum" && d && d.ulo) {
      var ul = arr(d, "ulo"), uh = arr(d, "uhi");
      for (i = 0; i < cnt; i++) { v[i] = 0.5 * (ul[i] + uh[i]); }
      res.unit = "ohm"; res.share = d.reff; res.label = "Cumulative Reff driver -> wire, path to " + d.name;
    } else if (m === "du" && d && d.du) { v.set(arr(d, "du")); res.unit = "ohm"; res.label = "Delta Reff across the wire (1 A into " + d.name + ")"; }
    else if (m === "cdelay" && d && d.cc) { v.set(arr(d, "cc")); res.unit = "ps"; res.share = d.T; res.label = "Capacitance delay cost for " + d.name; }
    else if (m === "env" && a) { v.set(arr(a, "env")); res.unit = "share"; res.label = "Max delay share over all sinks"; }
    else if (m === "reff" && d) { v.set(arr(d, "rr")); res.unit = "ohm"; res.share = d.reff; res.label = "Reff contribution to " + d.name; }
    else if (m === "cur" && d) { v.set(arr(d, "cur")); res.unit = "share"; res.label = "Share of the current into " + d.name; }
    else if (m === "R") { v.set(g.R); res.unit = "ohm"; res.label = "Resistance"; }
    else if (m === "rpl") {
      for (i = 0; i < cnt; i++) { v[i] = g.kind[i] === 0 && g.L[i] > 1e-4 ? g.R[i] / g.L[i] : 0; }
      res.unit = "ohm/um"; res.label = "Resistance per length (wires)";
    } else if (m === "ccap" && n.elems.C) { v.set(arr(n.elems, "C")); res.unit = "fF"; res.label = "Capacitance on each wire"; }
    else if (m === "neck") { for (i = 0; i < cnt; i++) { v[i] = g.neck[i]; } res.unit = "flag"; res.label = "Neck / single-via candidates"; }
    else if (m === "ir" && p && p.ok) { v.set(arr(p, "ir_share")); res.unit = "share"; res.label = "IR dissipation share"; }
    else if (m === "ircur" && p && p.ok) { v.set(arr(p, "ir_cur")); res.unit = "A/A"; res.label = "Current per 1 A total"; }
    else if (m === "prr" && p && p.ok && p.rr) { v.set(arr(p, "rr")); res.unit = "ohm"; res.label = "Reff contribution to " + p.worst; }
    else { for (i = 0; i < cnt; i++) { v[i] = 1; } res.label = "Single colour"; res.unit = ""; m = "one"; }
    res.m = m;
    res.v = v;
    return res;
  }
  function capValues(o, focus) {
    var n = o.n, d = detOf(n, focus), res = { cc: null, cg: null, unit: "", label: "" };
    var cg = arr(n.elems, "Cg");
    if (S.cmetric === "cdelay" && d) {
      res.cc = n.cc && d.ccw ? arr(d, "ccw") : null;
      res.cg = d.cgd ? arr(d, "cgd") : null;
      res.cf = n.faces && n.faces.n && d.fd ? arr(d, "fd") : null;
      res.unit = "ps"; res.label = "Capacitor delay cost for " + d.name;
    } else {
      res.cc = n.cc ? arr(n.cc, "c") : null;
      res.cg = cg;
      res.cf = n.faces && n.faces.n ? arr(n.faces, "c") : null;
      res.unit = "fF"; res.label = "Capacitance";
    }
    return res;
  }
  function computeAll() {
    var objs = shownObjs();
    vmaxR = 0; vminR = 0; vmaxC = 0; vmaxF = 0;
    S.leg = null; S.cleg = null;
    objs.forEach(function (o) {
      var focus = o.i === S.focus, colour = focus || S.others === "own";
      o.val = elemValues(o, focus);
      o.cval = capValues(o, focus);
      o.colour = colour;
      if (focus) { S.leg = o.val; S.cleg = o.cval; }
      if (colour) {
        var v = o.val.v, i;
        for (i = 0; i < v.length; i++) { if (v[i] > vmaxR) { vmaxR = v[i]; } if (v[i] < vminR) { vminR = v[i]; } }
        [o.cval.cc, o.cval.cg].forEach(function (c) {
          if (c) { for (i = 0; i < c.length; i++) { if (c[i] > vmaxC) { vmaxC = c[i]; } } }
        });
        if (o.cval.cf) { for (i = 0; i < o.cval.cf.length; i++) { if (o.cval.cf[i] > vmaxF) { vmaxF = o.cval.cf[i]; } } }
      }
    });
    if (!(vmaxR > 0)) { vmaxR = 1; }
    if (!(vmaxC > 0)) { vmaxC = 1; }
    if (!(vmaxF > 0)) { vmaxF = 1; }
  }
  function norm(v, max) {
    var top = max * S.cmax;
    if (S.scale === "log") {
      var lo = top * 1e-3;
      if (v <= lo) { return 0; }
      return Math.min(1, Math.log(v / lo) / Math.log(top / lo));
    }
    return Math.min(1, Math.max(0, v / top));
  }

  // ---------------------------------------------------------- filtering
  function inRegion(x, y, z) {
    var r = S.region;
    return !r || (x >= r.x[0] && x <= r.x[1] && y >= r.y[0] && y <= r.y[1] && z >= r.z[0] && z <= r.z[1]);
  }
  function rebuildAll() {
    nets3d().forEach(function (n, i) { if (n._o && n._o.grp) { n._o.grp.visible = !!S.shown[i]; } });
    computeAll();
    refilter();
    recolorStructure();
    legend();
    status();
    render();
  }
  function refilter() {
    var objs = shownObjs();
    var shownNames = {};
    objs.forEach(function (o) { shownNames[o.n.name] = 1; });
    objs.forEach(function (o) {
      filterElems(o);
      filterCaps(o, shownNames);
      filterFaces(o);
      filterNodes(o);
      updatePins(o);
    });
    recolorAll();
    collectLabels();
  }
  function filterElems(o) {
    var g = o.g, clsRow = ds()._clsRow, v = o.val.v, k = 0;
    var thr = o.val.m === "neck" || o.val.m === "one" ? 0 : S.thrR * vmaxR;
    var pd = S.path > 0 ? detOf(o.n, o.i === S.focus) : null, pcur = pd ? arr(pd, "cur") : null;
    var bb = g.bb, wmin = 0.0015 * Math.max(bb[3] - bb[0], bb[4] - bb[1]);
    o.vis = [];
    o.nVisReg = 0;
    var lines = S.drawR === "lines";
    var lpos = lines ? [] : null;
    if (S.show.r) {
      for (var i = 0; i < g.n; i++) {
        if (!rowOn(clsRow[g.cls[i]], "r")) { continue; }
        if (thr > 0 && v[i] < thr) { continue; }
        if (pcur && !(pcur[i] >= S.path)) { continue; }
        o.vis.push(i);
        if (inRegion(g.cx[i], g.cy[i], g.cz[i])) { o.nVisReg++; }
        if (lines) {
          lpos.push(g.x1[i], g.y1[i], g.z1[i], g.x2[i], g.y2[i], g.z2[i]);
          continue;
        }
        var w = Math.max(g.w[i] * (g.kind[i] ? 1.5 : 1), wmin) * S.ws;
        tmpV.set(g.cx[i], g.cy[i], g.cz[i]);
        if (g.vert[i]) { tmpQ.identity(); tmpS.set(w, w, Math.max(g.h[i], 1e-6)); }
        else {
          tmpQ.setFromAxisAngle(zAxis, g.ang[i]);
          tmpS.set(Math.max(g.len[i] + (g.kind[i] ? 0 : w * 0.5), w * 0.5), w, g.h[i]);
        }
        tmpM.compose(tmpV, tmpQ, tmpS);
        o.elem.setMatrixAt(k, tmpM);
        k++;
      }
    }
    o.elem.count = k;
    o.elem.instanceMatrix.needsUpdate = true;
    if (k) { o.elem.computeBoundingSphere(); }
    o.elem.visible = !lines;
    o.rl.visible = lines && o.vis.length > 0;
    if (lines) { setLines(o.rl, lpos); }
  }
  function setLines(obj, pos) {
    var geo = new T3.LineSegmentsGeometry();
    if (pos.length) {
      geo.setPositions(new Float32Array(pos));
      geo.setColors(new Float32Array(pos.length));
    }
    obj.geometry.dispose();
    obj.geometry = geo;
  }
  function lineColors(obj, n, colorOf) {
    if (!n) { return; }
    var c = new Float32Array(n * 6);
    for (var k = 0; k < n; k++) {
      var col = colorOf(k);
      c[6 * k] = c[6 * k + 3] = col[0];
      c[6 * k + 1] = c[6 * k + 4] = col[1];
      c[6 * k + 2] = c[6 * k + 5] = col[2];
    }
    obj.geometry.setColors(c);
  }
  function filterCaps(o, shownNames) {
    var n = o.n, g = o.g, clsRow = ds()._clsRow, layRow = ds()._layRow;
    // coupling lines
    o.ccVis = [];
    var cc = n.cc, cv = o.cval.cc, thr = S.thrC * vmaxC;
    if (S.show.cc && cc && cv && o.colour && !(S.pair && o.i !== S.focus)) {
      var lv = arr(cc, "lv", "i2"), la = arr(cc, "la", "i2"), ag = arr(cc, "a", "u2");
      for (var i = 0; i < cc.n; i++) {
        if (lv[i] >= 0 && !rowOn(layRow[lv[i]], "c")) { continue; }
        if (la[i] >= 0 && !rowOn(layRow[la[i]], "c")) { continue; }
        if (thr > 0 && cv[i] < thr) { continue; }
        if (S.ccShownOnly && !shownNames[cc.names[ag[i]]]) { continue; }
        if (S.pair && cc.names[ag[i]] !== S.pair.bn) { continue; }
        o.ccVis.push(i);
      }
    }
    var m = o.ccVis.length, cpos = [];
    if (m) {
      var x1 = arr(cc, "x1"), y1 = arr(cc, "y1"), z1 = arr(cc, "z1"), x2 = arr(cc, "x2"), y2 = arr(cc, "y2"), z2 = arr(cc, "z2");
      o.ccVis.forEach(function (i) { cpos.push(x1[i], y1[i], z1[i], x2[i], y2[i], z2[i]); });
    }
    setLines(o.cl, cpos);
    o.cl.visible = m > 0;
    // ground capacitance points at the wire midpoints
    o.cgVis = [];
    var cg = o.cval.cg;
    if (S.show.cg && cg && o.colour) {
      for (var j = 0; j < g.n; j++) {
        if (!(cg[j] > 0) || !rowOn(clsRow[g.cls[j]], "c")) { continue; }
        if (thr > 0 && cg[j] < thr) { continue; }
        o.cgVis.push(j);
      }
    }
    var q = o.cgVis.length, pp = new Float32Array(q * 3);
    o.cgVis.forEach(function (j, k) { pp[3 * k] = g.cx[j]; pp[3 * k + 1] = g.cy[j]; pp[3 * k + 2] = g.cz[j]; });
    var g2 = new T3.BufferGeometry();
    g2.setAttribute("position", new T3.BufferAttribute(pp, 3));
    g2.setAttribute("color", new T3.BufferAttribute(new Float32Array(q * 3), 3));
    o.gp.geometry.dispose();
    o.gp.geometry = g2;
    o.gp.visible = q > 0;
  }
  function shapeRow(sid) {
    var st = DATA.structure;
    var l = sid < st.nbox ? arr(st, "l", "u2")[sid] : st.polys[sid - st.nbox].l;
    return rowKey(st.layers[l].name);
  }
  function faceTris(sid, f, out) {
    var st = DATA.structure, q;
    if (sid < st.nbox) {
      var x1 = arr(st, "x1")[sid], y1 = arr(st, "y1")[sid], z1 = arr(st, "z1")[sid],
        x2 = arr(st, "x2")[sid], y2 = arr(st, "y2")[sid], z2 = arr(st, "z2")[sid];
      if (f === 0 || f === 1) { var x = f ? x2 : x1; q = [x, y1, z1, x, y2, z1, x, y2, z2, x, y1, z2]; }
      else if (f === 2 || f === 3) { var y = f === 3 ? y2 : y1; q = [x1, y, z1, x2, y, z1, x2, y, z2, x1, y, z2]; }
      else { var z = f === 5 ? z2 : z1; q = [x1, y1, z, x2, y1, z, x2, y2, z, x1, y2, z]; }
      out.push(q[0], q[1], q[2], q[3], q[4], q[5], q[6], q[7], q[8], q[0], q[1], q[2], q[6], q[7], q[8], q[9], q[10], q[11]);
      return 2;
    }
    var p = st.polys[sid - st.nbox], v = p.v, m = v.length / 2, k;
    if (f <= 1) {
      var zz = f ? p.z2 : p.z1;
      for (k = 1; k < m - 1; k++) {
        out.push(v[0], v[1], zz, v[2 * k], v[2 * k + 1], zz, v[2 * k + 2], v[2 * k + 3], zz);
      }
      return m - 2;
    }
    k = f - 2;
    var a = 2 * k, b = 2 * ((k + 1) % m);
    out.push(v[a], v[a + 1], p.z1, v[b], v[b + 1], p.z1, v[b], v[b + 1], p.z2,
      v[a], v[a + 1], p.z1, v[b], v[b + 1], p.z2, v[a], v[a + 1], p.z2);
    return 2;
  }
  function filterFaces(o) {
    var n = o.n, F = n.faces, vals = o.cval.cf;
    o.fVis = []; o.faceOfTri = []; o.fTotal = 0; o.fShown = 0;
    if (S.show.cf && F && F.n && vals && DATA.structure && o.colour) {
      var sid = arr(F, "s", "i4"), side = arr(F, "side", "u1"), cand = [], tot = 0, i;
      var fag = F.a ? arr(F, "a", "u2") : null, shownF = {};
      shownObjs().forEach(function (q) { shownF[q.n.name] = 1; });
      for (i = 0; i < F.n; i++) {
        if (fag && S.pair && F.anames[fag[i]] !== S.pair.bn) { continue; }
        if (fag && S.ccShownOnly && !shownF[F.anames[fag[i]]]) { continue; }
        if (S.pair && o.i !== S.focus) { continue; }
        if (S.faceSide === "victim" && side[i] !== 0) { continue; }
        if (S.faceSide === "aggressor" && side[i] !== 1) { continue; }
        if (!(vals[i] > 0) || !rowOn(shapeRow(sid[i]), "s")) { continue; }
        cand.push(i); tot += vals[i];
      }
      cand.sort(function (a, b) { return vals[b] - vals[a]; });
      var acc = 0;
      for (i = 0; i < cand.length; i++) {
        if (acc >= S.faceCover * tot && o.fVis.length) { break; }
        o.fVis.push(cand[i]); acc += vals[cand[i]];
      }
      o.fTotal = tot; o.fShown = acc;
    }
    var pos = [], ff = F ? arr(F, "f", "u1") : null, ss = F ? arr(F, "s", "i4") : null;
    o.fVis.forEach(function (i, k) {
      var nt = faceTris(ss[i], ff[i], pos);
      for (var t = 0; t < nt; t++) { o.faceOfTri.push(k); }
    });
    var geo = new T3.BufferGeometry();
    geo.setAttribute("position", new T3.BufferAttribute(new Float32Array(pos), 3));
    geo.setAttribute("color", new T3.BufferAttribute(new Float32Array(pos.length), 3));
    o.fm.geometry.dispose();
    o.fm.geometry = geo;
    o.fm.visible = o.fVis.length > 0;
  }
  function nodeRow(l) { return l >= 0 && DATA.layers[l] ? rowKey(DATA.layers[l].name) : null; }
  function nodeLayerOn(l) {
    var k = nodeRow(l);
    return !k || rowOn(k, "r") || rowOn(k, "c");
  }
  function filterNodes(o) {
    var nd = o.n.nodes;
    o.nVis = [];
    if (o.nodes && nd) {
      var x = arr(nd, "x"), y = arr(nd, "y"), z = arr(nd, "z"), l = arr(nd, "l", "i2"), pos = [];
      for (var j = 0; j < nd.n; j++) {
        if (!nodeLayerOn(l[j])) { continue; }
        o.nVis.push(j);
        pos.push(x[j], y[j], z[j]);
      }
      var geo = new T3.BufferGeometry();
      geo.setAttribute("position", new T3.BufferAttribute(new Float32Array(pos), 3));
      geo.setAttribute("color", new T3.BufferAttribute(new Float32Array(pos.length), 3));
      o.nodes.geometry.dispose();
      o.nodes.geometry = geo;
      o.nodes.visible = S.show.nodes && o.nVis.length > 0;
    }
    // aggressor ends of the shown coupling lines whose net is not shown
    o.cnVis = [];
    var cc = o.n.cc, cpos = [];
    if (cc && o.ccVis && o.ccVis.length) {
      var shown = {};
      shownObjs().forEach(function (q) { shown[q.n.name] = 1; });
      var ag = arr(cc, "a", "u2"), x2 = arr(cc, "x2"), y2 = arr(cc, "y2"), z2 = arr(cc, "z2");
      var seen = {}, on = cc._on || (cc._on = (cc.on || "").split("\n"));
      o.ccVis.forEach(function (i) {
        if (shown[cc.names[ag[i]]] || seen[on[i]]) { return; }
        seen[on[i]] = 1;
        o.cnVis.push(i);
        cpos.push(x2[i], y2[i], z2[i]);
      });
    }
    var g2 = new T3.BufferGeometry();
    g2.setAttribute("position", new T3.BufferAttribute(new Float32Array(cpos), 3));
    g2.setAttribute("color", new T3.BufferAttribute(new Float32Array(cpos.length), 3));
    o.cn.geometry.dispose();
    o.cn.geometry = g2;
    o.cn.visible = S.show.nodes && o.cnVis.length > 0;
  }
  function updatePins(o) {
    o.pins.count = 0;
    o.pins.visible = S.show.pins && o.i === S.focus;
    var n = o.n;
    if (!o.pins.visible || !n.nodes) { return; }
    var nd = n.nodes, x = arr(nd, "x"), y = arr(nd, "y"), z = arr(nd, "z");
    var drv = [], snk = [], a = arcOf(n, true);
    if (a) { drv = a.drv || []; snk = a.sinks.map(function (s) { return s.node; }); }
    else if (n.powerres && n.powerres.ok) {
      drv = n.powerres.drv || [];
      snk = (n.powerres.pins || []).map(function (s) { return s.node; });
    }
    var bb = o.g.bb, size = Math.max((n.elems.dflt_w || 0.05) * 2.5, 0.004 * Math.max((bb[3] - bb[0]) * S.xs, (bb[4] - bb[1]) * S.ys));
    var c2 = new T3.Color(cssv("--series-2")), c3 = new T3.Color(cssv("--series-3")), k = 0;
    o.pinList = [];
    var sinkInfo = {};
    if (a) { a.sinks.forEach(function (s) { sinkInfo[s.node] = s; }); }
    else if (n.powerres && n.powerres.ok) { (n.powerres.pins || []).forEach(function (s) { sinkInfo[s.node] = s; }); }
    function put(list, col) {
      list.forEach(function (i) {
        if (i < 0 || k >= 4096) { return; }
        o.pinList.push({ node: i, drv: col === c2, info: sinkInfo[i] });
        tmpV.set(x[i], y[i], z[i]);
        tmpS.set(size / S.xs, size / S.ys, size / Math.max(S.zs, 1e-6));
        tmpM.compose(tmpV, tmpQ.identity(), tmpS);
        o.pins.setMatrixAt(k, tmpM);
        o.pins.setColorAt(k, col);
        k++;
      });
    }
    put(drv, c2);
    put(snk.slice(0, 4000), c3);
    o.pins.count = k;
    o.pins.instanceMatrix.needsUpdate = true;
    if (o.pins.instanceColor) { o.pins.instanceColor.needsUpdate = true; }
  }

  // ---------------------------------------------------------- colouring
  function otherGrey() { return new T3.Color(isDark() ? "#5f5f5f" : "#a9a9a9"); }
  function recolorAll() {
    var neutral = new T3.Color(cssv("--neutral")), one = new T3.Color(cssv("--series-1")), grey = otherGrey();
    shownObjs().forEach(function (o) {
      var v = o.val.v, m = o.val.m, g = o.g;
      var rcol = [];
      for (var k = 0; k < o.vis.length; k++) {
        var i = o.vis[k];
        if (!o.colour) { tmpC.copy(grey); }
        else if (m === "one") { tmpC.copy(one); }
        else if (m === "neck") { if (g.neck[i]) { rampAt(1, rgb); tmpC.setRGB(rgb[0], rgb[1], rgb[2]); } else { tmpC.copy(neutral); } }
        else if (v[i] <= 0) { tmpC.copy(neutral); }
        else { rampAt(norm(v[i], vmaxR), rgb); tmpC.setRGB(rgb[0], rgb[1], rgb[2]); }
        if (S.drawR === "lines") { rcol.push([tmpC.r, tmpC.g, tmpC.b]); } else { o.elem.setColorAt(k, tmpC); }
      }
      if (S.drawR === "lines") { lineColors(o.rl, rcol.length, function (q) { return rcol[q]; }); }
      else if (o.elem.instanceColor) { o.elem.instanceColor.needsUpdate = true; }
      function paint(attr, list, vals, stride) {
        list.forEach(function (i, k) {
          var c;
          if (!o.colour || !vals) { c = [grey.r, grey.g, grey.b]; }
          else if (!(vals[i] > 0)) { c = [neutral.r, neutral.g, neutral.b]; }
          else { rampAt(norm(vals[i], vmaxC), rgb); c = rgb.slice(); }
          for (var s = 0; s < stride; s++) { attr.setXYZ(k * stride + s, c[0], c[1], c[2]); }
        });
        attr.needsUpdate = true;
      }
      lineColors(o.cl, o.ccVis.length, function (k) {
        var i = o.ccVis[k], vals = o.cval.cc;
        if (!o.colour || !vals) { return [grey.r, grey.g, grey.b]; }
        if (!(vals[i] > 0)) { return [neutral.r, neutral.g, neutral.b]; }
        rampAt(norm(vals[i], vmaxC), rgb);
        return rgb.slice();
      });
      paint(o.gp.geometry.attributes.color, o.cgVis, o.cval.cg, 1);
      if (o.fVis && o.fVis.length) {
        var fc = o.fm.geometry.attributes.color, fv = o.cval.cf;
        o.faceOfTri.forEach(function (k, t) {
          var val = fv[o.fVis[k]], c;
          if (!o.colour) { c = [grey.r, grey.g, grey.b]; }
          else { rampAt(norm(val, vmaxF), rgb); c = rgb.slice(); }
          for (var s3 = 0; s3 < 3; s3++) { fc.setXYZ(3 * t + s3, c[0], c[1], c[2]); }
        });
        fc.needsUpdate = true;
      }
      if (o.cn.visible) {
        var cnc = o.cn.geometry.attributes.color;
        for (var q = 0; q < cnc.count; q++) { cnc.setXYZ(q, grey.r, grey.g, grey.b); }
        cnc.needsUpdate = true;
      }
      if (o.nodes) {
        var col = o.nodes.geometry.attributes.color, nd = o.n.nodes, nv = null, nmax = 0, j;
        var cmap = arr(nd, "cm", "i4");
        var fa = arcOf(o.n, o.i === S.focus), fd = detOf(o.n, o.i === S.focus);
        if (S.nmetric === "c") { nv = arr(nd, "c"); }
        else if (S.nmetric === "arr" && fa && fa.nv) { nv = arr(fa, "nv"); }
        else if (S.nmetric === "ucum" && fd && fd.nu) { nv = arr(fd, "nu"); }
        else if (S.nmetric === "v" && o.n.powerres && o.n.powerres.v) { nv = arr(o.n.powerres, "v"); }
        if (nv) { for (j = 0; j < nv.length; j++) { if (nv[j] > nmax) { nmax = nv[j]; } } }
        var base = o.colour ? new T3.Color(cssv("--text-secondary")) : grey;
        for (j = 0; j < col.count; j++) {
          var val = nv ? nv[cmap[o.nVis[j]]] : 0;
          if (nv && nmax > 0) { rampAt(norm(val, nmax), rgb); col.setXYZ(j, rgb[0], rgb[1], rgb[2]); }
          else { col.setXYZ(j, base.r, base.g, base.b); }
        }
        col.needsUpdate = true;
        o.nmax = nmax;
      }
    });
  }

  // ---------------------------------------------------------- structure
  var GREYS_L = ["#9c9c9c", "#c2c2c2", "#b0b0b0", "#d6d6d6"];
  var GREYS_D = ["#5a5a5a", "#7a7a7a", "#6a6a6a", "#8a8a8a"];
  function buildStructure() {
    var st = DATA.structure;
    if (!st) { return; }
    stGroup = new T3.Group();
    root.add(stGroup);
    var L = st.layers.length, i;
    var li = arr(st, "l", "u2"), x1 = arr(st, "x1"), y1 = arr(st, "y1"), z1 = arr(st, "z1"),
      x2 = arr(st, "x2"), y2 = arr(st, "y2"), z2 = arr(st, "z2");
    var per = [], polysPer = [];
    for (i = 0; i < L; i++) { per.push([]); polysPer.push([]); }
    for (i = 0; i < st.nbox; i++) { per[li[i]].push(i); }
    st.polys.forEach(function (p, k) { polysPer[p.l].push(k); });
    var op = +$("st-op").value;
    for (var l = 0; l < L; l++) {
      var entry = { boxes: per[l], polys: polysPer[l], meshes: [], key: rowKey(st.layers[l].name) };
      if (per[l].length) {
        var mat = clipMat(new T3.MeshLambertMaterial({ color: 0xffffff, transparent: true, opacity: op, depthWrite: false }));
        var im = new T3.InstancedMesh(boxGeo, mat, per[l].length);
        per[l].forEach(function (b, k) {
          tmpV.set(0.5 * (x1[b] + x2[b]), 0.5 * (y1[b] + y2[b]), 0.5 * (z1[b] + z2[b]));
          tmpS.set(Math.max(x2[b] - x1[b], 1e-6), Math.max(y2[b] - y1[b], 1e-6), Math.max(z2[b] - z1[b], 1e-6));
          tmpM.compose(tmpV, tmpQ.identity(), tmpS);
          im.setMatrixAt(k, tmpM);
          im.setColorAt(k, tmpC.set(0x999999));
        });
        im.userData = { layer: l, kind: "box" };
        im.computeBoundingSphere();
        stGroup.add(im);
        entry.meshes.push(im);
        entry.boxMesh = im;
      }
      if (polysPer[l].length) {
        var geos = [], ranges = [], off = 0;
        polysPer[l].forEach(function (pk) {
          var p = st.polys[pk], v = p.v, sh = new T3.Shape();
          sh.moveTo(v[0], v[1]);
          for (var q = 2; q < v.length; q += 2) { sh.lineTo(v[q], v[q + 1]); }
          var gg = new T3.ExtrudeGeometry(sh, { depth: Math.max(p.z2 - p.z1, 1e-6), bevelEnabled: false });
          gg.translate(0, 0, p.z1);
          if (gg.index) { gg = gg.toNonIndexed(); }
          if (gg.attributes.uv) { gg.deleteAttribute("uv"); }
          ranges.push([off, gg.attributes.position.count]);
          off += gg.attributes.position.count;
          geos.push(gg);
        });
        var merged = T3.mergeGeometries(geos, false);
        merged.setAttribute("color", new T3.BufferAttribute(new Float32Array(merged.attributes.position.count * 3), 3));
        var pm = new T3.Mesh(merged, clipMat(new T3.MeshLambertMaterial({ vertexColors: true, transparent: true,
          opacity: op, depthWrite: false, side: T3.DoubleSide })));
        pm.userData = { layer: l, kind: "poly", ranges: ranges, ids: polysPer[l] };
        stGroup.add(pm);
        entry.meshes.push(pm);
        entry.polyMesh = pm;
      }
      stLayers.push(entry);
    }
  }
  function structureVisibility() {
    if (!stGroup) { return; }
    stGroup.visible = S.show.st;
    stLayers.forEach(function (l) {
      var on = rowOn(l.key, "s");
      l.meshes.forEach(function (m) { m.visible = on; });
    });
  }
  function recolorStructure() {
    if (!stGroup) { return; }
    var st = DATA.structure, nb = st.nbox, greys = isDark() ? GREYS_D : GREYS_L;
    var heat = null, hmax = 0;
    if ($("st-mode").value === "heat") {
      heat = new Float32Array(nb + st.polys.length);
      shownObjs().forEach(function (o) {
        if (!o.colour || o.val.m === "one") { return; }
        var v = o.val.v;
        for (var k = 0; k < o.vis.length; k++) {
          var i = o.vis[k], s = o.g.shape[i];
          if (s >= 0 && v[i] > 0) { heat[s] += v[i]; }
        }
      });
      for (var j = 0; j < heat.length; j++) { if (heat[j] > hmax) { hmax = heat[j]; } }
      if (!(hmax > 0)) { heat = null; }
    }
    var neutral = new T3.Color(cssv("--neutral"));
    stLayers.forEach(function (e, l) {
      var base = new T3.Color(greys[l % greys.length]);
      function colourOf(idx) {
        if (!heat) { return base; }
        if (heat[idx] > 0) { rampAt(norm(heat[idx], hmax), rgb); return new T3.Color(rgb[0], rgb[1], rgb[2]); }
        return neutral;
      }
      if (e.boxMesh) {
        e.boxes.forEach(function (b, k) { e.boxMesh.setColorAt(k, colourOf(b)); });
        e.boxMesh.instanceColor.needsUpdate = true;
      }
      if (e.polyMesh) {
        var col = e.polyMesh.geometry.attributes.color, u = e.polyMesh.userData;
        u.ids.forEach(function (pk, q) {
          var c = colourOf(nb + pk), r = u.ranges[q];
          for (var t = r[0]; t < r[0] + r[1]; t++) { col.setXYZ(t, c.r, c.g, c.b); }
        });
        col.needsUpdate = true;
      }
    });
  }

  // ---------------------------------------------------------- region
  var EXT = null;
  function extent() {
    var bb = [1e30, 1e30, 1e30, -1e30, -1e30, -1e30];
    nets3d().forEach(function (n, i) { grow(bb, netObj(i).g.bb); });
    var st = DATA.structure;
    if (st) {
      var x1 = arr(st, "x1"), y1 = arr(st, "y1"), z1 = arr(st, "z1"), x2 = arr(st, "x2"), y2 = arr(st, "y2"), z2 = arr(st, "z2");
      for (var i = 0; i < st.nbox; i++) { grow(bb, [x1[i], y1[i], z1[i], x2[i], y2[i], z2[i]]); }
      st.polys.forEach(function (p) {
        for (var q = 0; q < p.v.length; q += 2) { grow(bb, [p.v[q], p.v[q + 1], p.z1, p.v[q], p.v[q + 1], p.z2]); }
      });
    }
    if (!(bb[0] <= bb[3])) { bb = [0, 0, 0, 1, 1, 1]; }
    var pad = 0.02 * Math.max(bb[3] - bb[0], bb[4] - bb[1], 1e-3);
    return { x: [bb[0] - pad, bb[3] + pad], y: [bb[1] - pad, bb[4] + pad], z: [bb[2] - 0.01, bb[5] + 0.01] };
  }
  function grow(bb, b) {
    for (var q = 0; q < 3; q++) { bb[q] = Math.min(bb[q], b[q]); bb[q + 3] = Math.max(bb[q + 3], b[q + 3]); }
  }
  function shownBox(contentZ) {
    var bb = [1e30, 1e30, 1e30, -1e30, -1e30, -1e30];
    shownObjs().forEach(function (o) { grow(bb, o.g.bb); });
    if (!(bb[0] <= bb[3])) { return null; }
    var pad = 0.03 * Math.max(bb[3] - bb[0], bb[4] - bb[1], 1e-3);
    return { x: [bb[0] - pad, bb[3] + pad], y: [bb[1] - pad, bb[4] + pad],
      z: contentZ ? [bb[2], bb[5]] : [EXT.z[0], EXT.z[1]] };
  }
  function buildRegionUI() {
    var h = "";
    ["x", "y", "z"].forEach(function (a) {
      h += "<div class=\"rg\"><span>" + a + "</span><input type=\"number\" class=\"num\" step=\"any\" id=\"rg-" + a + "0\">" +
        "<div class=\"dr\"><div class=\"track\"></div><div class=\"fill\" id=\"rg-" + a + "f\"></div>" +
        "<input type=\"range\" min=\"0\" max=\"1000\" step=\"1\" id=\"rg-" + a + "l\">" +
        "<input type=\"range\" min=\"0\" max=\"1000\" step=\"1\" id=\"rg-" + a + "h\"></div>" +
        "<input type=\"number\" class=\"num\" step=\"any\" id=\"rg-" + a + "1\"></div>";
    });
    $("region").innerHTML = h;
    ["x", "y", "z"].forEach(function (a) {
      function fromSlider() {
        var lo = +$("rg-" + a + "l").value, hi = +$("rg-" + a + "h").value;
        if (lo > hi) { var t = lo; lo = hi; hi = t; }
        var e = EXT[a];
        S.region[a] = [e[0] + (e[1] - e[0]) * lo / 1000, e[0] + (e[1] - e[0]) * hi / 1000];
        regionChanged(false);
      }
      $("rg-" + a + "l").addEventListener("input", fromSlider);
      $("rg-" + a + "h").addEventListener("input", fromSlider);
      [0, 1].forEach(function (k) {
        $("rg-" + a + k).addEventListener("change", function () {
          S.region[a][k] = +this.value;
          if (S.region[a][0] > S.region[a][1]) { S.region[a].reverse(); }
          regionChanged(true);
        });
      });
    });
  }
  function setRegion(r, refit) {
    S.region = r ? { x: r.x.slice(), y: r.y.slice(), z: r.z.slice() } :
      { x: EXT.x.slice(), y: EXT.y.slice(), z: EXT.z.slice() };
    regionChanged(true);
    if (refit) { fitView(lastMode, true); }
  }
  function regionAround(p, r) {
    r = Math.max(r || 1, 1e-4);
    setRegion({ x: [p.x - r, p.x + r], y: [p.y - r, p.y + r], z: EXT.z.slice() }, true);
  }
  function regionChanged(sliders) {
    ["x", "y", "z"].forEach(function (a) {
      var e = EXT[a], v = S.region[a], span = (e[1] - e[0]) || 1;
      var lo = Math.max(0, Math.min(1000, Math.round(1000 * (v[0] - e[0]) / span)));
      var hi = Math.max(0, Math.min(1000, Math.round(1000 * (v[1] - e[0]) / span)));
      if (sliders) { $("rg-" + a + "l").value = lo; $("rg-" + a + "h").value = hi; }
      $("rg-" + a + "0").value = fmt(v[0], 5);
      $("rg-" + a + "1").value = fmt(v[1], 5);
      var f = $("rg-" + a + "f");
      f.style.left = (lo / 10) + "%";
      f.style.width = (Math.max(hi - lo, 0) / 10) + "%";
    });
    var full = ["x", "y", "z"].every(function (a) {
      return S.region[a][0] <= EXT[a][0] + 1e-9 && S.region[a][1] >= EXT[a][1] - 1e-9;
    });
    $("sum-reg").textContent = full ? "all" : "x " + fmt(S.region.x[0], 3) + ".." + fmt(S.region.x[1], 3) +
      ", y " + fmt(S.region.y[0], 3) + ".." + fmt(S.region.y[1], 3);
    updateClip();
    status();
    render();
  }
  function updateClip() {
    var c = S.region, zs = S.zs, xs = S.xs, ys = S.ys;
    if (!c) { return; }
    planes[0].normal.set(1, 0, 0); planes[0].constant = -c.x[0] * xs;
    planes[1].normal.set(-1, 0, 0); planes[1].constant = c.x[1] * xs;
    planes[2].normal.set(0, 1, 0); planes[2].constant = -c.y[0] * ys;
    planes[3].normal.set(0, -1, 0); planes[3].constant = c.y[1] * ys;
    planes[4].normal.set(0, 0, 1); planes[4].constant = -c.z[0] * zs;
    planes[5].normal.set(0, 0, -1); planes[5].constant = c.z[1] * zs;
  }
  var lastMode = "iso";
  function fitView(mode, inRegionOnly) {
    lastMode = mode || "iso";
    var b = shownBox(true) || EXT;
    if (inRegionOnly && S.region) { b = { x: S.region.x, y: S.region.y, z: b.z }; }
    var bb = [b.x[0], b.y[0], b.z[0], b.x[1], b.y[1], b.z[1]];
    if (S.region) {
      bb[0] = Math.max(bb[0], S.region.x[0]); bb[3] = Math.min(bb[3], S.region.x[1]);
      bb[1] = Math.max(bb[1], S.region.y[0]); bb[4] = Math.min(bb[4], S.region.y[1]);
    }
    var cx = 0.5 * (bb[0] + bb[3]) * S.xs, cy = 0.5 * (bb[1] + bb[4]) * S.ys, cz = 0.5 * (bb[2] + bb[5]) * S.zs;
    var size = Math.max((bb[3] - bb[0]) * S.xs, (bb[4] - bb[1]) * S.ys, (bb[5] - bb[2]) * S.zs, 1e-3);
    var d = size * 1.15;
    controls.target.set(cx, cy, cz);
    if (lastMode === "top") { camera.position.set(cx, cy - d * 1e-3, cz + d); }
    else if (lastMode === "front") { camera.position.set(cx, cy - d, cz); }
    else if (lastMode === "side") { camera.position.set(cx + d, cy, cz); }
    else { camera.position.set(cx - d * 0.6, cy - d * 0.9, cz + d * 0.7); }
    camera.near = size * 1e-4;
    camera.far = size * 100;
    camera.updateProjectionMatrix();
    controls.update();
    render();
  }

  // ---------------------------------------------------------- node labels
  var LAB = [], labCanvas = null, labTrunc = 0;
  function labelText(name, l) {
    var ln = l >= 0 && DATA.layers[l] ? DATA.layers[l].name : "?";
    if (S.lab === "layer") { return ln; }
    if (S.lab === "name") { return name; }
    return name + " (" + ln + ")";
  }
  function collectLabels() {
    LAB = []; labTrunc = 0;
    if (S.lab === "off" || !curFocusReady()) { return; }
    var picked = S.labWhich === "picked", pinsOnly = S.labWhich === "pins";
    var cand = [];
    shownObjs().forEach(function (o) {
      if (S.labWhich === "focus" && o.i !== S.focus) { return; }
      var nd = o.n.nodes;
      if (nd && o.nVis && (S.show.nodes || picked || pinsOnly)) {
        var names = nodeNames(nd), x = arr(nd, "x"), y = arr(nd, "y"), z = arr(nd, "z"), l = arr(nd, "l", "i2");
        var pinSet = null;
        if (pinsOnly) {
          pinSet = {};
          (o.pinList || []).forEach(function (pe) { pinSet[pe.node] = 1; });
        }
        o.nVis.forEach(function (j) {
          if (picked && !S.labPicked[o.n.name + "|n|" + j]) { return; }
          if (pinSet && !pinSet[j]) { return; }
          if (S.labRx && !S.labRx.test(names[j])) { return; }
          cand.push({ x: x[j], y: y[j], z: z[j], t: labelText(names[j], l[j]), p: pinSet ? 1 : 0 });
        });
      }
      if (o.cnVis && o.cnVis.length && S.show.nodes && !pinsOnly) {
        var cc = o.n.cc, on = cc._on || (cc._on = (cc.on || "").split("\n"));
        var x2 = arr(cc, "x2"), y2 = arr(cc, "y2"), z2 = arr(cc, "z2"), la = arr(cc, "la", "i2");
        o.cnVis.forEach(function (i) {
          if (picked && !S.labPicked[o.n.name + "|c|" + i]) { return; }
          if (S.labRx && !S.labRx.test(on[i])) { return; }
          cand.push({ x: x2[i], y: y2[i], z: z2[i], t: labelText(on[i], la[i]), p: 0 });
        });
      }
    });
    LAB = cand;
  }
  function curFocusReady() { return !!(DATA.datasets[S.ds] && nets3d().length); }
  function drawLabels() {
    if (!labCanvas) { return; }
    var el = $("view3d"), w = el.clientWidth, h = el.clientHeight, dpr = window.devicePixelRatio || 1;
    if (labCanvas.width !== Math.round(w * dpr) || labCanvas.height !== Math.round(h * dpr)) {
      labCanvas.width = Math.round(w * dpr); labCanvas.height = Math.round(h * dpr);
      labCanvas.style.width = w + "px"; labCanvas.style.height = h + "px";
    }
    var ctx = labCanvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (!LAB.length) { $("lab-n").textContent = "0"; return; }
    ctx.font = "11px system-ui, -apple-system, Segoe UI, sans-serif";
    ctx.textBaseline = "middle";
    ctx.lineJoin = "round";
    ctx.lineWidth = 3;
    ctx.strokeStyle = cssv("--surface-1");
    ctx.fillStyle = cssv("--text-primary");
    var v = new T3.Vector3(), cell = 6, occ = {}, r = S.region, drawn = 0, inView = 0;
    for (var k = 0; k < LAB.length; k++) {
      var L = LAB[k];
      if (drawn >= S.labMax) { inView = -1; break; }
      if (r && (L.x < r.x[0] || L.x > r.x[1] || L.y < r.y[0] || L.y > r.y[1] || L.z < r.z[0] || L.z > r.z[1])) { continue; }
      v.set(L.x * S.xs, L.y * S.ys, L.z * S.zs).project(camera);
      if (v.z > 1 || v.x < -1 || v.x > 1 || v.y < -1 || v.y > 1) { continue; }
      inView++;
      var sx = (v.x + 1) * 0.5 * w + 6, sy = (1 - v.y) * 0.5 * h;
      var tw = ctx.measureText(L.t).width;
      if (S.labOverlap) {
        var c0 = Math.floor(sx / cell), c1 = Math.floor((sx + tw) / cell), r0 = Math.floor((sy - 6) / cell), r1 = Math.floor((sy + 6) / cell);
        var free = true, cx, cy;
        for (cx = c0; cx <= c1 && free; cx++) { for (cy = r0; cy <= r1; cy++) { if (occ[cx + "," + cy]) { free = false; break; } } }
        if (!free) { continue; }
        for (cx = c0; cx <= c1; cx++) { for (cy = r0; cy <= r1; cy++) { occ[cx + "," + cy] = 1; } }
      }
      ctx.strokeText(L.t, sx, sy);
      ctx.fillText(L.t, sx, sy);
      drawn++;
    }
    $("lab-n").textContent = drawn + " drawn of " + LAB.length + (inView < 0 ? " (maximum reached: zoom in or filter)" : "");
  }

  // ---------------------------------------------------------- legend / status
  function rampBar() {
    var stops = [];
    for (var i = 0; i <= 10; i++) {
      rampAt(i / 10, rgb);
      stops.push("rgb(" + Math.round(rgb[0] * 255) + "," + Math.round(rgb[1] * 255) + "," + Math.round(rgb[2] * 255) + ")");
    }
    return "<div class=\"bar\" style=\"background:linear-gradient(90deg," + stops.join(",") + ")\"></div>";
  }
  function ticks(max, unit) {
    var top = max * S.cmax, lo = S.scale === "log" ? top * 1e-3 : 0, mid = S.scale === "log" ? Math.sqrt(lo * top) : top / 2;
    function fv(v) { return unit === "share" ? pct(v) : fmt(v, 3); }
    return "<div class=\"ticks\"><span>" + fv(lo) + "</span><span>" + fv(mid) + "</span><span>" + fv(top) +
      (S.cmax < 1 ? "+" : "") + "</span></div>";
  }
  function legend() {
    var h = "", L = S.leg;
    if (!L) { $("legend").innerHTML = ""; return; }
    if (S.show.r) {
      h += "<div class=\"lt\">R: " + esc(L.label) + (L.unit && L.unit !== "flag" ? " (" + esc(L.unit) + ")" : "") + "</div>";
      if (L.m !== "one" && L.m !== "neck") {
        h += rampBar() + ticks(vmaxR, L.unit);
        if (L.share && (L.m === "arrival" || L.m === "ucum")) { h += "<div class=\"keys\">at the sink " + fmt(L.share, 4) + " " + esc(L.unit) + "</div>"; }
        else if (L.share) { h += "<div class=\"keys\">total " + fmt(L.share, 4) + " " + esc(L.unit) + "; largest element " + pct(vmaxR / L.share) + "</div>"; }
        if (vminR < -1e-6 * vmaxR) { h += "<div class=\"keys\">negative (mesh) elements shown grey, min " + fmt(vminR, 3) + "</div>"; }
      }
    }
    if ((S.show.cc || S.show.cg) && S.cleg) {
      h += "<div class=\"lt row2\">C: " + esc(S.cleg.label) + " (" + esc(S.cleg.unit) + ")</div>" + rampBar() + ticks(vmaxC, S.cleg.unit);
      h += "<div class=\"keys\">lines: coupling, victim node to aggressor node; dots: ground capacitance of a wire</div>";
    }
    if (S.show.cf && S.cleg) {
      var cov = "", fo = shownObjs().filter(function (o) { return o.i === S.focus; })[0];
      if (fo && fo.n.faces && fo.n.faces.cover) {
        cov = "; mapped to faces: own " + pct(fo.n.faces.cover[0]) + ", aggressor " + pct(fo.n.faces.cover[1]);
      }
      h += "<div class=\"lt row2\">Faces: coupling accumulated (" + esc(S.cleg.unit) + ")</div>" + rampBar() + ticks(vmaxF, S.cleg.unit) +
        "<div class=\"keys\">faces making up " + Math.round(100 * S.faceCover) + "% of the total" + cov + "</div>";
    }
    h += "<div class=\"keys\"><i style=\"background:" + cssv("--series-2") + "\"></i>driver" +
      "<i style=\"background:" + cssv("--series-3") + "\"></i>sink" +
      "<i style=\"background:" + otherGrey().getStyle() + "\"></i>other nets" +
      "<i style=\"background:" + cssv("--neutral") + "\"></i>zero</div>";
    $("legend").innerHTML = h;
  }
  function status() {
    var objs = shownObjs(), nr = 0, ncc = 0, ncg = 0, nst = 0;
    objs.forEach(function (o) { nr += o.vis ? o.vis.length : 0; ncc += o.ccVis ? o.ccVis.length : 0; ncg += o.cgVis ? o.cgVis.length : 0; });
    if (stGroup && S.show.st) {
      stLayers.forEach(function (l) { if (rowOn(l.key, "s")) { nst += l.boxes.length + l.polys.length; } });
    }
    var f = focusNet();
    $("status").textContent = (f ? "focus " + f.name + " | " : "") + objs.length + " net" + (objs.length === 1 ? "" : "s") +
      " | " + nr.toLocaleString() + " R" + (S.show.cc ? " | " + ncc.toLocaleString() + " Cc" : "") +
      (S.show.cg ? " | " + ncg.toLocaleString() + " Cg" : "") +
      (S.show.cf ? " | " + objs.reduce(function (t, o) { return t + (o.fVis ? o.fVis.length : 0); }, 0).toLocaleString() + " faces" : "") + (stGroup ? " | " + nst.toLocaleString() + " shapes" : "") +
      (S.region && $("sum-reg").textContent !== "all" ? " | region" : "");
  }

  // ---------------------------------------------------------- picking
  var ray = new T3.Raycaster(), mouse = new T3.Vector2(), moveReq = false, lastEv = null;
  function pick(ev) {
    var r = renderer.domElement.getBoundingClientRect();
    mouse.x = ((ev.clientX - r.left) / r.width) * 2 - 1;
    mouse.y = -((ev.clientY - r.top) / r.height) * 2 + 1;
    ray.setFromCamera(mouse, camera);
    var objs = [], wpick = 0.05;
    shownObjs().forEach(function (o) {
      wpick = Math.max(wpick, 0.004 * Math.max(o.g.bb[3] - o.g.bb[0], o.g.bb[4] - o.g.bb[1]));
      if (o.elem.visible && o.elem.count) { objs.push(o.elem); }
      if (o.rl.visible) { objs.push(o.rl); }
      if (o.cl.visible) { objs.push(o.cl); }
      if (o.gp.visible) { objs.push(o.gp); }
      if (o.nodes && o.nodes.visible) { objs.push(o.nodes); }
      if (o.cn.visible) { objs.push(o.cn); }
      if (o.pins.visible && o.pins.count) { objs.push(o.pins); }
      if (o.fm.visible) { objs.push(o.fm); }
    });
    ray.params.Points.threshold = wpick;
    ray.params.Line2 = { threshold: 4 };

    if (stGroup && stGroup.visible) {
      stGroup.children.forEach(function (m) { if (m.visible) { objs.push(m); } });
    }
    var hits = ray.intersectObjects(objs, false);
    for (var i = 0; i < hits.length; i++) {
      if (regionOk(hits[i].point)) { return hits[i]; }
    }
    return null;
  }
  function regionOk(p) {
    var c = S.region;
    return !c || (p.x >= c.x[0] * S.xs && p.x <= c.x[1] * S.xs && p.y >= c.y[0] * S.ys && p.y <= c.y[1] * S.ys &&
      p.z >= c.z[0] * S.zs && p.z <= c.z[1] * S.zs);
  }
  function describe(h) {
    if (!h) { return null; }
    var u = h.object.userData, o = u.o;
    if (u.kind === "elem") { return elemInfo(o, o.vis[h.instanceId]); }
    if (u.kind === "rline") { return elemInfo(o, o.vis[h.faceIndex]); }
    if (u.kind === "cc") { return ccInfo(o, o.ccVis[h.faceIndex]); }
    if (u.kind === "cg") { return cgInfo(o, o.cgVis[h.index]); }
    if (u.kind === "face") { return faceInfo(o, o.fVis[o.faceOfTri[h.faceIndex]]); }
    if (u.kind === "pin") {
      var pe = o.pinList[h.instanceId], nd0 = o.n.nodes;
      var nm0 = (nd0._names || (nd0._names = nd0.names.split("\n")))[pe.node];
      var rws = [["net", o.n.name], ["node", nm0]];
      if (pe.drv) { var aa = arcOf(o.n, true); rws.push(["driver of", aa ? aa.trans : "power"]); }
      else if (pe.info) {
        rws.push(["sink", pe.info.name]);
        if (pe.info.T !== undefined) { rws.push(["Elmore", fmt(pe.info.T, 4) + " ps"]); rws.push(["D2M", fmt(pe.info.d2m, 4) + " ps"]); }
        rws.push(["Reff", fmt(pe.info.reff, 4) + " ohm"]);
      }
      return { title: pe.drv ? "Driver" : "Sink", rows: rws, o: o };
    }
    if (u.kind === "node") { return nodeInfo(o, o.nVis[h.index]); }
    if (u.kind === "cnode") {
      var cc = o.n.cc, ci = o.cnVis[h.index], on = cc._on || (cc._on = (cc.on || "").split("\n"));
      var la = arr(cc, "la", "i2")[ci];
      return { title: "Node of " + cc.names[arr(cc, "a", "u2")[ci]] + " (aggressor, net not shown)", o: o,
        node: { kind: "c", o: o, i: ci }, rows: [["node", on[ci]],
          ["x, y, z", fmt(arr(cc, "x2")[ci], 6) + ", " + fmt(arr(cc, "y2")[ci], 6) + ", " + fmt(arr(cc, "z2")[ci], 4)],
          ["layer", la >= 0 ? DATA.layers[la].name : "?"],
          ["coupling to", o.n.name]] };
    }
    return shapeInfo(h, u);
  }
  function nodeNames(nd) { return nd._names || (nd._names = nd.names.split("\n")); }
  function nodeInfo(o, j) {
    var nd = o.n.nodes, c = arr(nd, "cm", "i4")[j], l = arr(nd, "l", "i2")[j];
    var focus = o.i === S.focus, a = arcOf(o.n, focus), d = detOf(o.n, focus);
    var rows = [["node", nodeNames(nd)[j]], ["net", o.n.name],
      ["x, y, z", fmt(arr(nd, "x")[j], 6) + ", " + fmt(arr(nd, "y")[j], 6) + ", " + fmt(arr(nd, "z")[j], 4)],
      ["layer", l >= 0 ? DATA.layers[l].name : "?"],
      ["capacitance", fmt(arr(nd, "c")[c], 4) + " fF" + (nd.nc < nd.n ? " (with shorted nodes)" : "")]];
    if (a && a.nv) { rows.push(["cumulative delay", fmt(arr(a, "nv")[c], 4) + " ps"]); }
    if (d && d.nu) { rows.push(["cumulative Reff", fmt(arr(d, "nu")[c], 4) + " ohm (path to " + d.name + ")"]); }
    if (!a && o.n.powerres && o.n.powerres.v) { rows.push(["IR drop per A", fmt(arr(o.n.powerres, "v")[c], 4) + " ohm"]); }
    return { title: "Node", rows: rows, o: o, row: nodeRow(l), node: { kind: "n", o: o, i: j } };
  }
  function elemInfo(o, i) {
    var g = o.g, rcl = ds().rclasses, n = o.n, focus = o.i === S.focus;
    var d = detOf(n, focus), a = arcOf(n, focus), p = n.powerres;
    var rows = [["net", n.name + (focus ? " (focus)" : "")], ["resistor", g.names[i]],
      ["class", rcl[g.cls[i]] + (g.kind[i] ? " (via)" : "")], ["R", fmt(g.R[i], 4) + " ohm"]];
    if (n.elems.C) { rows.push(["capacitance here", fmt(arr(n.elems, "C")[i], 4) + " fF"]); }
    if (!g.kind[i]) {
      rows.push(["length", fmt(g.L[i], 4) + " um"]);
      if (g.L[i] > 1e-4) { rows.push(["R per length", fmt(g.R[i] / g.L[i], 4) + " ohm/um"]); }
      rows.push(["drawn width", fmt(g.w[i], 3) + " um" + (g.shape[i] >= 0 ? " (structure)" : " (default)")]);
    }
    rows.push(["from", fmt(g.x1[i], 6) + ", " + fmt(g.y1[i], 6)]);
    rows.push(["to", fmt(g.x2[i], 6) + ", " + fmt(g.y2[i], 6)]);
    if (d) {
      var cr = arr(d, "cr")[i], rr = arr(d, "rr")[i];
      rows.push(["sink", d.name + (focus ? "" : " (slowest arc)")]);
      rows.push(["delay contribution", fmt(cr, 4) + " ps (" + pct(cr / d.T) + ")"]);
      rows.push(["Reff contribution", fmt(rr, 4) + " ohm (" + pct(rr / d.reff) + ")"]);
      rows.push(["current share", pct(arr(d, "cur")[i])]);
      rows.push(["dT/dR", fmt(cr / g.R[i], 4) + " ps/ohm"]);
      if (d.cc) { var cc = arr(d, "cc")[i]; rows.push(["capacitance delay here", fmt(cc, 4) + " ps (" + pct(cc / d.T) + ")"]); }
    }
    if (a) { rows.push(["max share (all sinks)", pct(arr(a, "env")[i])]); }
    if (a && a.vlo) {
      rows.push(["cumulative delay", fmt(arr(a, "vlo")[i], 4) + " -> " + fmt(arr(a, "vhi")[i], 4) + " ps"]);
      rows.push(["delta delay", fmt(arr(a, "dv")[i], 4) + " ps"]);
    }
    if (d && d.ulo) {
      rows.push(["cumulative Reff", fmt(arr(d, "ulo")[i], 4) + " -> " + fmt(arr(d, "uhi")[i], 4) + " ohm"]);
      rows.push(["delta Reff", fmt(arr(d, "du")[i], 4) + " ohm per A"]);
    }
    if (!a && p && p.ok) { rows.push(["IR share", pct(arr(p, "ir_share")[i])]); rows.push(["current per 1 A", fmt(arr(p, "ir_cur")[i], 4)]); }
    if (g.neck[i]) {
      (n.necks || []).forEach(function (k) {
        if (k.view === i) { rows.push(["candidate", k.kind + (k.ratio ? " (x" + fmt(k.ratio, 3) + " of layer median)" : "")]); }
      });
    }
    return { title: "Resistor", rows: rows, o: o, row: ds()._clsRow[g.cls[i]] };
  }
  function ccInfo(o, i) {
    var cc = o.n.cc, d = detOf(o.n, o.i === S.focus), lv = arr(cc, "lv", "i2")[i], la = arr(cc, "la", "i2")[i];
    var vn = cc._vn || (cc._vn = (cc.vn || "").split("\n")), on = cc._on || (cc._on = (cc.on || "").split("\n"));
    var el = cc._el || (cc._el = (cc.el || "").split("\n")), cnt = cc.cnt ? arr(cc, "cnt", "i4")[i] : 1;
    var rows = [["capacitor", (el[i] || "?") + (cnt > 1 ? " (+" + (cnt - 1) + " more between the same nodes)" : "")],
      ["node 1 (" + o.n.name + ")", (vn[i] || "?") + " at " + fmt(arr(cc, "x1")[i], 6) + ", " + fmt(arr(cc, "y1")[i], 6) +
        " on " + (lv >= 0 ? DATA.layers[lv].name : "?")],
      ["node 2 (" + cc.names[arr(cc, "a", "u2")[i]] + (arr(cc, "pw", "u1")[i] ? ", power" : "") + ")",
        (on[i] || "?") + " at " + fmt(arr(cc, "x2")[i], 6) + ", " + fmt(arr(cc, "y2")[i], 6) +
        " on " + (la >= 0 ? DATA.layers[la].name : "?")],
      ["capacitance", fmt(arr(cc, "c")[i], 4) + " fF"]];
    if (d && d.ccw) { var w = arr(d, "ccw")[i]; rows.push(["delay cost", fmt(w, 4) + " ps (" + pct(w / d.T) + " of " + d.name + ")"]); }
    var an = cc.names[arr(cc, "a", "u2")[i]], pw = -1;
    nets3d().forEach(function (q, k) { if (q.name === an) { pw = k; } });
    return { title: "Coupling capacitance", rows: rows, o: o, row: lv >= 0 ? ds()._layRow[lv] : null, pairWith: pw };
  }
  function faceInfo(o, i) {
    var F = o.n.faces, st = DATA.structure, sid = arr(F, "s", "i4")[i], f = arr(F, "f", "u1")[i];
    var l = sid < st.nbox ? arr(st, "l", "u2")[sid] : st.polys[sid - st.nbox].l;
    var fname = sid < st.nbox ? ["-x side", "+x side", "-y side", "+y side", "bottom", "top"][f] :
      (f === 0 ? "bottom" : f === 1 ? "top" : "side " + (f - 2));
    var side = arr(F, "side", "u1")[i], d = detOf(o.n, o.i === S.focus);
    var rows = [["net", o.n.name], ["face", st.layers[l].name + " " + fname],
      ["side", side ? "aggressor shape (coupling enters here)" : "own shape (coupling leaves here)"],
      ["coupling to", F.a ? F.anames[arr(F, "a", "u2")[i]] : "-"],
      ["capacitance", fmt(arr(F, "c")[i], 4) + " fF, " + arr(F, "cnt", "i4")[i] + " capacitors"]];
    if (d && d.fd) { var w = arr(d, "fd")[i]; rows.push(["delay cost", fmt(w, 4) + " ps (" + pct(w / d.T) + " of " + d.name + ")"]); }
    if (o.fTotal) { rows.push(["shown faces", pct(o.fShown / o.fTotal) + " of the selected total"]); }
    return { title: "Coupling on a structure face", rows: rows, o: o, row: rowKey(st.layers[l].name) };
  }
  function cgInfo(o, j) {
    var d = detOf(o.n, o.i === S.focus), g = o.g;
    var rows = [["net", o.n.name], ["wire", g.names[j]], ["ground capacitance", fmt(arr(o.n.elems, "Cg")[j], 4) + " fF"]];
    if (d && d.cgd) { var w = arr(d, "cgd")[j]; rows.push(["delay cost", fmt(w, 4) + " ps (" + pct(w / d.T) + ")"]); }
    return { title: "Ground capacitance", rows: rows, o: o, row: ds()._clsRow[g.cls[j]] };
  }
  function shapeInfo(h, u) {
    var st = DATA.structure, lay = st.layers[u.layer], sid;
    if (u.kind === "box") { sid = stLayers[u.layer].boxes[h.instanceId]; }
    else {
      var vi = h.face ? h.face.a : 0;
      for (var q = 0; q < u.ranges.length; q++) {
        if (vi >= u.ranges[q][0] && vi < u.ranges[q][0] + u.ranges[q][1]) { sid = st.nbox + u.ids[q]; break; }
      }
    }
    var rows = [["layer", lay.name + " (id " + lay.id + ")"]];
    if (u.kind === "box") {
      var b = sid, x1 = arr(st, "x1"), x2 = arr(st, "x2"), y1 = arr(st, "y1"), y2 = arr(st, "y2");
      rows.push(["x", fmt(x1[b], 6) + " .. " + fmt(x2[b], 6)]);
      rows.push(["y", fmt(y1[b], 6) + " .. " + fmt(y2[b], 6)]);
      rows.push(["z", fmt(arr(st, "z1")[b], 4) + " .. " + fmt(arr(st, "z2")[b], 4)]);
      rows.push(["width", fmt(Math.min(x2[b] - x1[b], y2[b] - y1[b]), 4) + " um"]);
    }
    shownObjs().forEach(function (o) {
      var cnt = 0, sum = 0;
      for (var k = 0; k < o.vis.length; k++) { if (o.g.shape[o.vis[k]] === sid) { cnt++; sum += o.val.v[o.vis[k]]; } }
      if (cnt) { rows.push([o.n.name, cnt + " resistor" + (cnt > 1 ? "s" : "") + (o.colour ? ", " + fmt(sum, 4) + " " + o.val.unit : "")]); }
    });
    return { title: "Structure shape", rows: rows, row: rowKey(lay.name) };
  }
  function table(info) {
    return "<b>" + esc(info.title) + "</b><table>" + info.rows.map(function (r) {
      return "<tr><td>" + esc(r[0]) + "</td><td>" + esc(r[1]) + "</td></tr>";
    }).join("") + "</table>";
  }
  function onMove(ev) {
    lastEv = ev;
    if (moveReq) { return; }
    moveReq = true;
    requestAnimationFrame(function () {
      moveReq = false;
      var info = describe(pick(lastEv)), tip = $("hover");
      if (!info) { tip.style.display = "none"; return; }
      tip.innerHTML = table({ title: info.title, rows: info.rows.slice(0, 8) });
      var r = $("view-wrap").getBoundingClientRect();
      var x = lastEv.clientX - r.left + 14, y = lastEv.clientY - r.top + 14;
      tip.style.display = "block";
      if (x + tip.offsetWidth > r.width) { x = lastEv.clientX - r.left - tip.offsetWidth - 14; }
      if (y + tip.offsetHeight > r.height) { y = lastEv.clientY - r.top - tip.offsetHeight - 14; }
      tip.style.left = x + "px";
      tip.style.top = y + "px";
    });
  }
  function onClick(ev) {
    var h = pick(ev), info = describe(h), el = $("info");
    if (!info) { el.style.display = "none"; return; }
    if (info.node && S.lab !== "off" && S.labWhich === "picked") {
      var key = info.o.n.name + "|" + info.node.kind + "|" + info.node.i;
      if (S.labPicked[key]) { delete S.labPicked[key]; } else { S.labPicked[key] = info.node; }
      collectLabels(); render();
    }
    S.pickPoint = { x: h.point.x / S.xs, y: h.point.y / S.ys, z: h.point.z / S.zs };
    var b = "<div class=\"btns\">";
    if (info.o && info.o.i !== S.focus) { b += "<button id=\"i-focus\">focus this net</button>"; }
    b += "<button id=\"i-region\">region around here (r " + fmt(+$("reg-r").value, 3) + ")</button>";
    if (info.row) { b += "<button id=\"i-solo\">only this layer</button>"; }
    if (info.pairWith !== undefined && info.pairWith >= 0) { b += "<button id=\"i-pair\">only this pair of nets</button>"; }
    b += "<button id=\"i-close\">close</button></div>";
    el.innerHTML = table(info) + b;
    el.style.display = "block";
    $("i-close").addEventListener("click", function () { el.style.display = "none"; });
    $("i-region").addEventListener("click", function () { regionAround(S.pickPoint, +$("reg-r").value); });
    if ($("i-focus")) { $("i-focus").addEventListener("click", function () { setFocus(info.o.i, true); el.style.display = "none"; }); }
    if ($("i-solo")) { $("i-solo").addEventListener("click", function () { soloRow(info.row); }); }
    if ($("i-pair")) {
      $("i-pair").addEventListener("click", function () {
        $("pair-a").value = info.o.i; $("pair-b").value = info.pairWith;
        setPair(info.o.i, info.pairWith); el.style.display = "none";
      });
    }
  }

  // ---------------------------------------------------------- startup
  function startDataset() {
    if (!nets3d().length) {
      $("msg").textContent = "No net of this dataset is in the 3D view (no coordinates, or not selected).";
      return;
    }
    $("msg").textContent = "";
    S.shown = {}; S.shown[S.focus] = true;
    fillFocusList(); fillArcs(); fillSinks(); fillMetrics(); fillPair();
    buildRows(); renderLayerTable(); renderChips();
    EXT = extent();
    S.region = null;
    setRegion(null, false);
    structureVisibility();
    renderNetList();
    rebuildAll();
    fitView("iso");
  }

  // ======================================================================
  // charts (plotly)
  // ======================================================================
  function baseLayout(extra) {
    var l = {
      paper_bgcolor: cssv("--surface-1"), plot_bgcolor: cssv("--surface-1"),
      font: { family: "system-ui, -apple-system, Segoe UI, sans-serif", size: 12,
        color: cssv("--text-primary") },
      margin: { l: 110, r: 16, t: 8, b: 40 },
      xaxis: { gridcolor: cssv("--grid"), linecolor: cssv("--axis"),
        zerolinecolor: cssv("--axis"), tickfont: { color: cssv("--text-secondary") },
        automargin: true },
      yaxis: { gridcolor: cssv("--grid"), linecolor: cssv("--axis"),
        zerolinecolor: cssv("--axis"), tickfont: { color: cssv("--text-secondary") },
        automargin: true },
      hoverlabel: { bgcolor: cssv("--surface-1"), bordercolor: cssv("--axis"),
        font: { color: cssv("--text-primary") } },
      bargap: 0.35, showlegend: false
    };
    Object.keys(extra || {}).forEach(function (k) {
      if (typeof extra[k] === "object" && l[k] && !Array.isArray(extra[k])) {
        Object.keys(extra[k]).forEach(function (q) { l[k][q] = extra[k][q]; });
      } else { l[k] = extra[k]; }
    });
    return l;
  }
  var PCFG = { displaylogo: false, responsive: true,
    modeBarButtonsToRemove: ["lasso2d", "select2d"] };
  function card(id, title, sub, cls) {
    return "<div class=\"card\"><div class=\"ctitle\">" + esc(title) + "</div>" +
      (sub ? "<div class=\"csub\">" + esc(sub) + "</div>" : "") +
      "<div id=\"" + id + "\" class=\"" + (cls || "plot") + "\"></div></div>";
  }
  function hbar(id, labels, vals, unit, hover, colors) {
    var n = labels.length;
    var h = Math.max(160, 26 * n + 60);
    $(id).style.height = h + "px";
    Plotly.newPlot(id, [{
      type: "bar", orientation: "h", y: labels.slice().reverse(),
      x: vals.slice().reverse(),
      marker: { color: colors ? colors.slice().reverse() : cssv("--series-1") },
      hovertext: hover ? hover.slice().reverse() : null,
      hoverinfo: hover ? "text" : "x+y"
    }], baseLayout({ xaxis: { title: { text: unit } } }), PCFG);
  }
  function hbar2(id, labels, vals, unit, hover, series, names) {
    var n = labels.length;
    $(id).style.height = Math.max(180, 26 * n + 90) + "px";
    var cols = [cssv("--series-1"), cssv("--series-2")];
    var traces = names.map(function (nm, si) {
      var y = [], x = [], t = [];
      for (var i = 0; i < n; i++) {
        if (series[i] === si) { y.push(labels[i]); x.push(vals[i]); t.push(hover[i]); }
      }
      return { type: "bar", orientation: "h", name: nm, y: y, x: x,
        marker: { color: cols[si] }, hovertext: t, hoverinfo: "text" };
    });
    Plotly.newPlot(id, traces, baseLayout({
      showlegend: true, barmode: "overlay",
      legend: { orientation: "h", x: 0, y: 1, yanchor: "bottom", font: { color: cssv("--text-secondary") } },
      margin: { l: 110, r: 16, t: 34, b: 40 },
      xaxis: { title: { text: unit } },
      yaxis: { categoryorder: "array", categoryarray: labels.slice().reverse() } }), PCFG);
  }
  function heat(id, rows, cols, z, unit, diverging) {
    var h = Math.max(200, 28 * rows.length + 90);
    $(id).style.height = h + "px";
    var tr = { type: "heatmap", x: cols, y: rows, z: z, hoverongaps: false,
      colorscale: diverging ? (isDark() ? DIVERGING_DARK : DIVERGING) : seqScale(),
      colorbar: { title: { text: unit }, thickness: 10, outlinewidth: 0 },
      xgap: 2, ygap: 2,
      hovertemplate: "%{y} / %{x}: %{z:.4g} " + unit + "<extra></extra>" };
    if (diverging) {
      var m = 0;
      z.forEach(function (r) { r.forEach(function (v) { if (v !== null) { m = Math.max(m, Math.abs(v)); } }); });
      tr.zmin = -m || -1; tr.zmax = m || 1;
    }
    Plotly.newPlot(id, [tr], baseLayout({ margin: { l: 80, r: 16, t: 8, b: 60 } }), PCFG);
  }
  function tbl(header, rows, opts) {
    opts = opts || {};
    var h = "<table class=\"t\"><thead><tr>" + header.map(function (c, i) {
      return "<th class=\"" + (i < (opts.left || 1) ? "l" : "") + "\" data-i=\"" + i + "\">" + esc(c) + "</th>";
    }).join("") + "</tr></thead><tbody>";
    rows.forEach(function (r, j) {
      h += "<tr" + (opts.click ? " class=\"click\" data-r=\"" + j + "\"" : "") + ">" + r.map(function (c, i) {
        return "<td class=\"" + (i < (opts.left || 1) ? "l" : "") + "\">" + (c === null || c === undefined ? "" : esc(c)) + "</td>";
      }).join("") + "</tr>";
    });
    return h + "</tbody></table>";
  }

  // ---------------------------------------------------------- net report
  var R = { ds: 0, net: 0, arc: 0, det: 0, init: false };
  function repNets() { return DATA.datasets[R.ds].nets; }
  function initReport() {
    fillDs($("r-ds"));
    $("r-ds").addEventListener("change", function () { R.ds = +this.value; fillRepNets(); renderReport(); });
    $("r-net").addEventListener("change", function () { R.net = +this.value; fillRepArcs(); renderReport(); });
    $("r-arc").addEventListener("change", function () { R.arc = +this.value; fillRepSinks(); renderReport(); });
    $("r-sink").addEventListener("change", function () { R.det = +this.value; renderReport(); });
    fillRepNets();
    R.init = true;
  }
  function fillRepNets() {
    var nets = repNets().map(function (n, i) { return [i, n]; });
    nets.sort(function (a, b) {
      var ta = a[1].metrics && a[1].metrics.T_ps || 0, tb = b[1].metrics && b[1].metrics.T_ps || 0;
      return tb - ta || (a[1].name < b[1].name ? -1 : 1);
    });
    opt($("r-net"), nets.map(function (x) {
      var n = x[1];
      return [x[0], n.name + (n.power ? "  [power]" : (n.metrics && n.metrics.T_ps !== undefined ? "  [" + fmt(n.metrics.T_ps, 3) + " ps]" : ""))];
    }));
    R.net = nets.length ? nets[0][0] : 0;
    $("r-net").value = R.net;
    fillRepArcs();
  }
  function fillRepArcs() {
    var n = repNets()[R.net];
    if (!n) { opt($("r-arc"), []); return; }
    var items = arcList(n);
    opt($("r-arc"), items);
    R.arc = items.length ? +items[0][0] : 0;
    fillRepSinks();
  }
  function fillRepSinks() {
    var n = repNets()[R.net];
    var a = n && R.arc >= 0 ? (n.arcs || [])[R.arc] : null;
    opt($("r-sink"), a ? a.details.map(function (d, i) { return [i, d.name + "  (" + fmt(d.T, 3) + " ps)"]; }) : [[0, "-"]]);
    R.det = 0;
  }
  function openReport(dsi, name) {
    var nets = DATA.datasets[dsi].nets;
    for (var i = 0; i < nets.length; i++) {
      if (nets[i].name === name) {
        if (!R.init) { initReport(); }
        R.ds = dsi; $("r-ds").value = dsi; fillRepNets();
        R.net = i; $("r-net").value = i; fillRepArcs();
        showTab("trep");
        return true;
      }
    }
    return false;
  }
  function tile(v, k) {
    return "<div class=\"tile\"><div class=\"v\">" + esc(v) + "</div><div class=\"k\">" + esc(k) + "</div></div>";
  }
  function renderReport() {
    if (!R.init) { initReport(); }
    var n = repNets()[R.net], body = $("r-body");
    if (!n) { body.innerHTML = "<p class=\"note\">No nets.</p>"; $("r-tiles").innerHTML = ""; return; }
    if (R.arc < 0 || !(n.arcs && n.arcs.length)) { renderPowerReport(n); return; }
    var a = n.arcs[R.arc], d = a.details[R.det] || a.details[0];
    var m = n.metrics || {}, cp = n.caps;
    var ctot = (cp.cg || 0) + (cp.cc || 0) + (cp.cc_pwr || 0);
    var t = "";
    t += tile(d ? fmt(d.T, 4) + " ps" : "-", "Elmore to " + (d ? d.name : "-"));
    var ws = a.sinks[a.worst];
    if (ws) { t += tile(fmt(ws.d2m, 4) + " ps", "D2M (worst sink)"); }
    t += tile(d ? fmt(d.reff, 4) + " ohm" : "-", "Reff driver -> sink");
    t += tile(fmt(ctot, 4) + " fF", "Ctot (gnd " + fmt(cp.cg, 3) + ", coupling " + fmt((cp.cc || 0) + (cp.cc_pwr || 0), 3) + ")");
    if (a.load) { t += tile(fmt(a.load, 4) + " ps", "driver load term R_drv*Ctot"); }
    t += tile(String(a.nsinks), "sinks");
    t += tile(String((n.necks || []).length), "neck / single-via candidates");
    if (m.coupling_delay_share !== undefined && m.coupling_delay_share !== null) {
      t += tile(pct(m.coupling_delay_share), "delay from signal coupling");
    }
    $("r-tiles").innerHTML = t;
    var h = "";
    h += "<div class=\"card\"><div class=\"ctitle\">Design hints (" + esc(a.trans) + ", sink " + esc(d ? d.name : "-") + ")</div><div id=\"r-hints\"></div></div>";
    h += "<div class=\"grid2\">";
    h += card("r-cls", "Where the delay builds up", "Delay contribution per resistor class (ps); the bars add up to the Elmore delay. A big bar: widen that layer or add vias there.");
    h += card("r-reff", "Effective resistance by class", "Contribution to Reff driver -> sink (ohm); adds up to Reff.");
    h += card("r-capd", "Which capacitance costs delay", "Capacitance x upstream resistance (ps) by own layer / other layer; adds up to the Elmore delay.");
    h += card("r-capt", "Capacitance by layer pair", "Total capacitance (fF) by own layer / other layer or GND.");
    h += card("r-aggr", "Aggressor nets: delay cost", "Delay from the coupling to each neighbour net (ps); the C value is in the tooltip. Spacing or shielding targets.");
    h += card("r-proc", "Process sensitivity", "Delay change at +sigma of each layer's R or C (%); R uses the exact recomputation when available.");
    h += card("r-top", "Top resistors", "Share of the delay per resistor (largest first); the tooltip gives the running total.");
    h += "</div><div class=\"grid2\">";
    h += card("r-pv", "Cumulative delay along the main current path", "Elmore delay at each point of the path driver -> sink (ps) against the wire length from the driver; vertical steps are vias / contacts.");
    h += card("r-pu", "Cumulative resistance along the main current path", "Resistance driver -> point for a current into the sink (ohm); reaches Reff at the sink.");
    h += "</div>";
    h += "<div class=\"card\"><div class=\"ctitle\">Neck / single-via candidates</div><div class=\"csub\">Wires with R per length >= neck_factor x layer median, vias with R >= neck_factor x class median or carrying the whole sink current; only when they hold a noticeable share of the delay or Reff.</div><div id=\"r-necks\" class=\"tblwrap\"></div></div>";
    h += "<div class=\"card\"><div class=\"ctitle\">Sinks</div><div id=\"r-sinks\" class=\"tblwrap\"></div></div>";
    body.innerHTML = h;
    $("r-hints").innerHTML = hints(n, a, d);
    if (!d) { return; }
    var cls = d.cls.slice().sort(function (p, q) { return q[2] - p[2]; });
    hbar("r-cls", cls.map(function (c) { return c[0]; }), cls.map(function (c) { return c[2]; }), "ps",
      cls.map(function (c) { return c[0] + ": " + fmt(c[2], 4) + " ps (" + pct(c[2] / d.T) + ")"; }));
    var clr = d.cls.slice().sort(function (p, q) { return q[3] - p[3]; });
    hbar("r-reff", clr.map(function (c) { return c[0]; }), clr.map(function (c) { return c[3]; }), "ohm",
      clr.map(function (c) { return c[0] + ": " + fmt(c[3], 4) + " ohm (" + pct(c[3] / d.reff) + ")"; }));
    capHeat("r-capd", d.capm, "ps");
    capHeat("r-capt", n.capm, "fF");
    var ag = d.aggr.slice().sort(function (p, q) { return q[3] - p[3]; }).slice(0, 15);
    hbar2("r-aggr", ag.map(function (x) { return x[0]; }), ag.map(function (x) { return x[3]; }), "ps",
      ag.map(function (x) { return x[0] + ": " + fmt(x[3], 4) + " ps, C " + fmt(x[2], 4) + " fF" + (x[1] ? ", power net" : ", signal net"); }),
      ag.map(function (x) { return x[1] ? 1 : 0; }), ["signal net", "power net"]);
    var pr = (a.process || []).slice(0, 16);
    hbar2("r-proc", pr.map(function (r) { return r.knob + " " + r.what; }),
      pr.map(function (r) { return r.dT_exact_pct !== null && r.dT_exact_pct !== undefined ? r.dT_exact_pct : r.dT_lin_pct; }), "% delay change",
      pr.map(function (r) { return r.knob + " " + r.what + " +" + fmt(100 * r.sigma, 3) + "%: linear " + fmt(r.dT_lin_pct, 3) + "%, exact " + fmt(r.dT_exact_pct, 3) + "%, elasticity " + fmt(r.elasticity, 3); }),
      pr.map(function (r) { return r.what === "R" ? 0 : 1; }), ["resistance", "capacitance"]);
    var cum = 0, tp = d.top.slice(0, 25);
    hbar("r-top", tp.map(function (x, i) { return (i + 1) + ". " + x[0]; }), tp.map(function (x) { return 100 * x[2] / d.T; }), "% of delay",
      tp.map(function (x) { cum += x[2] / d.T; return x[0] + " (" + x[1] + "): " + fmt(x[2], 4) + " ps, " + pct(x[2] / d.T) + ", running " + pct(cum) + ", current " + pct(x[4]); }));
    pathCharts(d);
    $("r-necks").innerHTML = tbl(["element", "class", "kind", "R ohm", "len um", "x median", "width um", "delay", "Reff", "current", "x", "y"],
      (n.necks || []).map(function (k) {
        return [k.name, k["class"], k.kind, fmt(k.R, 4), fmt(k.length, 3), fmt(k.ratio, 3), fmt(k.width, 3),
          pct(k.delay_share), pct(k.reff_share), pct(k.current_share), fmt(k.x1, 6), fmt(k.y1, 6)];
      }), { left: 3 });
    $("r-sinks").innerHTML = tbl(["sink", "Elmore ps", "D2M ps", "Reff ohm", ""],
      a.sinks.slice(0, 500).map(function (s) { return [s.name, fmt(s.T, 4), fmt(s.d2m, 4), fmt(s.reff, 4), s.open ? "OPEN" : ""]; }));
  }
  function pathCharts(d) {
    var p = d.path;
    if (!p) {
      ["r-pv", "r-pu"].forEach(function (id) { $(id).innerHTML = "<p class=\"note\">no path (sink at the driver)</p>"; });
      return;
    }
    var rcl = DATA.datasets[R.ds].rclasses, rvia = DATA.datasets[R.ds].rvia;
    var txt = p.L.map(function (_, k) {
      return k === 0 ? "driver" : p.e[k - 1] + " (" + rcl[p.c[k - 1]] + ")";
    });
    [["r-pv", p.v, "ps", "delay"], ["r-pu", p.u, "ohm", "resistance"]].forEach(function (q) {
      var vx = [], vy = [], vt = [];
      for (var k = 1; k < p.L.length; k++) {
        if (rvia[p.c[k - 1]]) { vx.push(p.L[k]); vy.push(q[1][k]); vt.push(txt[k]); }
      }
      var tr = [{ type: "scatter", mode: "lines", name: "path", x: p.L, y: q[1],
        line: { color: cssv("--series-1"), width: 2 },
        text: txt, hovertemplate: "%{text}<br>%{x:.4g} um, %{y:.4g} " + q[2] + "<extra></extra>" },
      { type: "scatter", mode: "markers", name: "via / contact", x: vx, y: vy, text: vt,
        marker: { color: cssv("--series-2"), size: 8, line: { color: cssv("--surface-1"), width: 2 } },
        hovertemplate: "%{text}<br>%{x:.4g} um, %{y:.4g} " + q[2] + "<extra></extra>" }];
      Plotly.newPlot(q[0], tr, baseLayout({ showlegend: true, margin: { l: 70, r: 16, t: 30, b: 50 },
        legend: { orientation: "h", x: 0, y: 1, yanchor: "bottom", font: { color: cssv("--text-secondary") } },
        xaxis: { title: { text: "wire length from the driver (um)" } },
        yaxis: { title: { text: "cumulative " + q[3] + " (" + q[2] + ")" }, rangemode: "tozero" } }), PCFG);
    });
  }
  function capHeat(id, capm, unit) {
    var rows = [], cols = [];
    capm.forEach(function (c) {
      if (rows.indexOf(c[0]) < 0) { rows.push(c[0]); }
      if (cols.indexOf(c[1]) < 0) { cols.push(c[1]); }
    });
    function zi(nm) { return layerIndex[nm] === undefined ? 999 : layerIndex[nm]; }
    rows.sort(function (a, b) { return zi(a) - zi(b); });
    cols.sort(function (a, b) { return (a === "GND" ? -1 : zi(a)) - (b === "GND" ? -1 : zi(b)); });
    var z = rows.map(function () { return cols.map(function () { return null; }); });
    capm.forEach(function (c) {
      var r = rows.indexOf(c[0]), q = cols.indexOf(c[1]);
      z[r][q] = (z[r][q] || 0) + c[3];
    });
    if (!rows.length) { $(id).innerHTML = "<p class=\"note\">no capacitance</p>"; return; }
    heat(id, rows, cols, z, unit, false);
  }
  function hints(n, a, d) {
    var out = [];
    if (!d) { return "<p class=\"note\">no decomposition</p>"; }
    var T = d.T;
    var cls = d.cls.slice().sort(function (p, q) { return q[2] - p[2]; });
    if (cls.length) {
      var c0 = cls[0];
      out.push("Largest resistive part: <b>" + esc(c0[0]) + "</b> with " + pct(c0[2] / T) + " of the delay" +
        (c0[1] ? " - a via class: add cuts / use a via array there." : " - widen it, add a parallel strap or move this part to a lower-resistance layer."));
    }
    var cs = d.csplit || [0, 0, 0];
    if (T > 0) {
      out.push("Capacitance cost: ground " + pct(cs[0] / T) + ", signal coupling " + pct(cs[1] / T) +
        " (counted with Miller factor " + DATA.meta.miller_factor + "), power coupling " + pct(cs[2] / T) + ".");
    }
    var ag = d.aggr.filter(function (x) { return !x[1]; }).sort(function (p, q) { return q[3] - p[3]; });
    if (ag.length && ag[0][3] / T > 0.05) {
      out.push("Strongest signal aggressor: <b>" + esc(ag[0][0]) + "</b> (" + pct(ag[0][3] / T) + " of the delay, " + fmt(ag[0][2], 3) +
        " fF) - more spacing or a shield to a power net reduces delay and noise; with opposite switching it counts up to twice.");
    }
    var nk = n.necks || [];
    if (nk.length) {
      out.push("Neck / single-via candidates: " + nk.slice(0, 3).map(function (k) {
        return "<b>" + esc(k.name) + "</b> (" + esc(k["class"]) + ", " + esc(k.kind) + ", " + pct(Math.max(k.delay_share, k.reff_share)) + ")";
      }).join(", ") + ".");
    }
    var pr = a.process || [];
    if (pr.length) {
      var p0 = pr[0];
      out.push("Most process-sensitive: <b>" + esc(p0.knob) + " " + p0.what + "</b>, " + fmt(p0.dT_lin_pct, 3) +
        "% delay at +" + fmt(100 * p0.sigma, 3) + "%.");
    }
    if (DATA.meta.driver_res > 0 && a.load) {
      var wire = T, load = a.load;
      out.push(load > wire ? "Driver-dominated (R_drv*Ctot " + fmt(load, 3) + " ps > wire " + fmt(wire, 3) + " ps): reduce Ctot or upsize the driver." :
        "Wire-dominated (wire " + fmt(wire, 3) + " ps > R_drv*Ctot " + fmt(load, 3) + " ps): upsizing the driver helps little; fix the wire.");
    }
    return "<ul>" + out.map(function (s) { return "<li>" + s + "</li>"; }).join("") + "</ul>";
  }
  function renderPowerReport(n) {
    var p = n.powerres || {}, body = $("r-body");
    $("r-tiles").innerHTML = p.ok ? tile(String(p.npins), "device pins") +
      tile(fmt(p.pins && p.pins.length ? p.pins[0].reff : null, 4) + " ohm", "max Reff (" + (p.worst || "-") + ")") : tile("-", "no port or no pins");
    if (!p.ok) { body.innerHTML = "<p class=\"note\">Power net without port or device pins: nothing to analyze.</p>"; return; }
    var h = "<div class=\"grid2\">";
    h += card("r-ir", "IR dissipation by class", "Share of R*I^2 with equal currents into all pins; where the voltage drop builds up.");
    h += card("r-pr", "Reff to the worst pin by class", "Contribution to the port -> worst pin effective resistance (ohm).");
    h += "</div><div class=\"card\"><div class=\"ctitle\">Pins (largest Reff first)</div><div id=\"r-pins\" class=\"tblwrap\"></div></div>";
    body.innerHTML = h;
    var ci = (p.cls_ir || []).slice().sort(function (a, b) { return b[1] - a[1]; });
    hbar("r-ir", ci.map(function (c) { return c[0]; }), ci.map(function (c) { return 100 * c[1]; }), "% of IR dissipation");
    var cr = (p.cls_reff || []).slice().sort(function (a, b) { return b[1] - a[1]; });
    hbar("r-pr", cr.map(function (c) { return c[0]; }), cr.map(function (c) { return c[1]; }), "ohm");
    $("r-pins").innerHTML = tbl(["pin", "Reff ohm", "IR drop per A (ohm)"], (p.pins || []).slice(0, 1000).map(function (s) {
      return [s.name, fmt(s.reff, 4), fmt(s.v, 4)];
    }));
  }

  // ---------------------------------------------------------- coupling
  var CDIMS = [["vn", "victim net"], ["vl", "victim layer"], ["an", "aggressor net"],
    ["al", "aggressor layer"], ["at", "aggressor type"]];
  var C = { init: false };
  function initCoupling() {
    fillDs($("c-ds"));
    opt($("c-rows"), CDIMS, "vn");
    opt($("c-cols"), CDIMS, "an");
    ["c-ds", "c-rows", "c-cols", "c-val", "c-norm", "c-gnd", "c-max"].forEach(function (id) {
      $(id).addEventListener("change", renderCoupling);
    });
    $("c-q").addEventListener("input", renderCoupling);
    $("c-qa").addEventListener("input", renderCoupling);
    C.init = true;
  }
  function renderCoupling() {
    if (!C.init) { initCoupling(); }
    var T = DATA.datasets[+$("c-ds").value].coupling;
    if (!T || !T.c.length) { $("c-plot").innerHTML = "<p class=\"note\">no coupling data</p>"; return; }
    var rd = $("c-rows").value, cd = $("c-cols").value, vk = $("c-val").value, nm = $("c-norm").value;
    var gnd = $("c-gnd").checked, mx = Math.max(2, +$("c-max").value || 25), rx = null;
    try { rx = $("c-q").value ? new RegExp($("c-q").value, "i") : null; } catch (e) { rx = null; }
    var rxa = null;
    try { rxa = $("c-qa").value ? new RegExp($("c-qa").value, "i") : null; } catch (e) { rxa = null; }
    var gi = T.names.indexOf("GND");
    function label(dim, k) {
      if (dim === "vn") { return T.names[T.vn[k]]; }
      if (dim === "an") { return T.names[T.an[k]]; }
      if (dim === "vl") { return T.vl[k] >= 0 ? T.layers[T.vl[k]] : "?"; }
      if (dim === "al") { return T.an[k] === gi ? "GND" : (T.al[k] >= 0 ? T.layers[T.al[k]] : "?"); }
      return T.an[k] === gi ? "ground" : (T.power[T.an[k]] ? "power" : "signal");
    }
    var cells = {}, rowTot = {}, colTot = {}, all = 0, recs = [], vicTot = {};
    for (var k = 0; k < T.c.length; k++) {
      if (!gnd && T.an[k] === gi) { continue; }
      if (rx && !rx.test(T.names[T.vn[k]])) { continue; }
      if (rxa && !rxa.test(T.names[T.an[k]])) { continue; }
      var val = vk === "d" ? (T.d[k] || 0) : (T.c[k] || 0);
      if (!(val > 0)) { continue; }
      var r = label(rd, k), c = label(cd, k);
      cells[r] = cells[r] || {};
      cells[r][c] = (cells[r][c] || 0) + val;
      rowTot[r] = (rowTot[r] || 0) + val;
      colTot[c] = (colTot[c] || 0) + val;
      all += val;
      vicTot[T.vn[k]] = (vicTot[T.vn[k]] || 0) + val;
      recs.push(k);
    }
    function order(tot, dim) {
      var keys = Object.keys(tot);
      if (dim === "vl" || dim === "al") {
        keys.sort(function (a, b) {
          var za = a === "GND" ? -1 : (layerIndex[a] === undefined ? 999 : layerIndex[a]);
          var zb = b === "GND" ? -1 : (layerIndex[b] === undefined ? 999 : layerIndex[b]);
          return zb - za;
        });
        return { keys: keys, other: false };
      }
      keys.sort(function (a, b) { return tot[b] - tot[a]; });
      return { keys: keys.slice(0, mx - (keys.length > mx ? 1 : 0)), other: keys.length > mx };
    }
    var ro = order(rowTot, rd), co = order(colTot, cd);
    var rows = ro.keys.concat(ro.other ? ["other"] : []), cols = co.keys.concat(co.other ? ["other"] : []);
    var rset = {}, cset = {};
    ro.keys.forEach(function (x) { rset[x] = 1; });
    co.keys.forEach(function (x) { cset[x] = 1; });
    var M = rows.map(function () { return cols.map(function () { return 0; }); });
    Object.keys(cells).forEach(function (r) {
      var ri = rset[r] ? rows.indexOf(r) : rows.length - 1;
      Object.keys(cells[r]).forEach(function (c) {
        var ci = cset[c] ? cols.indexOf(c) : cols.length - 1;
        M[ri][ci] += cells[r][c];
      });
    });
    var rs = M.map(function (row) { return row.reduce(function (a, b) { return a + b; }, 0); });
    var cs = cols.map(function (_, j) { return M.reduce(function (a, row) { return a + row[j]; }, 0); });
    var unit = vk === "d" ? "ps" : "fF";
    var Z = M.map(function (row, i) {
      return row.map(function (v, j) {
        if (!(v > 0)) { return null; }
        if (nm === "row") { return 100 * v / rs[i]; }
        if (nm === "col") { return 100 * v / cs[j]; }
        if (nm === "all") { return 100 * v / all; }
        return v;
      });
    });
    var H = M.map(function (row, i) {
      return row.map(function (v, j) {
        return rows[i] + " / " + cols[j] + ": " + fmt(v, 4) + " " + unit +
          " (" + pct(v / rs[i]) + " of the row, " + pct(v / all) + " of the total)";
      });
    });
    var zu = nm === "abs" ? unit : "%";
    $("c-title").textContent = (vk === "d" ? "Delay cost" : "Capacitance") + " by " +
      labelOfDim(rd) + " (rows) and " + labelOfDim(cd) + " (columns)";
    $("c-sub").textContent = (nm === "row" ? "Each row adds up to 100%: which columns make up that row. " :
      nm === "col" ? "Each column adds up to 100%. " : nm === "all" ? "All cells add up to 100%. " : "") +
      "Delay cost = coupling capacitance x upstream resistance at the victim's slowest sink (Miller factor " +
      DATA.meta.miller_factor + "); " + (gnd ? "ground included." : "coupling only.");
    var hgt = Math.max(320, 24 * rows.length + 140);
    $("c-plot").style.height = hgt + "px";
    Plotly.newPlot("c-plot", [{ type: "heatmap", x: cols, y: rows, z: Z, text: H, hoverongaps: false,
      hovertemplate: "%{text}<extra></extra>", colorscale: seqScale(), xgap: 2, ygap: 2,
      colorbar: { title: { text: zu }, thickness: 10, outlinewidth: 0 } }],
    baseLayout({ margin: { l: 120, r: 16, t: 8, b: 110 }, height: hgt,
      yaxis: { autorange: "reversed", type: "category" }, xaxis: { type: "category", tickangle: -40 } }), PCFG);
    recs.sort(function (a, b) {
      var va = vk === "d" ? (T.d[a] || 0) : T.c[a], vb = vk === "d" ? (T.d[b] || 0) : T.c[b];
      return vb - va;
    });
    $("c-table").innerHTML = tbl(["victim net", "victim layer", "aggressor net", "aggressor layer", "C fF", "delay ps", "share"],
      recs.slice(0, 200).map(function (k) {
        var v = vk === "d" ? (T.d[k] || 0) : T.c[k];
        return [T.names[T.vn[k]], label("vl", k), T.names[T.an[k]] + (T.power[T.an[k]] ? " (pwr)" : ""), label("al", k),
          fmt(T.c[k], 4), fmt(T.d[k], 4), pct(v / vicTot[T.vn[k]])];
      }), { left: 4 });
  }
  function labelOfDim(k) {
    for (var i = 0; i < CDIMS.length; i++) { if (CDIMS[i][0] === k) { return CDIMS[i][1]; } }
    return k;
  }

  // ---------------------------------------------------------- what-if
  var W = { init: false, ds: 0, r: {}, c: {}, sortKey: "dT", sortDir: -1, net: null };
  function wkey(n) { return String(n).toLowerCase(); }
  function initWhatif() {
    fillDs($("w-ds"));
    $("w-ds").addEventListener("change", function () { W.ds = +this.value; W.r = {}; W.c = {}; W.net = null; renderWhatif(); });
    ["w-rall", "w-call"].forEach(function (id) { $(id).addEventListener("input", computeWhatif); });
    $("w-q").addEventListener("input", computeWhatif);
    $("w-save").addEventListener("click", function () {
      var blob = new Blob([whatifYaml()], { type: "text/plain" });
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "whatif_scaling.yaml";
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
    });
    $("w-reset").addEventListener("click", function () {
      W.r = {}; W.c = {}; $("w-rall").value = 1; $("w-call").value = 1; renderWhatif();
    });
    W.init = true;
  }
  function whatifRows() {
    var d = DATA.datasets[W.ds], rows = [], seen = {};
    function row(name, zb) {
      var k = wkey(name);
      if (!seen[k]) { seen[k] = { key: k, name: name, zb: zb, hasR: false, hasC: false }; rows.push(seen[k]); }
      return seen[k];
    }
    DATA.layers.forEach(function (l) { row(l.name, l.zb); });
    d.rclasses.forEach(function (nm) { row(nm, layerIndex[nm] !== undefined ? DATA.layers[layerIndex[nm]].zb : null).hasR = true; });
    var gused = {};
    d.nets.forEach(function (n) {
      (n.arcs || []).forEach(function (a) { a.details.forEach(function (dp) { (dp.M || []).forEach(function (m) { gused[m[1]] = 1; }); }); });
      (n.cgrp || []).forEach(function (g) { gused[g[0]] = 1; });
    });
    Object.keys(gused).forEach(function (g) {
      var nm = d.groups[+g];
      row(nm, layerIndex[nm] !== undefined ? DATA.layers[layerIndex[nm]].zb : null).hasC = true;
    });
    rows = rows.filter(function (r) { return r.hasR || r.hasC; });
    rows.sort(function (a, b) { return (b.zb === null ? -1e9 : b.zb) - (a.zb === null ? -1e9 : a.zb); });
    return rows;
  }
  function renderWhatif() {
    if (!W.init) { initWhatif(); }
    var rows = whatifRows();
    var h = "<table class=\"wt\"><thead><tr><th class=\"l\">layer</th><th>R x</th><th>C x</th><th>z</th></tr></thead><tbody>";
    rows.forEach(function (r) {
      function inp(kind, has) {
        if (!has) { return "<td></td>"; }
        var v = (kind === "r" ? W.r : W.c)[r.key];
        v = v === undefined ? 1 : v;
        return "<td><input type=\"number\" class=\"num" + (v !== 1 ? " chg" : "") + "\" step=\"0.05\" min=\"0\" value=\"" + v +
          "\" data-k=\"" + esc(r.key) + "\" data-kind=\"" + kind + "\"></td>";
      }
      h += "<tr><td class=\"l\">" + esc(r.name) + "</td>" + inp("r", r.hasR) + inp("c", r.hasC) +
        "<td class=\"z\">" + (r.zb === null ? "" : fmt(r.zb, 3)) + "</td></tr>";
    });
    $("w-layers").innerHTML = h + "</tbody></table>";
    $("w-layers").querySelectorAll("input").forEach(function (inp) {
      inp.addEventListener("input", function () {
        var v = parseFloat(inp.value);
        if (!(v >= 0)) { return; }
        (inp.dataset.kind === "r" ? W.r : W.c)[inp.dataset.k] = v;
        inp.classList.toggle("chg", v !== 1);
        computeWhatif();
      });
    });
    computeWhatif();
  }
  function whatifYaml() {
    var rows = whatifRows(), name = {};
    rows.forEach(function (r) { name[r.key] = r.name; });
    function block(obj) {
      var keys = Object.keys(obj).filter(function (k) { return obj[k] !== 1; }).sort();
      return keys.length ? keys.map(function (k) { return "  " + (name[k] || k) + ": " + obj[k]; }).join("\n") : "  {}";
    }
    var y = "# netlist_viewer what-if scaling (" + DATA.datasets[W.ds].file.split("/").pop() + ")\n" +
      "# resistance factor per resistor class (layer / via layer)\nr:\n" + block(W.r) + "\n" +
      "# capacitance factor per layer (between two layers: mean of both)\nc:\n" + block(W.c) + "\n" +
      "all_r: " + (parseFloat($("w-rall").value) || 1) + "\nall_c: " + (parseFloat($("w-call").value) || 1) + "\n";
    return y.replace(/:\n  \{\}/g, ": {}");
  }
  function whatifCmd() {
    var inp = DATA.meta.inputs || [], st = inp.length > 1 ? inp[inp.length - 1] : "";
    return (DATA.meta.cmd || "python -m netlist_viewer") + " scale " + DATA.datasets[W.ds].file + " \\\n  -w whatif_scaling.yaml" +
      (st ? " \\\n  -s " + st : "") + " \\\n  -o scaled --verify";
  }
  function whatifNet(n, d, sR, sC) {
    // per arc and embedded sink: predicted delay and Reff
    var out = [], rcl = d.rclasses;
    (n.arcs || []).forEach(function (a) {
      a.details.forEach(function (dp) {
        var t = 0, T = dp.T;
        if (dp.M) { dp.M.forEach(function (m) { t += sR[m[0]] * sC[m[1]] * m[2]; }); } else { t = T; }
        var r = 0;
        (dp.cls || []).forEach(function (c) { var ci = rcl.indexOf(c[0]); r += (ci >= 0 ? sR[ci] : 1) * (c[3] || 0); });
        out.push({ arc: a.trans, sink: dp.name, T: T, T2: t, R: dp.reff, R2: r, exact: !!dp.M });
      });
    });
    var ct = 0, ct2 = 0;
    (n.cgrp || []).forEach(function (g) { ct += g[1]; ct2 += sC[g[0]] * g[1]; });
    var pr = null;
    if (n.powerres && n.powerres.ok && n.powerres.cls_reff) {
      var r0 = 0, r1 = 0;
      n.powerres.cls_reff.forEach(function (c) { var ci = rcl.indexOf(c[0]); r0 += c[1]; r1 += (ci >= 0 ? sR[ci] : 1) * c[1]; });
      pr = { R: r0, R2: r1, pin: n.powerres.worst };
    }
    return { sinks: out, C: ct, C2: ct2, power: pr };
  }
  function computeWhatif() {
    var d = DATA.datasets[W.ds], rall = parseFloat($("w-rall").value), call = parseFloat($("w-call").value);
    rall = rall >= 0 ? rall : 1; call = call >= 0 ? call : 1;
    var sR = d.rclasses.map(function (nm) { var v = W.r[wkey(nm)]; return (v === undefined ? 1 : v) * rall; });
    var sC = d.groups.map(function (nm) { var v = W.c[wkey(nm)]; return (v === undefined ? 1 : v) * call; });
    var rx = null;
    try { rx = $("w-q").value ? new RegExp($("w-q").value, "i") : null; } catch (e) { rx = null; }
    var rows = [];
    W.res = {};
    d.nets.forEach(function (n) {
      if (rx && !rx.test(n.name)) { return; }
      var w = whatifNet(n, d, sR, sC);
      W.res[n.name] = w;
      var best = null;
      w.sinks.forEach(function (s) { if (!best || s.T > best.T) { best = s; } });
      var row = { net: n.name, arc: best ? best.arc : (w.power ? "power" : ""), sink: best ? best.sink : (w.power ? w.power.pin : ""),
        T: best ? best.T : null, T2: best ? best.T2 : null,
        R: best ? best.R : (w.power ? w.power.R : null), R2: best ? best.R2 : (w.power ? w.power.R2 : null),
        C: w.C, C2: w.C2 };
      row.dT = row.T ? 100 * (row.T2 - row.T) / row.T : null;
      row.dR = row.R ? 100 * (row.R2 - row.R) / row.R : null;
      row.dC = row.C ? 100 * (row.C2 - row.C) / row.C : null;
      rows.push(row);
    });
    var sig = rows.filter(function (r) { return r.dT !== null; });
    var dts = sig.map(function (r) { return r.dT; }).sort(function (a, b) { return a - b; });
    var med = dts.length ? dts[Math.floor(dts.length / 2)] : null;
    var slow = sig.slice().sort(function (a, b) { return b.dT - a.dT; })[0];
    var fast = sig.slice().sort(function (a, b) { return a.dT - b.dT; })[0];
    function sp(v) { return v === null || v === undefined ? "-" : (v >= 0 ? "+" : "") + v.toFixed(Math.abs(v) < 1 ? 3 : 2) + "%"; }
    $("w-tiles").innerHTML = tile(String(sig.length), "signal nets") + tile(sp(med), "median delay change") +
      (slow ? tile(sp(slow.dT), "largest: " + slow.net) : "") + (fast ? tile(sp(fast.dT), "smallest: " + fast.net) : "") +
      tile(String(sig.filter(function (r) { return Math.abs(r.dT) >= 1; }).length), "nets changing >= 1%");
    var top = sig.filter(function (r) { return Math.abs(r.dT) > 1e-6; })
      .sort(function (a, b) { return Math.abs(b.dT) - Math.abs(a.dT); }).slice(0, 30);
    var red = isDark() ? "#eb6263" : "#ec4647", blue = cssv("--series-1");
    if (top.length) {
      hbar("w-plot", top.map(function (r) { return r.net; }), top.map(function (r) { return r.dT; }), "% delay change",
        top.map(function (r) { return r.net + " " + r.arc + " -> " + r.sink + ": " + fmt(r.T, 4) + " -> " + fmt(r.T2, 4) + " ps (" + sp(r.dT) + ")"; }),
        top.map(function (r) { return r.dT >= 0 ? red : blue; }));
    } else { $("w-plot").innerHTML = "<p class=\"note\">no signal nets</p>"; }
    var keys = ["net", "arc", "sink", "T", "T2", "dT", "R", "R2", "dR", "C", "C2", "dC"];
    rows.sort(function (a, b) {
      var va = a[W.sortKey], vb = b[W.sortKey];
      if (typeof va === "string" || typeof vb === "string") { return W.sortDir * String(va).localeCompare(String(vb)); }
      if (va === null) { return 1; }
      if (vb === null) { return -1; }
      return W.sortDir * ((W.sortKey === "dT" || W.sortKey === "dR" || W.sortKey === "dC") ? Math.abs(va) - Math.abs(vb) : va - vb);
    });
    W.rows = rows;
    $("w-table").innerHTML = tbl(["net", "arc", "sink", "Elmore ps", "new ps", "change", "Reff ohm", "new ohm", "change",
      "Ctot fF", "new fF", "change"], rows.map(function (r) {
      return [r.net, r.arc, r.sink, fmt(r.T, 4), fmt(r.T2, 4), sp(r.dT), fmt(r.R, 4), fmt(r.R2, 4), sp(r.dR),
        fmt(r.C, 4), fmt(r.C2, 4), sp(r.dC)];
    }), { left: 3, click: true });
    $("w-table").querySelectorAll("th").forEach(function (th) {
      th.addEventListener("click", function () {
        var k = keys[+th.dataset.i];
        if (W.sortKey === k) { W.sortDir = -W.sortDir; } else { W.sortKey = k; W.sortDir = -1; }
        computeWhatif();
      });
    });
    $("w-table").querySelectorAll("tr.click").forEach(function (tr) {
      tr.addEventListener("click", function () { W.net = W.rows[+tr.dataset.r].net; whatifSinks(sp); });
    });
    if (!W.net && rows.length) { W.net = rows[0].net; }
    whatifSinks(sp);
    $("w-yaml").value = whatifYaml();
    $("w-cmd").value = whatifCmd();
  }
  function whatifSinks(sp) {
    var w = W.res[W.net];
    $("w-stitle").textContent = "Sinks of " + (W.net || "-") + " (the slowest sinks of every arc that are embedded)";
    if (!w) { $("w-sinks").innerHTML = ""; return; }
    $("w-sinks").innerHTML = tbl(["arc", "sink", "Elmore ps", "new ps", "change", "Reff ohm", "new ohm", "change"],
      w.sinks.map(function (s) {
        return [s.arc, s.sink, fmt(s.T, 4), fmt(s.T2, 4), sp(s.T ? 100 * (s.T2 - s.T) / s.T : null),
          fmt(s.R, 4), fmt(s.R2, 4), sp(s.R ? 100 * (s.R2 - s.R) / s.R : null)];
      }), { left: 2 });
  }

  // ---------------------------------------------------------- portfolio
  var PKEYS = [["T_ps", "Elmore worst sink (ps)"], ["d2m_ps", "D2M (ps)"], ["reff_ohm", "Reff (ohm)"],
    ["ctot_fF", "Ctot (fF)"], ["coupling_delay_share", "Coupling delay share"], ["miller_swing", "Miller swing (dT/T for MF 0->2)"],
    ["cc_ratio", "Cc / Ctot"], ["eff_aggressors", "Effective aggressors"], ["aggressors", "Aggressor nets"],
    ["top3_share", "Top-3 aggressor share"], ["eff_layers", "Effective layers"], ["layers", "Layers"],
    ["vias", "Vias"], ["path_vias", "Vias on the main path"], ["loops", "Loops"], ["res", "Resistors"],
    ["nodes", "Nodes"], ["sinks", "Sinks"], ["wire_len_um", "Wire length (um)"], ["necks", "Neck candidates"]];
  var P = { init: false, sortKey: "T_ps", sortDir: -1 };
  function initPortfolio() {
    fillDs($("p-ds"));
    var items = PKEYS.map(function (k) { return [k[0], k[1]]; });
    opt($("p-x"), items, "T_ps");
    opt($("p-y"), items, "coupling_delay_share");
    opt($("p-s"), [["none", "none"]].concat(items), "res");
    opt($("p-c"), [["none", "none"]].concat(items), "eff_layers");
    ["p-ds", "p-x", "p-y", "p-s", "p-c"].forEach(function (id) {
      $(id).addEventListener("change", renderPortfolio);
    });
    P.init = true;
  }
  function renderPortfolio() {
    if (!P.init) { initPortfolio(); }
    var dsi = +$("p-ds").value, d = DATA.datasets[dsi], rows = d.portfolio;
    var kx = $("p-x").value, ky = $("p-y").value, ks = $("p-s").value, kc = $("p-c").value;
    function col(k) { return rows.map(function (r) { return r[k] === undefined ? null : r[k]; }); }
    var sz = null;
    if (ks !== "none") {
      var sv = col(ks), smax = 0;
      sv.forEach(function (v) { if (v > smax) { smax = v; } });
      sz = sv.map(function (v) { return 8 + 26 * Math.sqrt(Math.max(v || 0, 0) / (smax || 1)); });
    }
    var tr = { type: "scatter", mode: "markers", x: col(kx), y: col(ky),
      text: rows.map(function (r) { return r.net; }),
      customdata: rows.map(function (r) { return r.net; }),
      hovertemplate: "<b>%{text}</b><br>" + kx + ": %{x:.4g}<br>" + ky + ": %{y:.4g}<extra></extra>",
      marker: { size: sz || 10, color: kc !== "none" ? col(kc) : cssv("--series-1"),
        colorscale: seqScale(), showscale: kc !== "none",
        colorbar: kc !== "none" ? { title: { text: kc }, thickness: 10, outlinewidth: 0 } : undefined,
        line: { color: cssv("--surface-1"), width: 2 }, opacity: 0.9 } };
    var logx = /T_ps|d2m|reff|ctot|res|nodes|wire/.test(kx);
    var logy = /T_ps|d2m|reff|ctot|res|nodes|wire/.test(ky);
    Plotly.newPlot("p-plot", [tr], baseLayout({ margin: { l: 70, r: 16, t: 10, b: 50 },
      xaxis: { title: { text: labelOf(kx) }, type: logx ? "log" : "linear", exponentformat: "e" },
      yaxis: { title: { text: labelOf(ky) }, type: logy ? "log" : "linear", exponentformat: "e" } }), PCFG);
    $("p-plot").on("plotly_click", function (ev) {
      var name = ev.points[0].customdata;
      if (!openReport(dsi, name)) { alert("Charts for " + name + " are not embedded (see report_nets)."); }
    });
    var keys = PKEYS.map(function (k) { return k[0]; });
    var sorted = rows.slice().sort(function (a, b) {
      var va = a[P.sortKey], vb = b[P.sortKey];
      if (P.sortKey === "net") { return P.sortDir * (va < vb ? -1 : va > vb ? 1 : 0); }
      return P.sortDir * ((va || 0) - (vb || 0));
    });
    $("p-table").innerHTML = tbl(["net"].concat(keys), sorted.map(function (r) {
      return [r.net].concat(keys.map(function (k) { return fmt(r[k], 4); }));
    }), { click: true });
    $("p-table").querySelectorAll("th").forEach(function (th) {
      th.addEventListener("click", function () {
        var k = +th.dataset.i === 0 ? "net" : keys[+th.dataset.i - 1];
        if (P.sortKey === k) { P.sortDir = -P.sortDir; } else { P.sortKey = k; P.sortDir = -1; }
        renderPortfolio();
      });
    });
    $("p-table").querySelectorAll("tr.click").forEach(function (tr2) {
      tr2.addEventListener("click", function () {
        var name = sorted[+tr2.dataset.r].net;
        if (!openReport(dsi, name)) { alert("Charts for " + name + " are not embedded (see report_nets)."); }
      });
    });
    $("p-power").innerHTML = d.power.length ? tbl(["net", "pins", "max Reff ohm", "worst pin"],
      d.power.map(function (p) { return [p.net, p.pins, fmt(p.max_reff, 4), p.worst]; })) : "<p class=\"note\">none</p>";
  }
  function labelOf(k) {
    for (var i = 0; i < PKEYS.length; i++) { if (PKEYS[i][0] === k) { return PKEYS[i][1]; } }
    return k;
  }

  // ---------------------------------------------------------- diff
  var Dg = { init: false, arc: 0 };
  function renderDiff() {
    var D = DATA.diff;
    if (!D) { return; }
    if (!Dg.init) {
      opt($("d-arc"), D.arcs.map(function (a, i) {
        return [i, a.net + " " + a.trans + " -> " + a.sink + "  (" + (a.dT >= 0 ? "+" : "") + fmt(a.dT, 3) + " ps)"];
      }));
      $("d-arc").addEventListener("change", function () { Dg.arc = +this.value; renderDiff(); });
      Dg.init = true;
    }
    var a = D.arcs[Dg.arc], body = $("d-body");
    if (!a) { body.innerHTML = "<p class=\"note\">No common arcs between the two netlists.</p>"; return; }
    var h = "<div class=\"tiles\">" + tile(fmt(a.Ta, 4) + " ps", "A: " + DATA.datasets[0].file.split("/").pop()) +
      tile(fmt(a.Tb, 4) + " ps", "B: " + (DATA.datasets[1] ? DATA.datasets[1].file.split("/").pop() : "")) +
      tile((a.dT >= 0 ? "+" : "") + fmt(a.dT, 4) + " ps", "B - A (" + (a.Ta > 0 ? (a.dT >= 0 ? "+" : "") + (100 * a.dT / a.Ta).toFixed(2) + "%" : "-") + ")") +
      tile(fmt(a.reffa, 4) + " -> " + fmt(a.reffb, 4), "Reff ohm") + "</div>";
    h += "<p class=\"note\">Each view below splits B - A exactly (its bars add up to the difference). It is an accounting of where the delay sits in A and in B, not a causal attribution.</p>";
    h += "<div class=\"grid2\">";
    h += card("d-r", "Difference by resistor class", "Change of each class's delay contribution (ps). Red: B slower, blue: B faster.");
    h += card("d-c", "Difference by capacitance", "Change of the delay from ground capacitance per layer and coupling per neighbour net (ps).");
    h += card("d-tr", "Where (resistor view)", "Change of the resistor delay contributions per tile (ps).", "plot tall");
    h += card("d-tc", "Where (capacitance view)", "Change of the capacitance delay contributions per tile (ps).", "plot tall");
    h += "</div>";
    h += "<div class=\"card\"><div class=\"ctitle\">Sinks of this arc</div><div id=\"d-sinks\" class=\"tblwrap\"></div></div>";
    h += "<div class=\"card\"><div class=\"ctitle\">Net capacitance A / B</div><div id=\"d-nets\" class=\"tblwrap\"></div></div>";
    body.innerHTML = h;
    var red = isDark() ? "#eb6263" : "#ec4647", blue = cssv("--series-1");
    var rc = a.rcls.filter(function (r) { return Math.abs(r[3]) > 0; }).slice(0, 20);
    hbar("d-r", rc.map(function (r) { return r[0]; }), rc.map(function (r) { return r[3]; }), "ps",
      rc.map(function (r) { return r[0] + ": A " + fmt(r[1], 4) + ", B " + fmt(r[2], 4) + ", diff " + fmt(r[3], 4) + " ps"; }),
      rc.map(function (r) { return r[3] >= 0 ? red : blue; }));
    var cc = a.cap.filter(function (r) { return Math.abs(r[3]) > 0; }).slice(0, 20);
    hbar("d-c", cc.map(function (r) { return r[0]; }), cc.map(function (r) { return r[3]; }), "ps",
      cc.map(function (r) { return r[0] + ": A " + fmt(r[1], 4) + ", B " + fmt(r[2], 4) + ", diff " + fmt(r[3], 4) + " ps"; }),
      cc.map(function (r) { return r[3] >= 0 ? red : blue; }));
    if (a.tiles) {
      var t = a.tiles, xs = [], ys = [], i;
      for (i = 0; i < t.nx; i++) { xs.push(t.x0 + (i + 0.5) * t.ts); }
      for (i = 0; i < t.ny; i++) { ys.push(t.y0 + (i + 0.5) * t.ts); }
      [["d-tr", arr(t, "dr")], ["d-tc", arr(t, "dc")]].forEach(function (pp) {
        var z = [], v = pp[1];
        for (var r = 0; r < t.ny; r++) {
          var row = [];
          for (var q = 0; q < t.nx; q++) { var x = v[r * t.nx + q]; row.push(x === 0 ? null : x); }
          z.push(row);
        }
        heat(pp[0], ys.map(function (y) { return fmt(y, 4); }), xs.map(function (x) { return fmt(x, 4); }), z, "ps", true);
        $(pp[0]).style.height = "460px";
        Plotly.relayout(pp[0], { "xaxis.title.text": "x (um)", "yaxis.title.text": "y (um)", height: 460 });
      });
    }
    $("d-sinks").innerHTML = tbl(["sink", "A ps", "B ps", "B - A ps"], a.sinks.map(function (s) {
      return [s[0], fmt(s[1], 4), fmt(s[2], 4), fmt(s[2] - s[1], 4)];
    }));
    $("d-nets").innerHTML = tbl(["net", "Ctot A fF", "Ctot B fF", "Cg A", "Cg B", "Cc A", "Cc B", "R count A", "R count B"],
      D.nets.map(function (n) {
        return [n.net, fmt(n.ctot_a, 4), fmt(n.ctot_b, 4), fmt(n.cg_a, 4), fmt(n.cg_b, 4), fmt(n.cc_a, 4), fmt(n.cc_b, 4), n.res_a, n.res_b];
      }));
  }

  // ---------------------------------------------------------- summary
  var STATUS = { ok: ["st-ok", "&#10003;", "OK"], warn: ["st-warn", "&#9888;", "check"],
    bad: ["st-bad", "&#10007;", "problem"], info: ["st-info", "&#8505;", "info"] };
  function dataCheck() {
    var h = "";
    (DATA.quality || []).forEach(function (q) {
      var nb = 0, nw = 0;
      q.rows.forEach(function (r) { if (r.status === "bad") { nb++; } if (r.status === "warn") { nw++; } });
      h += "<div class=\"card\"><div class=\"ctitle\">Data check " + esc(q.label) + ": " + nb + " problem" + (nb === 1 ? "" : "s") +
        ", " + nw + " to check</div><div class=\"csub\">How complete and consistent the inputs are; problems and checks " +
        "first.  The analysis and the 3D view are only as good as these.</div><table class=\"t dq\"><thead><tr>" +
        "<th class=\"l\">status</th><th class=\"l\">area</th><th class=\"l\">item</th><th class=\"l\">value</th>" +
        "<th class=\"l\">detail</th></tr></thead><tbody>";
      var order = { bad: 0, warn: 1, info: 2, ok: 3 };
      q.rows.slice().sort(function (a, b) { return order[a.status] - order[b.status]; }).forEach(function (r) {
        var st = STATUS[r.status] || STATUS.info;
        h += "<tr><td class=\"l st " + st[0] + "\">" + st[1] + " " + st[2] + "</td><td class=\"l\">" + esc(r.area) +
          "</td><td class=\"l\">" + esc(r.item) + "</td><td class=\"l\">" + esc(r.value) +
          "</td><td class=\"l\" style=\"white-space:normal\">" + esc(r.detail) + "</td></tr>";
      });
      h += "</tbody></table></div>";
    });
    return h;
  }
  (function () {
    var n = 0;
    (DATA.quality || []).forEach(function (q) { q.rows.forEach(function (r) { if (r.status === "bad" || r.status === "warn") { n++; } }); });
    if (n) { document.querySelector("#tabs button[data-tab=tsum]").textContent = "Summary (" + n + " to check)"; }
  }());
  function renderSummary() {
    var h = dataCheck();
    h += "<div class=\"card\"><div class=\"ctitle\">Layers (z in um)</div>" + tbl(["layer", "z bottom", "z top", "kind", "z source"],
      DATA.layers.map(function (l) { return [l.name, fmt(l.zb, 4), fmt(l.zt, 4), l.via ? "via" : "wire", l.known ? "structure" : "fallback order"]; })) + "</div>";
    if (DATA.sheet && DATA.sheet.length) {
      h += "<div class=\"card\"><div class=\"ctitle\">Estimated sheet resistance (R x W / L with W from the structure)</div>" +
        tbl(["dataset", "layer", "ohm/sq (median)", "resistors", "median width um"], DATA.sheet.map(function (s) {
          return [s[0], s[1], fmt(s[2], 4), s[3], fmt(s[4], 4)];
        }), { left: 2 }) + "</div>";
    }
    if (DATA.structure) {
      var st = DATA.structure;
      h += "<div class=\"card\"><div class=\"ctitle\">Structure</div><p>" + st.nbox + " boxes, " + st.polys.length + " polygons in view" +
        (st.truncated ? ", " + st.truncated + " smaller shapes left out (max_view_polys)" : "") +
        (st.no_z ? ", " + st.no_z + " shapes without z skipped" : "") + ".</p></div>";
    }
    h += "<pre class=\"sum\">" + esc(DATA.meta.summary || "") + "</pre>";
    $("s-body").innerHTML = h;
  }

  // ---------------------------------------------------------- start
  try {
    initThree();
    buildStructure();
    buildRegionUI();
    setupSelectors();
    startDataset();
  } catch (err) {
    $("msg").textContent = "3D view not available: " + err.message;
    if (window.console) { console.error(err); }
  }
}());
