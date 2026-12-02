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

  // sequential blue ramp (light -> dark); dark mode flips the anchor
  var RAMP = ["#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1",
    "#519ced", "#338ced", "#257de0", "#2370cd", "#1b64be", "#1757ac",
    "#0f4a96", "#0e3d7e"];
  var RAMP_RGB = RAMP.map(hexRgb);
  var DIVERGING = [[0, "#1b64be"], [0.25, "#84b9f3"], [0.5, "#efefef"],
    [0.75, "#f5a0a0"], [1, "#ec4647"]];
  var DIVERGING_DARK = [[0, "#338ced"], [0.25, "#1b4f8a"], [0.5, "#383838"],
    [0.75, "#8a3536"], [1, "#eb6263"]];
  function rampAt(t, out) {
    if (!(t >= 0)) { t = 0; }
    if (t > 1) { t = 1; }
    if (isDark()) { t = 1 - t; }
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
    if (isDark()) { r.reverse(); }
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
      recolor();
      recolorStructure();
      render();
    }
    if (current !== "t3d") { showTab(current); }
  }

  // ======================================================================
  // 3D view
  // ======================================================================
  var S = {
    ds: 0, net: 0, arc: 0, det: 0, metric: "delay", nmetric: "none",
    scale: "lin", thr: 0, cmax: 1, zs: 5, ws: 1, classOn: {}, stOn: {},
    clip: null
  };
  var renderer, scene, camera, controls, root, boxGeo;
  var elemMesh = null, nodePts = null, pinMesh = null;
  var stGroup = null, stLayers = [];
  var planes = [];
  var curNet = null, geom = null, vis = [], values = null, nvalues = null;
  var vmax = 1, vmin = 0, nvmax = 1;
  var tmpM = new T3.Matrix4(), tmpQ = new T3.Quaternion(),
    tmpV = new T3.Vector3(), tmpS = new T3.Vector3(),
    zAxis = new T3.Vector3(0, 0, 1), tmpC = new T3.Color(), rgb = [0, 0, 0];

  function initThree() {
    var el = $("view3d");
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
    });
  }

  // ---------------------------------------------------------- selectors
  function ds() { return DATA.datasets[S.ds]; }
  function nets3d() {
    var c = ds()._nets3d;
    if (!c) {
      c = ds().nets.filter(function (n) { return n.has3d; });
      c.sort(function (a, b) {
        var ta = a.metrics && a.metrics.T_ps || 0, tb = b.metrics && b.metrics.T_ps || 0;
        return (a.power - b.power) || (tb - ta);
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
  function setupSelectors() {
    fillDs($("sel-ds"));
    $("sel-ds").addEventListener("change", function () {
      S.ds = +this.value; fillNets(); loadNet();
    });
    $("sel-net").addEventListener("change", function () {
      S.net = +this.value; loadNet();
    });
    $("sel-arc").addEventListener("change", function () {
      S.arc = +this.value; fillSinks(); fillMetrics(); update();
    });
    $("sel-sink").addEventListener("change", function () {
      S.det = +this.value; update();
    });
    $("sel-metric").addEventListener("change", function () {
      S.metric = this.value; update();
    });
    $("sel-nmetric").addEventListener("change", function () {
      S.nmetric = this.value;
      $("show-nodes").checked = S.nmetric !== "none";
      update();
    });
    document.querySelectorAll("input[name=scale]").forEach(function (r) {
      r.addEventListener("change", function () { S.scale = this.value; update(); });
    });
    $("thr").addEventListener("input", function () {
      S.thr = +this.value / 100; $("thr-v").textContent = this.value + "%";
      rebuildVisible(); render();
    });
    $("cmax").addEventListener("input", function () {
      S.cmax = +this.value / 100; $("cmax-v").textContent = this.value + "%";
      recolor(); recolorStructure(); legend(); render();
    });
    ["show-el", "show-nodes", "show-pins", "show-st"].forEach(function (id) {
      $(id).addEventListener("change", function () { applyVisibility(); render(); });
    });
    $("st-mode").addEventListener("change", function () { recolorStructure(); render(); });
    $("st-op").addEventListener("input", function () {
      $("st-op-v").textContent = this.value;
      stLayers.forEach(function (l) {
        l.meshes.forEach(function (m) { m.material.opacity = +$("st-op").value; });
      });
      render();
    });
    $("zs").addEventListener("input", function () {
      S.zs = Math.pow(10, +this.value);
      $("zs-v").textContent = fmt(S.zs, 3);
      root.scale.z = S.zs; updateClip(); render();
    });
    $("ws").addEventListener("input", function () {
      S.ws = Math.pow(10, +this.value);
      $("ws-v").textContent = fmt(S.ws, 3);
      rebuildVisible(); render();
    });
    $("lay-all").addEventListener("click", function () { setAllLayers(true); });
    $("lay-none").addEventListener("click", function () { setAllLayers(false); });
    $("clip-reset").addEventListener("click", function () { resetClip(); });
    $("v-iso").addEventListener("click", function () { fitView("iso"); });
    $("v-top").addEventListener("click", function () { fitView("top"); });
    $("v-front").addEventListener("click", function () { fitView("front"); });
    $("v-side").addEventListener("click", function () { fitView("side"); });
    S.zs = Math.pow(10, +$("zs").value);
    $("zs-v").textContent = fmt(S.zs, 3);
    fillNets();
  }
  function fillNets() {
    var list = nets3d();
    opt($("sel-net"), list.map(function (n, i) {
      var t = n.power ? "power" : (n.metrics && n.metrics.T_ps !== undefined ?
        fmt(n.metrics.T_ps, 3) + " ps" : "");
      return [i, n.name + (t ? "  [" + t + "]" : "")];
    }));
    S.net = 0;
  }
  function fillArcs() {
    var n = curNet;
    var items = arcList(n);
    opt($("sel-arc"), items);
    S.arc = items.length ? +items[0][0] : 0;
    $("sel-arc").value = S.arc;
  }
  function curArc() {
    if (!curNet) { return null; }
    if (S.arc < 0) { return null; }
    return (curNet.arcs || [])[S.arc] || null;
  }
  function curDet() {
    var a = curArc();
    if (!a || !a.details.length) { return null; }
    return a.details[Math.min(S.det, a.details.length - 1)];
  }
  function fillSinks() {
    var a = curArc();
    if (!a) {
      var p = curNet.powerres;
      opt($("sel-sink"), [[0, p && p.worst ? "worst pin " + p.worst : "-"]]);
      S.det = 0;
      return;
    }
    opt($("sel-sink"), a.details.map(function (d, i) {
      return [i, d.name + "  (" + fmt(d.T, 3) + " ps)"];
    }));
    S.det = 0;
  }
  var METRICS_SIG = [
    ["delay", "Delay contribution of each R (ps)"],
    ["env", "Max delay share over all sinks"],
    ["cdelay", "Capacitance delay cost on each wire (ps)"],
    ["reff", "Reff contribution of each R (ohm)"],
    ["cur", "Share of the sink current"],
    ["R", "Resistance (ohm)"],
    ["rpl", "Resistance per length (ohm/um)"],
    ["ccap", "Capacitance on each wire (fF)"],
    ["neck", "Neck / single-via candidates"],
    ["one", "Single colour"]];
  var METRICS_PWR = [
    ["ir", "IR dissipation share (equal pin currents)"],
    ["ircur", "Current (A per 1 A total)"],
    ["prr", "Reff contribution to the worst pin (ohm)"],
    ["R", "Resistance (ohm)"],
    ["rpl", "Resistance per length (ohm/um)"],
    ["one", "Single colour"]];
  function fillMetrics() {
    var power = S.arc < 0;
    var list = power ? METRICS_PWR : METRICS_SIG;
    var keep = list.some(function (m) { return m[0] === S.metric; });
    opt($("sel-metric"), list, keep ? S.metric : list[0][0]);
    S.metric = $("sel-metric").value;
    var nl = power ? [["none", "none"], ["v", "IR drop per amp (ohm)"],
      ["c", "Node capacitance (fF)"]] :
      [["none", "none"], ["c", "Node capacitance (fF)"]];
    var nk = nl.some(function (m) { return m[0] === S.nmetric; });
    opt($("sel-nmetric"), nl, nk ? S.nmetric : "none");
    S.nmetric = $("sel-nmetric").value;
  }

  // ---------------------------------------------------------- net geometry
  function loadNet() {
    var list = nets3d();
    curNet = list[S.net] || null;
    clearNet();
    if (!curNet) {
      $("msg").textContent = "No net with coordinates in this dataset.";
      return;
    }
    $("msg").textContent = "";
    fillArcs(); fillSinks(); fillMetrics();
    buildGeom();
    buildLayerList();
    buildNetMeshes();
    update();
    if (!S.clip) { resetClip(); }
    fitView("iso");
  }
  function clearNet() {
    [elemMesh, nodePts, pinMesh].forEach(function (m) {
      if (m) { root.remove(m); if (m.geometry !== boxGeo) { m.geometry.dispose(); } m.material.dispose(); if (m.dispose) { m.dispose(); } }
    });
    elemMesh = nodePts = pinMesh = null;
  }
  function buildGeom() {
    var e = curNet.elems, n = e.n;
    var x1 = arr(e, "x1"), y1 = arr(e, "y1"), z1 = arr(e, "z1"),
      x2 = arr(e, "x2"), y2 = arr(e, "y2"), z2 = arr(e, "z2"),
      w = arr(e, "w"), kind = arr(e, "kind", "u1"), cls = arr(e, "cls", "u2"),
      R = arr(e, "R");
    var names = e._names || (e._names = e.names.split("\n"));
    var rcl = ds().rclasses;
    var thick = rcl.map(function (nm) {
      var li = layerIndex[nm];
      if (li === undefined) { return null; }
      var l = DATA.layers[li];
      return (l.zt - l.zb);
    });
    var g = { n: n, cx: new Float32Array(n), cy: new Float32Array(n),
      cz: new Float32Array(n), len: new Float32Array(n),
      w: w, h: new Float32Array(n), ang: new Float32Array(n),
      vert: new Uint8Array(n), x1: x1, y1: y1, z1: z1, x2: x2, y2: y2,
      z2: z2, kind: kind, cls: cls, R: R, names: names,
      L: new Float32Array(n), shape: arr(e, "shape", "i4") };
    var bb = [1e30, 1e30, 1e30, -1e30, -1e30, -1e30];
    for (var i = 0; i < n; i++) {
      var dx = x2[i] - x1[i], dy = y2[i] - y1[i], dz = z2[i] - z1[i];
      var dxy = Math.sqrt(dx * dx + dy * dy);
      g.L[i] = dxy;
      g.cx[i] = 0.5 * (x1[i] + x2[i]);
      g.cy[i] = 0.5 * (y1[i] + y2[i]);
      g.cz[i] = 0.5 * (z1[i] + z2[i]);
      if (Math.abs(dz) > 1e-9 && dxy < Math.max(w[i], 1e-6) * 2) {
        g.vert[i] = 1;
        g.h[i] = Math.abs(dz);
        g.len[i] = 0;
      } else {
        g.vert[i] = 0;
        var th = thick[cls[i]];
        g.h[i] = th ? th * 0.7 : 0.05;
        g.len[i] = dxy;
        g.ang[i] = Math.atan2(dy, dx);
      }
      bb[0] = Math.min(bb[0], x1[i], x2[i]); bb[3] = Math.max(bb[3], x1[i], x2[i]);
      bb[1] = Math.min(bb[1], y1[i], y2[i]); bb[4] = Math.max(bb[4], y1[i], y2[i]);
      bb[2] = Math.min(bb[2], z1[i], z2[i]); bb[5] = Math.max(bb[5], z1[i], z2[i]);
    }
    g.bb = bb;
    // neck flags
    g.neck = new Uint8Array(n);
    (curNet.necks || []).forEach(function (k) {
      if (k.view >= 0 && k.view < n) { g.neck[k.view] = 1; }
    });
    geom = g;
  }
  function buildNetMeshes() {
    var n = geom.n;
    var mat = new T3.MeshLambertMaterial({ color: 0xffffff });
    mat.clippingPlanes = planes;
    elemMesh = new T3.InstancedMesh(boxGeo, mat, Math.max(1, n));
    elemMesh.instanceMatrix.setUsage(T3.DynamicDrawUsage);
    elemMesh.frustumCulled = false;
    elemMesh.count = 0;
    root.add(elemMesh);
    // nodes
    var nd = curNet.nodes;
    if (nd && nd.n) {
      var pos = new Float32Array(nd.n * 3), x = arr(nd, "x"), y = arr(nd, "y"),
        z = arr(nd, "z");
      for (var i = 0; i < nd.n; i++) {
        pos[3 * i] = x[i]; pos[3 * i + 1] = y[i]; pos[3 * i + 2] = z[i];
      }
      var pg = new T3.BufferGeometry();
      pg.setAttribute("position", new T3.BufferAttribute(pos, 3));
      pg.setAttribute("color", new T3.BufferAttribute(new Float32Array(nd.n * 3), 3));
      var pm = new T3.PointsMaterial({ size: 7, sizeAttenuation: false,
        vertexColors: true });
      pm.clippingPlanes = planes;
      nodePts = new T3.Points(pg, pm);
      root.add(nodePts);
    }
    // drivers / sinks markers
    var pmat = new T3.MeshLambertMaterial({ color: 0xffffff });
    pmat.clippingPlanes = planes;
    pinMesh = new T3.InstancedMesh(boxGeo, pmat, 4096);
    pinMesh.frustumCulled = false;
    pinMesh.count = 0;
    root.add(pinMesh);
  }
  function pinNodes() {
    var a = curArc(), drv = [], snk = [];
    if (a) {
      drv = a.drv || [];
      snk = a.sinks.map(function (s) { return s.node; });
    } else if (curNet.powerres && curNet.powerres.ok) {
      drv = curNet.powerres.drv || [];
      snk = (curNet.powerres.pins || []).map(function (s) { return s.node; });
    }
    return { drv: drv.filter(function (k) { return k >= 0; }),
      snk: snk.filter(function (k) { return k >= 0; }).slice(0, 4000) };
  }
  function updatePins() {
    if (!pinMesh || !curNet.nodes) { return; }
    var nd = curNet.nodes, x = arr(nd, "x"), y = arr(nd, "y"), z = arr(nd, "z");
    var p = pinNodes(), k = 0;
    var size = Math.max((curNet.elems.dflt_w || 0.05) * 2.5 * S.ws, 1e-4);
    var c2 = new T3.Color(cssv("--series-2")), c3 = new T3.Color(cssv("--series-3"));
    function put(list, col) {
      list.forEach(function (i) {
        if (k >= 4096) { return; }
        tmpV.set(x[i], y[i], z[i]);
        tmpS.set(size, size, size / Math.max(S.zs, 1e-6) * 1.0);
        tmpM.compose(tmpV, tmpQ.identity(), tmpS);
        pinMesh.setMatrixAt(k, tmpM);
        pinMesh.setColorAt(k, col);
        k++;
      });
    }
    put(p.drv, c2);
    put(p.snk, c3);
    pinMesh.count = k;
    pinMesh.instanceMatrix.needsUpdate = true;
    if (pinMesh.instanceColor) { pinMesh.instanceColor.needsUpdate = true; }
  }

  // ---------------------------------------------------------- metric values
  function computeValues() {
    var n = geom.n, v = new Float32Array(n), i;
    var a = curArc(), d = curDet(), p = curNet.powerres;
    var m = S.metric;
    var unit = "", label = "", share = null;
    if (m === "delay" && d) {
      var cr = arr(d, "cr"); v.set(cr); unit = "ps"; share = d.T;
      label = "Delay contribution to " + d.name;
    } else if (m === "env" && a) {
      var env = arr(a, "env"); v.set(env); unit = "share";
      label = "Max delay share over all sinks";
    } else if (m === "cdelay" && d && d.cc) {
      v.set(arr(d, "cc")); unit = "ps"; share = d.T;
      label = "Capacitance delay cost (C x upstream R) for " + d.name;
    } else if (m === "ccap" && curNet.elems.C) {
      v.set(arr(curNet.elems, "C")); unit = "fF"; label = "Capacitance on each wire";
    } else if (m === "reff" && d) {
      v.set(arr(d, "rr")); unit = "ohm"; share = d.reff;
      label = "Reff contribution to " + d.name;
    } else if (m === "cur" && d) {
      v.set(arr(d, "cur")); unit = "share"; label = "Share of the current into " + d.name;
    } else if (m === "R") {
      v.set(geom.R); unit = "ohm"; label = "Resistance";
    } else if (m === "rpl") {
      for (i = 0; i < n; i++) {
        v[i] = geom.kind[i] === 0 && geom.L[i] > 1e-4 ? geom.R[i] / geom.L[i] : 0;
      }
      unit = "ohm/um"; label = "Resistance per length (wires)";
    } else if (m === "neck") {
      for (i = 0; i < n; i++) { v[i] = geom.neck[i]; }
      unit = "flag"; label = "Neck / single-via candidates";
    } else if (m === "ir" && p && p.ok) {
      v.set(arr(p, "ir_share")); unit = "share"; label = "IR dissipation share";
    } else if (m === "ircur" && p && p.ok) {
      v.set(arr(p, "ir_cur")); unit = "A/A"; label = "Current per 1 A total";
    } else if (m === "prr" && p && p.ok && p.rr) {
      v.set(arr(p, "rr")); unit = "ohm"; label = "Reff contribution to " + p.worst;
    } else {
      for (i = 0; i < n; i++) { v[i] = 1; }
      unit = ""; label = "Single colour";
    }
    values = v;
    vmax = 0; vmin = 0;
    for (i = 0; i < n; i++) {
      if (v[i] > vmax) { vmax = v[i]; }
      if (v[i] < vmin) { vmin = v[i]; }
    }
    if (!(vmax > 0)) { vmax = 1; }
    S.unit = unit; S.label = label; S.share = share;
    // nodes
    nvalues = null;
    var nd = curNet.nodes;
    if (nd && nd.n && S.nmetric !== "none") {
      var nv = new Float32Array(nd.n);
      if (S.nmetric === "c") { nv.set(arr(nd, "c")); }
      else if (S.nmetric === "v" && p && p.v) { nv.set(arr(p, "v")); }
      nvalues = nv;
      nvmax = 0;
      for (i = 0; i < nd.n; i++) { if (nv[i] > nvmax) { nvmax = nv[i]; } }
      if (!(nvmax > 0)) { nvmax = 1; }
    }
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

  // ---------------------------------------------------------- layers
  function buildLayerList() {
    var rcl = ds().rclasses, used = {}, i;
    var cls = geom.cls;
    for (i = 0; i < geom.n; i++) { used[cls[i]] = (used[cls[i]] || 0) + 1; }
    var items = Object.keys(used).map(function (k) { return +k; });
    items.sort(function (a, b) {
      var za = layerIndex[rcl[a]], zb = layerIndex[rcl[b]];
      za = za === undefined ? 999 : za; zb = zb === undefined ? 999 : zb;
      return za - zb || (rcl[a] < rcl[b] ? -1 : 1);
    });
    var h = "<div class=\"sub\">Net resistors (class, count)</div>";
    items.forEach(function (c) {
      if (S.classOn[rcl[c]] === undefined) { S.classOn[rcl[c]] = true; }
      h += "<label class=\"lay\"><input type=\"checkbox\" data-cls=\"" +
        esc(rcl[c]) + "\"" + (S.classOn[rcl[c]] ? " checked" : "") + "> " +
        esc(rcl[c]) + "<span class=\"z\">" + used[c] + "</span></label>";
    });
    if (DATA.structure) {
      h += "<div class=\"sub\">Structure layers (z um)</div>";
      DATA.structure.layers.forEach(function (l, k) {
        if (S.stOn[k] === undefined) { S.stOn[k] = true; }
        h += "<label class=\"lay\"><input type=\"checkbox\" data-st=\"" + k +
          "\"" + (S.stOn[k] ? " checked" : "") + "> " + esc(l.name) +
          "<span class=\"z\">" + (l.zb === null ? "?" : fmt(l.zb, 3) + "-" +
          fmt(l.zt, 3)) + "</span></label>";
      });
    }
    $("layers").innerHTML = h;
    $("layers").querySelectorAll("input").forEach(function (cb) {
      cb.addEventListener("change", function () {
        if (cb.dataset.cls !== undefined) {
          S.classOn[cb.dataset.cls] = cb.checked; rebuildVisible();
        } else {
          S.stOn[+cb.dataset.st] = cb.checked; applyVisibility();
        }
        render();
      });
    });
  }
  function setAllLayers(on) {
    Object.keys(S.classOn).forEach(function (k) { S.classOn[k] = on; });
    Object.keys(S.stOn).forEach(function (k) { S.stOn[k] = on; });
    $("layers").querySelectorAll("input").forEach(function (cb) { cb.checked = on; });
    rebuildVisible(); applyVisibility(); render();
  }

  // ---------------------------------------------------------- instances
  function rebuildVisible() {
    if (!geom || !elemMesh) { return; }
    var rcl = ds().rclasses, n = geom.n, k = 0, thr = S.thr * vmax;
    var bb = geom.bb, wmin = 0.0015 * Math.max(bb[3] - bb[0], bb[4] - bb[1]);
    vis = [];
    for (var i = 0; i < n; i++) {
      if (!S.classOn[rcl[geom.cls[i]]]) { continue; }
      if (S.thr > 0 && values[i] < thr) { continue; }
      vis.push(i);
      var w = Math.max(geom.w[i] * (geom.kind[i] ? 1.5 : 1), wmin) * S.ws;
      if (geom.vert[i]) {
        tmpV.set(geom.cx[i], geom.cy[i], geom.cz[i]);
        tmpQ.identity();
        tmpS.set(w, w, Math.max(geom.h[i], 1e-6));
      } else {
        tmpV.set(geom.cx[i], geom.cy[i], geom.cz[i]);
        tmpQ.setFromAxisAngle(zAxis, geom.ang[i]);
        tmpS.set(Math.max(geom.len[i] + (geom.kind[i] ? 0 : w * 0.5), w * 0.5),
          w, geom.h[i]);
      }
      tmpM.compose(tmpV, tmpQ, tmpS);
      elemMesh.setMatrixAt(k, tmpM);
      k++;
    }
    elemMesh.count = k;
    elemMesh.instanceMatrix.needsUpdate = true;
    if (k) { elemMesh.computeBoundingSphere(); }
    recolor();
    updatePins();
  }
  function recolor() {
    if (!elemMesh || !geom) { return; }
    var neutral = new T3.Color(cssv("--neutral"));
    var one = new T3.Color(cssv("--series-1"));
    for (var k = 0; k < vis.length; k++) {
      var i = vis[k];
      if (S.metric === "one") { tmpC.copy(one); }
      else if (S.metric === "neck" && !geom.neck[i]) { tmpC.copy(neutral); }
      else if (values[i] <= 0 && S.metric !== "neck") { tmpC.copy(neutral); }
      else {
        rampAt(S.metric === "neck" ? 1 : norm(values[i], vmax), rgb);
        tmpC.setRGB(rgb[0], rgb[1], rgb[2]);
      }
      elemMesh.setColorAt(k, tmpC);
    }
    if (elemMesh.instanceColor) { elemMesh.instanceColor.needsUpdate = true; }
    if (nodePts) {
      var col = nodePts.geometry.attributes.color;
      for (var j = 0; j < col.count; j++) {
        if (nvalues) {
          rampAt(norm(nvalues[j], nvmax), rgb);
          col.setXYZ(j, rgb[0], rgb[1], rgb[2]);
        } else {
          col.setXYZ(j, neutral.r, neutral.g, neutral.b);
        }
      }
      col.needsUpdate = true;
    }
    updatePins();
  }
  function applyVisibility() {
    if (elemMesh) { elemMesh.visible = $("show-el").checked; }
    if (nodePts) { nodePts.visible = $("show-nodes").checked; }
    if (pinMesh) { pinMesh.visible = $("show-pins").checked; }
    if (stGroup) {
      stGroup.visible = $("show-st").checked;
      stLayers.forEach(function (l, k) {
        l.meshes.forEach(function (m) { m.visible = !!S.stOn[k]; });
      });
    }
  }
  function update() {
    if (!curNet || !geom) { return; }
    computeValues();
    rebuildVisible();
    recolorStructure();
    applyVisibility();
    legend();
    render();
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
    var li = arr(st, "l", "u2"), x1 = arr(st, "x1"), y1 = arr(st, "y1"),
      z1 = arr(st, "z1"), x2 = arr(st, "x2"), y2 = arr(st, "y2"),
      z2 = arr(st, "z2");
    var per = [];
    for (i = 0; i < L; i++) { per.push([]); }
    for (i = 0; i < st.nbox; i++) { per[li[i]].push(i); }
    var polysPer = [];
    for (i = 0; i < L; i++) { polysPer.push([]); }
    st.polys.forEach(function (p, k) { polysPer[p.l].push(k); });
    var op = +$("st-op").value;
    for (var l = 0; l < L; l++) {
      var entry = { boxes: per[l], polys: polysPer[l], meshes: [] };
      if (per[l].length) {
        var mat = new T3.MeshLambertMaterial({ color: 0xffffff,
          transparent: true, opacity: op, depthWrite: false });
        mat.clippingPlanes = planes;
        var im = new T3.InstancedMesh(boxGeo, mat, per[l].length);
        per[l].forEach(function (b, k) {
          tmpV.set(0.5 * (x1[b] + x2[b]), 0.5 * (y1[b] + y2[b]), 0.5 * (z1[b] + z2[b]));
          tmpS.set(Math.max(x2[b] - x1[b], 1e-6), Math.max(y2[b] - y1[b], 1e-6),
            Math.max(z2[b] - z1[b], 1e-6));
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
          var g = new T3.ExtrudeGeometry(sh, { depth: Math.max(p.z2 - p.z1, 1e-6),
            bevelEnabled: false });
          g.translate(0, 0, p.z1);
          if (g.index) { g = g.toNonIndexed(); }
          if (g.attributes.uv) { g.deleteAttribute("uv"); }
          var cnt = g.attributes.position.count;
          ranges.push([off, cnt]);
          off += cnt;
          geos.push(g);
        });
        var merged = T3.mergeGeometries(geos, false);
        merged.setAttribute("color", new T3.BufferAttribute(
          new Float32Array(merged.attributes.position.count * 3), 3));
        var pmat = new T3.MeshLambertMaterial({ vertexColors: true,
          transparent: true, opacity: op, depthWrite: false,
          side: T3.DoubleSide });
        pmat.clippingPlanes = planes;
        var pm = new T3.Mesh(merged, pmat);
        pm.userData = { layer: l, kind: "poly", ranges: ranges,
          ids: polysPer[l] };
        stGroup.add(pm);
        entry.meshes.push(pm);
        entry.polyMesh = pm;
      }
      stLayers.push(entry);
    }
  }
  function recolorStructure() {
    if (!stGroup) { return; }
    var st = DATA.structure, nb = st.nbox;
    var greys = isDark() ? GREYS_D : GREYS_L;
    var heat = null, hmax = 0;
    if ($("st-mode").value === "heat" && geom && values && S.metric !== "one") {
      heat = new Float32Array(nb + st.polys.length);
      for (var k = 0; k < vis.length; k++) {
        var i = vis[k], s = geom.shape[i];
        if (s >= 0 && values[i] > 0) { heat[s] += values[i]; }
      }
      for (var j = 0; j < heat.length; j++) { if (heat[j] > hmax) { hmax = heat[j]; } }
      if (!(hmax > 0)) { heat = null; }
    }
    var neutral = new T3.Color(cssv("--neutral"));
    stLayers.forEach(function (e, l) {
      var base = new T3.Color(greys[l % greys.length]);
      if (e.boxMesh) {
        e.boxes.forEach(function (b, k) {
          var c = base;
          if (heat) {
            if (heat[b] > 0) {
              rampAt(norm(heat[b], hmax), rgb); tmpC.setRGB(rgb[0], rgb[1], rgb[2]);
              c = tmpC;
            } else { c = neutral; }
          }
          e.boxMesh.setColorAt(k, c);
        });
        e.boxMesh.instanceColor.needsUpdate = true;
      }
      if (e.polyMesh) {
        var col = e.polyMesh.geometry.attributes.color;
        var u = e.polyMesh.userData;
        u.ids.forEach(function (pk, q) {
          var c = base;
          if (heat) {
            var hv = heat[nb + pk];
            if (hv > 0) {
              rampAt(norm(hv, hmax), rgb); tmpC.setRGB(rgb[0], rgb[1], rgb[2]);
              c = tmpC;
            } else { c = neutral; }
          }
          var r = u.ranges[q];
          for (var t = r[0]; t < r[0] + r[1]; t++) { col.setXYZ(t, c.r, c.g, c.b); }
        });
        col.needsUpdate = true;
      }
    });
  }

  // ---------------------------------------------------------- clip / view
  function sceneBox() {
    var bb = geom ? geom.bb.slice() : [0, 0, 0, 1, 1, 1];
    return bb;
  }
  var stBox = null;
  function structureBox() {
    var st = DATA.structure;
    if (!st || stBox) { return stBox; }
    var bb = [1e30, 1e30, 1e30, -1e30, -1e30, -1e30], i;
    var x1 = arr(st, "x1"), y1 = arr(st, "y1"), z1 = arr(st, "z1"),
      x2 = arr(st, "x2"), y2 = arr(st, "y2"), z2 = arr(st, "z2");
    for (i = 0; i < st.nbox; i++) {
      bb[0] = Math.min(bb[0], x1[i]); bb[1] = Math.min(bb[1], y1[i]); bb[2] = Math.min(bb[2], z1[i]);
      bb[3] = Math.max(bb[3], x2[i]); bb[4] = Math.max(bb[4], y2[i]); bb[5] = Math.max(bb[5], z2[i]);
    }
    st.polys.forEach(function (p) {
      for (var q = 0; q < p.v.length; q += 2) {
        bb[0] = Math.min(bb[0], p.v[q]); bb[3] = Math.max(bb[3], p.v[q]);
        bb[1] = Math.min(bb[1], p.v[q + 1]); bb[4] = Math.max(bb[4], p.v[q + 1]);
      }
      bb[2] = Math.min(bb[2], p.z1); bb[5] = Math.max(bb[5], p.z2);
    });
    stBox = bb[0] < bb[3] ? bb : null;
    return stBox;
  }
  function resetClip() {
    var bb = sceneBox(), sb = structureBox();
    if (sb) {
      for (var q = 0; q < 3; q++) { bb[q] = Math.min(bb[q], sb[q]); bb[q + 3] = Math.max(bb[q + 3], sb[q + 3]); }
    }
    var st = DATA.structure;
    var pad = Math.max(bb[3] - bb[0], bb[4] - bb[1]) * 0.05 + 1e-3;
    S.clip = { x: [bb[0] - pad, bb[3] + pad], y: [bb[1] - pad, bb[4] + pad],
      z: [Math.min(bb[2], 0) - 0.1, bb[5] + 0.5] };
    if (st && st.layers.length) {
      st.layers.forEach(function (l) {
        if (l.zt !== null) { S.clip.z[1] = Math.max(S.clip.z[1], l.zt + 0.01); }
        if (l.zb !== null) { S.clip.z[0] = Math.min(S.clip.z[0], l.zb - 0.01); }
      });
    }
    var h = "";
    ["x", "y", "z"].forEach(function (a) {
      h += "<div class=\"cl\"><span>" + a + "</span><input type=\"number\" step=\"any\" id=\"c-" + a +
        "0\" value=\"" + fmt(S.clip[a][0], 6) + "\"><input type=\"number\" step=\"any\" id=\"c-" + a +
        "1\" value=\"" + fmt(S.clip[a][1], 6) + "\"></div>";
    });
    $("clip").innerHTML = h;
    $("clip").querySelectorAll("input").forEach(function (inp) {
      inp.addEventListener("change", function () {
        var a = inp.id.charAt(2), k = +inp.id.charAt(3);
        S.clip[a][k] = +inp.value; updateClip(); render();
      });
    });
    updateClip();
    render();
  }
  function updateClip() {
    if (!S.clip) { return; }
    var c = S.clip, zs = S.zs;
    planes[0].normal.set(1, 0, 0); planes[0].constant = -c.x[0];
    planes[1].normal.set(-1, 0, 0); planes[1].constant = c.x[1];
    planes[2].normal.set(0, 1, 0); planes[2].constant = -c.y[0];
    planes[3].normal.set(0, -1, 0); planes[3].constant = c.y[1];
    planes[4].normal.set(0, 0, 1); planes[4].constant = -c.z[0] * zs;
    planes[5].normal.set(0, 0, -1); planes[5].constant = c.z[1] * zs;
  }
  function fitView(mode) {
    var bb = sceneBox();
    var cx = 0.5 * (bb[0] + bb[3]), cy = 0.5 * (bb[1] + bb[4]),
      cz = 0.5 * (bb[2] + bb[5]) * S.zs;
    var size = Math.max(bb[3] - bb[0], bb[4] - bb[1], (bb[5] - bb[2]) * S.zs, 1e-3);
    var d = size * 1.15;
    controls.target.set(cx, cy, cz);
    if (mode === "top") { camera.position.set(cx, cy - d * 1e-3, cz + d); }
    else if (mode === "front") { camera.position.set(cx, cy - d, cz); }
    else if (mode === "side") { camera.position.set(cx + d, cy, cz); }
    else { camera.position.set(cx - d * 0.6, cy - d * 0.9, cz + d * 0.7); }
    camera.near = size * 1e-4;
    camera.far = size * 100;
    camera.updateProjectionMatrix();
    controls.update();
    render();
  }

  // ---------------------------------------------------------- legend
  function legend() {
    var unit = S.unit, top = vmax * S.cmax, h = "";
    h += "<div class=\"lt\">" + esc(S.label) + (unit && unit !== "flag" ? " (" + esc(unit) + ")" : "") + "</div>";
    if (S.metric !== "one" && S.metric !== "neck") {
      var stops = [], i;
      for (i = 0; i <= 10; i++) {
        rampAt(i / 10, rgb);
        stops.push("rgb(" + Math.round(rgb[0] * 255) + "," + Math.round(rgb[1] * 255) + "," +
          Math.round(rgb[2] * 255) + ")");
      }
      h += "<div class=\"bar\" style=\"background:linear-gradient(90deg," + stops.join(",") + ")\"></div>";
      var lo = S.scale === "log" ? top * 1e-3 : 0;
      var mid = S.scale === "log" ? Math.sqrt(lo * top) : top / 2;
      h += "<div class=\"ticks\"><span>" + fv(lo) + "</span><span>" + fv(mid) +
        "</span><span>" + fv(top) + (S.cmax < 1 ? "+" : "") + "</span></div>";
      if (S.share) {
        h += "<div class=\"keys\">total " + fmt(S.share, 4) + " " + esc(unit) +
          "; max element " + pct(vmax / S.share) + "</div>";
      }
      if (vmin < -1e-6 * vmax) {
        h += "<div class=\"keys\">some elements are negative (mesh): min " + fv(vmin) + ", shown grey</div>";
      }
    }
    var nmet = $("sel-nmetric");
    if (S.nmetric !== "none" && nvalues) {
      h += "<div class=\"keys\">nodes: " + esc(nmet.options[nmet.selectedIndex].text) +
        ", max " + fmt(nvmax, 3) + "</div>";
    }
    h += "<div class=\"keys\"><i style=\"background:" + cssv("--series-2") + "\"></i>driver" +
      "<i style=\"background:" + cssv("--series-3") + "\"></i>sink" +
      "<i style=\"background:" + cssv("--neutral") + "\"></i>zero / no data</div>";
    $("legend").innerHTML = h;
    function fv(v) { return unit === "share" ? pct(v) : fmt(v, 3); }
  }

  // ---------------------------------------------------------- picking
  var ray = new T3.Raycaster(), mouse = new T3.Vector2(), moveReq = false, lastEv = null;
  function pick(ev) {
    var r = renderer.domElement.getBoundingClientRect();
    mouse.x = ((ev.clientX - r.left) / r.width) * 2 - 1;
    mouse.y = -((ev.clientY - r.top) / r.height) * 2 + 1;
    ray.setFromCamera(mouse, camera);
    ray.params.Points.threshold = (curNet && curNet.elems ? curNet.elems.dflt_w : 0.05) * 2;
    var objs = [];
    if (elemMesh && elemMesh.visible) { objs.push(elemMesh); }
    if (nodePts && nodePts.visible) { objs.push(nodePts); }
    if (stGroup && stGroup.visible) {
      stGroup.children.forEach(function (m) { if (m.visible) { objs.push(m); } });
    }
    var hits = ray.intersectObjects(objs, false);
    for (var i = 0; i < hits.length; i++) {
      var h = hits[i];
      if (!clipOk(h.point)) { continue; }
      return h;
    }
    return null;
  }
  function clipOk(p) {
    var c = S.clip;
    if (!c) { return true; }
    var z = p.z;
    return p.x >= c.x[0] && p.x <= c.x[1] && p.y >= c.y[0] && p.y <= c.y[1] &&
      z >= c.z[0] * S.zs && z <= c.z[1] * S.zs;
  }
  function describe(h) {
    if (!h) { return null; }
    if (h.object === elemMesh) {
      return elemInfo(vis[h.instanceId]);
    }
    if (h.object === nodePts) {
      var nd = curNet.nodes, i = h.index;
      var names = nd._names || (nd._names = nd.names.split("\n"));
      var rows = [["node", names[i]], ["x, y", fmt(arr(nd, "x")[i], 6) + ", " + fmt(arr(nd, "y")[i], 6)],
        ["capacitance", fmt(arr(nd, "c")[i], 4) + " fF"]];
      if (nvalues) { rows.push(["node value", fmt(nvalues[i], 4)]); }
      return { title: "Node", rows: rows };
    }
    var u = h.object.userData, st = DATA.structure, lay = st.layers[u.layer];
    var sid;
    if (u.kind === "box") { sid = stLayers[u.layer].boxes[h.instanceId]; }
    else {
      var vi = h.face ? h.face.a : 0;
      for (var q = 0; q < u.ranges.length; q++) {
        if (vi >= u.ranges[q][0] && vi < u.ranges[q][0] + u.ranges[q][1]) { sid = st.nbox + u.ids[q]; break; }
      }
    }
    var rows2 = [["layer", lay.name + " (id " + lay.id + ")"]];
    if (u.kind === "box") {
      var b = sid;
      rows2.push(["x", fmt(arr(st, "x1")[b], 6) + " .. " + fmt(arr(st, "x2")[b], 6)]);
      rows2.push(["y", fmt(arr(st, "y1")[b], 6) + " .. " + fmt(arr(st, "y2")[b], 6)]);
      rows2.push(["z", fmt(arr(st, "z1")[b], 4) + " .. " + fmt(arr(st, "z2")[b], 4)]);
      rows2.push(["width", fmt(Math.min(arr(st, "x2")[b] - arr(st, "x1")[b], arr(st, "y2")[b] - arr(st, "y1")[b]), 4) + " um"]);
    }
    if (geom) {
      var cnt = 0, sum = 0;
      for (var k = 0; k < vis.length; k++) {
        if (geom.shape[vis[k]] === sid) { cnt++; sum += values[vis[k]]; }
      }
      rows2.push(["resistors of this net", cnt]);
      if (cnt) { rows2.push(["sum of colour value", fmt(sum, 4) + " " + S.unit]); }
    }
    return { title: "Structure shape", rows: rows2 };
  }
  function elemInfo(i) {
    var g = geom, rcl = ds().rclasses, d = curDet(), a = curArc(), p = curNet.powerres;
    var rows = [["resistor", g.names[i]], ["class", rcl[g.cls[i]] + (g.kind[i] ? " (via)" : "")],
      ["R", fmt(g.R[i], 4) + " ohm"]];
    if (curNet.elems.C) { rows.push(["capacitance here", fmt(arr(curNet.elems, "C")[i], 4) + " fF"]); }
    if (!g.kind[i]) {
      rows.push(["length", fmt(g.L[i], 4) + " um"]);
      if (g.L[i] > 1e-4) { rows.push(["R per length", fmt(g.R[i] / g.L[i], 4) + " ohm/um"]); }
      rows.push(["drawn width", fmt(g.w[i], 3) + " um" + (g.shape[i] >= 0 ? " (structure)" : " (default)")]);
    }
    rows.push(["from", fmt(g.x1[i], 6) + ", " + fmt(g.y1[i], 6)]);
    rows.push(["to", fmt(g.x2[i], 6) + ", " + fmt(g.y2[i], 6)]);
    if (d) {
      var cr = arr(d, "cr")[i], rr = arr(d, "rr")[i], cu = arr(d, "cur")[i];
      rows.push(["sink", d.name]);
      rows.push(["delay contribution", fmt(cr, 4) + " ps (" + pct(cr / d.T) + ")"]);
      rows.push(["Reff contribution", fmt(rr, 4) + " ohm (" + pct(rr / d.reff) + ")"]);
      rows.push(["current share", pct(cu)]);
      rows.push(["dT/dR", fmt(cr / g.R[i], 4) + " ps/ohm"]);
      if (d.cc) {
        var cc = arr(d, "cc")[i];
        rows.push(["capacitance delay here", fmt(cc, 4) + " ps (" + pct(cc / d.T) + ")"]);
      }
    }
    if (a) { rows.push(["max share (all sinks)", pct(arr(a, "env")[i])]); }
    if (!a && p && p.ok) {
      rows.push(["IR share", pct(arr(p, "ir_share")[i])]);
      rows.push(["current per 1 A", fmt(arr(p, "ir_cur")[i], 4)]);
    }
    if (g.neck[i]) {
      (curNet.necks || []).forEach(function (n) {
        if (n.view === i) {
          rows.push(["candidate", n.kind + (n.ratio ? " (x" + fmt(n.ratio, 3) + " of layer median)" : "")]);
        }
      });
    }
    return { title: "Resistor", rows: rows };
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
      var info = describe(pick(lastEv));
      var tip = $("hover");
      if (!info) { tip.style.display = "none"; return; }
      tip.innerHTML = table({ title: info.title, rows: info.rows.slice(0, 7) });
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
    var info = describe(pick(ev));
    var el = $("info");
    if (!info) { el.style.display = "none"; return; }
    el.innerHTML = table(info) + "<div class=\"row\" style=\"margin-top:6px\"><button id=\"info-close\">close</button></div>";
    el.style.display = "block";
    $("info-close").addEventListener("click", function () { el.style.display = "none"; });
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
    $("r-necks").innerHTML = tbl(["element", "class", "kind", "R ohm", "len um", "x median", "width um", "delay", "Reff", "current", "x", "y"],
      (n.necks || []).map(function (k) {
        return [k.name, k["class"], k.kind, fmt(k.R, 4), fmt(k.length, 3), fmt(k.ratio, 3), fmt(k.width, 3),
          pct(k.delay_share), pct(k.reff_share), pct(k.current_share), fmt(k.x1, 6), fmt(k.y1, 6)];
      }), { left: 3 });
    $("r-sinks").innerHTML = tbl(["sink", "Elmore ps", "D2M ps", "Reff ohm", ""],
      a.sinks.slice(0, 500).map(function (s) { return [s.name, fmt(s.T, 4), fmt(s.d2m, 4), fmt(s.reff, 4), s.open ? "OPEN" : ""]; }));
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
  function renderSummary() {
    var h = "";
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
    setupSelectors();
    if (!nets3d().length) {
      $("msg").textContent = "No net of this dataset is in the 3D view (no coordinates, or not selected).";
    }
    loadNet();
  } catch (err) {
    $("msg").textContent = "3D view not available: " + err.message;
    if (window.console) { console.error(err); }
  }
}());
