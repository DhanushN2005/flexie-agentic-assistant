"""Flexie's own 3D viewer: one self-contained HTML file per model, opened in the browser.

No external library and no network: raw WebGL, each part embedded once as base64 vertices + triangle indices
(normals are worked out in the browser, so the file stays small). Controls:
drag = rotate, wheel / pinch = zoom, right-drag or shift-drag = pan, double-click = reset; buttons for spin,
reset, solid / wireframe / x-ray, part labels, light / dark background, screenshot (PNG) and fullscreen. The legend
lists every part with its colour; clicking one hides or shows it. Download links point at the model's OBJ and STL.

Only data that :func:`core.modeling3d.validate_spec` already cleaned goes into the page, and the JSON is written
with ``<`` escaped so nothing in it can close the script tag.
"""
from __future__ import annotations

import base64
import json
import os
import re

import numpy as np

from core import modeling3d as m3d


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a, dtype="<f4").tobytes()).decode("ascii")


def _payload(name: str, meshes: list, res: dict, info: dict | None = None) -> dict:
    """meshes: (part name, colour, vertices, faces[, extras]) - extras may hold label / group / nolabel."""
    parts = []
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    tris = 0
    for pname, color, v, f, *rest in meshes:
        extra = rest[0] if rest else {}
        lo, hi = np.minimum(lo, v.min(0)), np.maximum(hi, v.max(0))
        tris += len(f)
        item = {"name": pname, "color": color, "v": _b64(v),
                "f": base64.b64encode(np.ascontiguousarray(f, dtype="<u4").tobytes()).decode("ascii"),
                "center": [round(float(x), 4) for x in v.mean(0)]}
        for key in ("label", "group", "nolabel"):
            if extra.get(key):
                item[key] = extra[key]
        parts.append(item)
    out = {"name": name, "parts": parts, "min": lo.round(4).tolist(), "max": hi.round(4).tolist(),
           "triangles": res.get("triangles", tris), "obj": os.path.basename(res.get("obj", "")),
           "stl": os.path.basename(res.get("stl", ""))}
    if info:
        out["info"] = info
    return out


def scene_payload(spec: dict, res: dict) -> dict:
    spec = m3d.validate_spec(spec)
    meshes = [(p["name"], p["color"], *m3d.build_part(p), p) for p in spec["parts"]]
    return _payload(spec["name"], meshes, res, spec.get("info"))


def _write(payload: dict, path: str) -> str:
    data = json.dumps(payload, separators=(",", ":")).replace("<", "\\u003c")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_PAGE.replace("/*__SCENE__*/null", data, 1))
    return path


def publish_live(html_path: str) -> None:
    """Tell open viewer tabs (pages in the same folder) to show ``html_path`` now: writes flexie_live.js."""
    import time as _time
    from pathlib import Path
    data = json.dumps({"v": int(_time.time() * 1000), "page": Path(html_path).resolve().as_uri()})
    tmp = os.path.join(os.path.dirname(html_path), "flexie_live.js.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(f"window.__FLEXIE_LIVE = {data};\n")
    os.replace(tmp, os.path.join(os.path.dirname(html_path), "flexie_live.js"))


def write_viewer(spec: dict, res: dict) -> str:
    """Write <model>.html next to the OBJ and return its path."""
    return _write(scene_payload(spec, res), os.path.splitext(res["obj"])[0] + ".html")


_HEXC = re.compile(r"^#[0-9a-f]{6}$")


def viewer_from_obj(obj_path: str) -> str:
    """Build the viewer for an OBJ Flexie saved earlier (groups 'o', 'usemtl', 'v', triangle 'f' lines)."""
    colors: dict[str, str] = {}
    mtl = os.path.splitext(obj_path)[0] + ".mtl"
    if os.path.isfile(mtl):
        cur = None
        for line in open(mtl, encoding="utf-8", errors="ignore"):
            bits = line.split()
            if bits[:1] == ["newmtl"] and len(bits) > 1:
                cur = bits[1]
            elif bits[:1] == ["Kd"] and cur and len(bits) >= 4:
                try:
                    colors[cur] = "#" + "".join(f"{max(0, min(255, round(float(x) * 255))):02x}" for x in bits[1:4])
                except ValueError:
                    pass
    verts: list[list[float]] = []
    groups: list[list] = []                                    # [name, colour, [faces]]
    name, color = "part", "#b0b0b0"
    for line in open(obj_path, encoding="utf-8", errors="ignore"):
        bits = line.split()
        if not bits:
            continue
        if bits[0] == "v" and len(bits) >= 4:
            verts.append([float(x) for x in bits[1:4]])
        elif bits[0] == "o" and len(bits) > 1:
            name = re.sub(r"[^\w\-]", "_", bits[1])[:40]
            groups.append([name, color, []])
        elif bits[0] == "usemtl" and len(bits) > 1:
            color = colors.get(bits[1], "#b0b0b0")
            if groups:
                groups[-1][1] = color
        elif bits[0] == "f" and len(bits) >= 4:
            if not groups:
                groups.append([name, color, []])
            idx = [int(b.split("/")[0]) - 1 for b in bits[1:]]
            for k in range(1, len(idx) - 1):                   # fan-triangulate polygons
                groups[-1][2].append([idx[0], idx[k], idx[k + 1]])
    if not verts or not any(g[2] for g in groups):
        raise m3d.SpecError("that OBJ file has no faces")
    v_all = np.array(verts, float)
    meshes = []
    for gname, gcolor, faces in groups:
        if not faces:
            continue
        f = np.array(faces, int)
        used = np.unique(f)
        remap = {int(o): i for i, o in enumerate(used)}
        meshes.append((gname, gcolor if _HEXC.match(gcolor) else "#b0b0b0", v_all[used],
                       np.vectorize(remap.get)(f)))
    stl = os.path.splitext(obj_path)[0] + ".stl"
    res = {"obj": obj_path, "stl": stl if os.path.isfile(stl) else ""}
    title = os.path.splitext(os.path.basename(obj_path))[0].replace("_", " ")
    return _write(_payload(title, meshes, res), os.path.splitext(obj_path)[0] + ".html")


_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' file:; style-src 'unsafe-inline'; img-src data: blob:;">
<title>Flexie 3D Viewer</title>
<style>
  :root { --bg1:#0f1220; --bg2:#1c2140; --panel:rgba(20,24,44,.78); --ink:#e8ebff; --muted:#9aa3c7; --line:rgba(255,255,255,.08); --accent:#7c8cff; }
  body.light { --bg1:#eef1f8; --bg2:#d9dfee; --panel:rgba(255,255,255,.85); --ink:#1b1f33; --muted:#5b6380; --line:rgba(0,0,0,.08); --accent:#4656e0; }
  * { box-sizing:border-box; }
  html, body { margin:0; height:100%; overflow:hidden; font:14px/1.4 "Segoe UI", system-ui, sans-serif; color:var(--ink);
               background:radial-gradient(ellipse at 50% 30%, var(--bg2), var(--bg1)); }
  #stage { position:fixed; inset:0; width:100%; height:100%; display:block; cursor:grab; touch-action:none; }
  #stage:active { cursor:grabbing; }
  .panel { position:fixed; background:var(--panel); backdrop-filter:blur(10px); border:1px solid var(--line); border-radius:14px; }
  header { top:14px; left:14px; padding:12px 16px; max-width:min(420px, 60vw); }
  header h1 { margin:0; font-size:18px; font-weight:600; letter-spacing:.2px; }
  header .sub { color:var(--muted); font-size:12px; margin-top:2px; }
  .stats { display:flex; gap:14px; margin-top:8px; font-size:12px; color:var(--muted); }
  .stats b { color:var(--ink); font-weight:600; }
  #tools { top:14px; right:14px; padding:8px; display:flex; flex-wrap:wrap; gap:6px; max-width:330px; justify-content:flex-end; }
  button, select { font:inherit; font-size:12.5px; color:var(--ink); background:transparent; border:1px solid var(--line);
                   border-radius:9px; padding:6px 10px; cursor:pointer; }
  button:hover, select:hover { border-color:var(--accent); }
  button.on { background:var(--accent); border-color:var(--accent); color:#fff; }
  select option { color:#111; }
  #legend { bottom:14px; left:14px; padding:10px 12px; max-height:42vh; overflow:auto; min-width:190px; }
  #legend h2 { margin:0 0 6px; font-size:12px; color:var(--muted); font-weight:600; text-transform:uppercase; letter-spacing:.6px; }
  .item { display:flex; align-items:center; gap:8px; padding:3px 4px; border-radius:6px; cursor:pointer; user-select:none; }
  .item:hover { background:var(--line); }
  .item.off { opacity:.35; text-decoration:line-through; }
  .sw { width:12px; height:12px; border-radius:3px; border:1px solid rgba(255,255,255,.45); flex:none; }
  body.light .sw { border-color:rgba(0,0,0,.3); }
  #files { bottom:14px; right:14px; padding:8px 10px; display:flex; gap:8px; align-items:center; font-size:12px; color:var(--muted); }
  #files a { color:var(--accent); text-decoration:none; }
  #tip { position:fixed; bottom:16px; left:50%; transform:translateX(-50%); color:var(--muted); font-size:12px; pointer-events:none; }
  .label { position:fixed; transform:translate(-50%,-140%); font-size:11px; padding:1px 5px; border-radius:6px;
           background:var(--panel); border:1px solid var(--line); pointer-events:none; white-space:nowrap; }
  #err { position:fixed; inset:0; display:none; align-items:center; justify-content:center; text-align:center; padding:40px; }
</style>
</head>
<body>
<canvas id="stage"></canvas>
<header class="panel">
  <h1 id="title">3D model</h1>
  <div class="sub">Made by Flexie</div>
  <div class="stats"><span><b id="st-parts">0</b> parts</span><span><b id="st-tris">0</b> triangles</span><span id="st-size"></span></div>
</header>
<div id="tools" class="panel">
  <button id="spin-btn" class="on" title="Spin">Spin</button>
  <button id="reset-btn" title="Reset view (or double-click)">Reset</button>
  <select id="style-sel" title="Draw style"><option value="solid">Solid</option><option value="wire">Wireframe</option><option value="xray">X-ray</option></select>
  <button id="label-btn" title="Part labels">Labels</button>
  <button id="bg-btn" title="Light or dark background">Background</button>
  <button id="shot-btn" title="Save a PNG screenshot">Screenshot</button>
  <button id="full-btn" title="Fullscreen">Fullscreen</button>
</div>
<div id="legend" class="panel"><h2>Parts</h2><div id="legend-list"></div></div>
<div id="files" class="panel">Files: <a id="dl-obj" download>OBJ</a><a id="dl-stl" download>STL (print)</a></div>
<div id="tip">drag to rotate &middot; scroll to zoom &middot; right-drag to pan &middot; double-click to reset</div>
<div id="labels"></div>
<div id="err"><div><h2>WebGL is not available</h2><p>Open the OBJ file in a 3D app instead.</p></div></div>
<script>
"use strict";
const SCENE = /*__SCENE__*/null;
const $ = (id) => document.getElementById(id);
const canvas = $("stage");
const gl = canvas.getContext("webgl", { antialias: true, preserveDrawingBuffer: true, premultipliedAlpha: false });
if (!gl) { $("err").style.display = "flex"; throw new Error("no webgl"); }
gl.getExtension("OES_element_index_uint");

// ---------- shaders ----------
const VS = `attribute vec3 aPos; attribute vec3 aNrm; uniform mat4 uMVP; uniform mat4 uModel;
varying vec3 vN; varying vec3 vP;
void main(){ vN = mat3(uModel) * aNrm; vec4 p = uModel * vec4(aPos,1.0); vP = p.xyz; gl_Position = uMVP * vec4(aPos,1.0); }`;
const FS = `precision mediump float; varying vec3 vN; varying vec3 vP; uniform vec3 uColor; uniform vec3 uEye;
uniform float uAlpha; uniform float uFlat;
void main(){
  vec3 n = normalize(vN); vec3 v = normalize(uEye - vP); if (dot(n,v) < 0.0) n = -n;
  vec3 l1 = normalize(vec3(0.5,0.9,0.6)); vec3 l2 = normalize(vec3(-0.6,0.3,-0.7));
  float d = max(dot(n,l1),0.0)*0.75 + max(dot(n,l2),0.0)*0.25;
  float s = pow(max(dot(n, normalize(l1+v)),0.0), 48.0) * 0.35;
  float rim = pow(1.0 - max(dot(n,v),0.0), 3.0) * 0.18;
  vec3 c = uColor * (0.28 + d) + vec3(s + rim);
  c = mix(c, uColor, uFlat);
  gl_FragColor = vec4(c, uAlpha);
}`;
function shader(type, src) { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; }
const prog = gl.createProgram();
gl.attachShader(prog, shader(gl.VERTEX_SHADER, VS)); gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FS));
gl.linkProgram(prog); gl.useProgram(prog);
const loc = { aPos: gl.getAttribLocation(prog, "aPos"), aNrm: gl.getAttribLocation(prog, "aNrm"),
  uMVP: gl.getUniformLocation(prog, "uMVP"), uModel: gl.getUniformLocation(prog, "uModel"),
  uColor: gl.getUniformLocation(prog, "uColor"), uEye: gl.getUniformLocation(prog, "uEye"),
  uAlpha: gl.getUniformLocation(prog, "uAlpha"), uFlat: gl.getUniformLocation(prog, "uFlat") };

// ---------- math ----------
function persp(fov, asp, n, f) { const t = 1/Math.tan(fov/2), r = 1/(n-f);
  return [t/asp,0,0,0, 0,t,0,0, 0,0,(n+f)*r,-1, 0,0,2*n*f*r,0]; }
function mul(a, b) { const o = new Array(16).fill(0);
  for (let c=0;c<4;c++) for (let r=0;r<4;r++) for (let k=0;k<4;k++) o[c*4+r] += a[k*4+r]*b[c*4+k]; return o; }
function lookAt(e, t, u) { const z = norm(sub(e,t)), x = norm(cross(u,z)), y = cross(z,x);
  return [x[0],y[0],z[0],0, x[1],y[1],z[1],0, x[2],y[2],z[2],0, -dot(x,e),-dot(y,e),-dot(z,e),1]; }
const sub=(a,b)=>[a[0]-b[0],a[1]-b[1],a[2]-b[2]], add=(a,b)=>[a[0]+b[0],a[1]+b[1],a[2]+b[2]];
const scl=(a,s)=>[a[0]*s,a[1]*s,a[2]*s], dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const norm=(a)=>{ const l=Math.hypot(a[0],a[1],a[2])||1; return [a[0]/l,a[1]/l,a[2]/l]; };
const IDENT = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1];
const hex = (h) => [parseInt(h.slice(1,3),16)/255, parseInt(h.slice(3,5),16)/255, parseInt(h.slice(5,7),16)/255];
function bytes(b64) { const bin = atob(b64), u = new Uint8Array(bin.length); for (let i=0;i<bin.length;i++) u[i]=bin.charCodeAt(i);
  return u.buffer; }
// Expand an indexed mesh into triangles with normals. Faces meeting at a point within ~45 degrees share a smoothed
// normal (round surfaces look round); sharper edges keep their own (boxes and cylinder caps stay crisp).
function expand(V, F) {
  const T = F.length / 3, fn = new Float32Array(T * 3);
  for (let t = 0; t < T; t++) { const a = F[t*3]*3, b = F[t*3+1]*3, c = F[t*3+2]*3;
    const ux = V[b]-V[a], uy = V[b+1]-V[a+1], uz = V[b+2]-V[a+2], wx = V[c]-V[a], wy = V[c+1]-V[a+1], wz = V[c+2]-V[a+2];
    let nx = uy*wz-uz*wy, ny = uz*wx-ux*wz, nz = ux*wy-uy*wx; const l = Math.hypot(nx, ny, nz) || 1;
    fn[t*3] = nx/l; fn[t*3+1] = ny/l; fn[t*3+2] = nz/l; }
  const byKey = new Map(), key = (i) => V[i*3].toFixed(4) + "," + V[i*3+1].toFixed(4) + "," + V[i*3+2].toFixed(4);
  for (let t = 0; t < T; t++) for (let k = 0; k < 3; k++) { const kk = key(F[t*3+k]); let l = byKey.get(kk);
    if (!l) byKey.set(kk, l = []); l.push(t); }
  const pos = new Float32Array(T * 9), nrm = new Float32Array(T * 9);
  for (let t = 0; t < T; t++) for (let k = 0; k < 3; k++) { const vi = F[t*3+k], o = t*9 + k*3;
    pos[o] = V[vi*3]; pos[o+1] = V[vi*3+1]; pos[o+2] = V[vi*3+2];
    let x = 0, y = 0, z = 0;
    for (const u of byKey.get(key(vi))) { if (fn[u*3]*fn[t*3] + fn[u*3+1]*fn[t*3+1] + fn[u*3+2]*fn[t*3+2] > 0.7) {
      x += fn[u*3]; y += fn[u*3+1]; z += fn[u*3+2]; } }
    const l = Math.hypot(x, y, z) || 1; nrm[o] = x/l; nrm[o+1] = y/l; nrm[o+2] = z/l; }
  return [pos, nrm]; }

// ---------- scene ----------
const parts = SCENE.parts.map((p) => {
  const [pos, nrm] = expand(new Float32Array(bytes(p.v)), new Uint32Array(bytes(p.f)));
  const pb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, pb); gl.bufferData(gl.ARRAY_BUFFER, pos, gl.STATIC_DRAW);
  const nb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, nb); gl.bufferData(gl.ARRAY_BUFFER, nrm, gl.STATIC_DRAW);
  const lines = []; for (let t=0; t<pos.length/9; t++) { const a=t*3; lines.push(a,a+1, a+1,a+2, a+2,a); }
  const eb = gl.createBuffer(); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, eb);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(lines), gl.STATIC_DRAW);
  return { name: p.name, label: p.label || p.name.replace(/_/g, " "), group: p.group || "", nolabel: !!p.nolabel,
           color: hex(p.color), css: p.color, center: p.center, pb, nb, eb, count: pos.length/3, lcount: lines.length, on: true };
});
const lo = SCENE.min, hi = SCENE.max, center = scl(add(lo, hi), 0.5);
const radius = Math.max(1e-3, Math.hypot(hi[0]-lo[0], hi[1]-lo[1], hi[2]-lo[2]) / 2);

// floor grid under the model
const gridLines = []; const gy = lo[1] - radius*0.02, gs = radius*1.6, steps = 12;
for (let i=-steps;i<=steps;i++) { const k = i/steps*gs;
  gridLines.push(center[0]+k, gy, center[2]-gs, center[0]+k, gy, center[2]+gs, center[0]-gs, gy, center[2]+k, center[0]+gs, gy, center[2]+k); }
const gridBuf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, gridBuf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(gridLines), gl.STATIC_DRAW);
const gridN = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, gridN);
gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(gridLines.length).map((_, i) => i % 3 === 1 ? 1 : 0), gl.STATIC_DRAW);

// ---------- camera ----------
const FACE_ON = SCENE.info && SCENE.info.floor === false;
const HOME = { yaw: FACE_ON ? 0 : -0.6, pitch: FACE_ON ? 0.12 : 0.35, dist: radius * (FACE_ON ? 2.3 : 2.8), target: center.slice() };
const cam = JSON.parse(JSON.stringify(HOME));
const INFO = SCENE.info || null;
let spin = true, style = "solid", labelsOn = !!(INFO && INFO.labels);
function eye() { return add(cam.target, [cam.dist*Math.cos(cam.pitch)*Math.sin(cam.yaw), cam.dist*Math.sin(cam.pitch),
                                         cam.dist*Math.cos(cam.pitch)*Math.cos(cam.yaw)]); }

// ---------- input ----------
let drag = null; const pointers = new Map(); let pinch0 = 0;
canvas.addEventListener("contextmenu", (e) => e.preventDefault());
canvas.addEventListener("pointerdown", (e) => { canvas.setPointerCapture(e.pointerId); pointers.set(e.pointerId, [e.clientX, e.clientY]);
  drag = { x: e.clientX, y: e.clientY, pan: e.button === 2 || e.shiftKey }; spin = false; $("spin-btn").classList.remove("on");
  if (pointers.size === 2) { const [a, b] = [...pointers.values()]; pinch0 = Math.hypot(a[0]-b[0], a[1]-b[1]); } });
canvas.addEventListener("pointermove", (e) => {
  if (!drag) return; pointers.set(e.pointerId, [e.clientX, e.clientY]);
  if (pointers.size === 2) { const [a, b] = [...pointers.values()]; const d = Math.hypot(a[0]-b[0], a[1]-b[1]);
    if (pinch0) cam.dist = Math.min(radius*20, Math.max(radius*0.3, cam.dist * pinch0 / d)); pinch0 = d; return; }
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y; drag.x = e.clientX; drag.y = e.clientY;
  if (drag.pan) { const e0 = eye(), f = norm(sub(cam.target, e0)), r = norm(cross(f, [0,1,0])), u = cross(r, f), k = cam.dist / canvas.clientHeight;
    cam.target = add(cam.target, add(scl(r, -dx*k), scl(u, dy*k))); }
  else { cam.yaw -= dx * 0.008; cam.pitch = Math.max(-1.5, Math.min(1.5, cam.pitch + dy * 0.008)); } });
const end = (e) => { pointers.delete(e.pointerId); if (!pointers.size) drag = null; pinch0 = 0; };
canvas.addEventListener("pointerup", end); canvas.addEventListener("pointercancel", end);
canvas.addEventListener("wheel", (e) => { e.preventDefault();
  cam.dist = Math.min(radius*20, Math.max(radius*0.3, cam.dist * Math.exp(e.deltaY * 0.001))); }, { passive: false });
canvas.addEventListener("dblclick", () => Object.assign(cam, JSON.parse(JSON.stringify(HOME))));

// ---------- UI ----------
$("title").textContent = SCENE.name;
if (INFO && INFO.subtitle) document.querySelector("header .sub").textContent = INFO.subtitle;
if (labelsOn) $("label-btn").classList.add("on");
$("st-parts").textContent = parts.length; $("st-tris").textContent = SCENE.triangles.toLocaleString();
$("st-size").textContent = `${(hi[0]-lo[0]).toFixed(2)} × ${(hi[1]-lo[1]).toFixed(2)} × ${(hi[2]-lo[2]).toFixed(2)} units`;
if (SCENE.obj) $("dl-obj").href = encodeURIComponent(SCENE.obj); if (SCENE.stl) $("dl-stl").href = encodeURIComponent(SCENE.stl);
const list = $("legend-list");
if (INFO && INFO.legend && INFO.legend.length) {
  // a key (for molecules: one row per element with its count); clicking hides / shows that group
  document.querySelector("#legend h2").textContent = "Key";
  INFO.legend.forEach((g) => { const row = document.createElement("div"); row.className = "item";
    const sw = document.createElement("span"); sw.className = "sw"; sw.style.background = g.color;
    const tx = document.createElement("span"); tx.textContent = g.label + (g.count ? "  \u00d7" + g.count : "");
    row.append(sw, tx); row.title = "Click to hide or show"; let on = true;
    row.onclick = () => { on = !on; row.classList.toggle("off", !on); parts.forEach((p) => { if (p.group === g.key) p.on = on; }); };
    list.append(row); });
} else {
  parts.forEach((p) => { const row = document.createElement("div"); row.className = "item";
    const sw = document.createElement("span"); sw.className = "sw"; sw.style.background = p.css;
    const tx = document.createElement("span"); tx.textContent = p.name.replace(/_/g, " ");
    row.append(sw, tx); row.title = "Click to hide or show";
    row.onclick = () => { p.on = !p.on; row.classList.toggle("off", !p.on); }; list.append(row); });
}
$("spin-btn").onclick = (e) => { spin = !spin; e.target.classList.toggle("on", spin); };
$("reset-btn").onclick = () => Object.assign(cam, JSON.parse(JSON.stringify(HOME)));
$("style-sel").onchange = (e) => { style = e.target.value; };
$("label-btn").onclick = (e) => { labelsOn = !labelsOn; e.target.classList.toggle("on", labelsOn); };
$("bg-btn").onclick = () => document.body.classList.toggle("light");
$("full-btn").onclick = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
$("shot-btn").onclick = () => { const a = document.createElement("a"); a.download = (SCENE.name || "model").replace(/[^\w-]+/g, "_") + ".png";
  a.href = canvas.toDataURL("image/png"); a.click(); };
const labelBox = $("labels");
const labelEls = parts.map((p) => { const d = document.createElement("div"); d.className = "label"; d.textContent = p.label;
  labelBox.append(d); return d; });

// ---------- render ----------
function resize() { const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = canvas.clientWidth * dpr; canvas.height = canvas.clientHeight * dpr; gl.viewport(0, 0, canvas.width, canvas.height); }
window.addEventListener("resize", resize); resize();
function bindPart(pb, nb) { gl.bindBuffer(gl.ARRAY_BUFFER, pb); gl.enableVertexAttribArray(loc.aPos); gl.vertexAttribPointer(loc.aPos, 3, gl.FLOAT, false, 0, 0);
  gl.bindBuffer(gl.ARRAY_BUFFER, nb); gl.enableVertexAttribArray(loc.aNrm); gl.vertexAttribPointer(loc.aNrm, 3, gl.FLOAT, false, 0, 0); }
let last = performance.now();
function frame(now) {
  const dt = Math.min(0.05, (now - last) / 1000); last = now;
  if (spin) cam.yaw += dt * 0.35;
  gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  gl.enable(gl.DEPTH_TEST);
  const e = eye(), asp = canvas.width / Math.max(1, canvas.height);
  const vp = mul(persp(0.75, asp, radius * 0.02, radius * 60), lookAt(e, cam.target, [0,1,0]));
  gl.uniformMatrix4fv(loc.uMVP, false, new Float32Array(vp)); gl.uniformMatrix4fv(loc.uModel, false, new Float32Array(IDENT));
  gl.uniform3fv(loc.uEye, e);
  // grid
  const light = document.body.classList.contains("light");
  if (!INFO || INFO.floor !== false) {
    bindPart(gridBuf, gridN); gl.uniform3fv(loc.uColor, light ? [0.55,0.6,0.72] : [0.35,0.4,0.6]); gl.uniform1f(loc.uAlpha, 1); gl.uniform1f(loc.uFlat, 1);
    gl.drawArrays(gl.LINES, 0, gridLines.length / 3); }
  // parts
  const xray = style === "xray";
  if (xray) { gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false); }
  else { gl.disable(gl.BLEND); gl.depthMask(true); }
  for (const p of parts) { if (!p.on) continue;
    bindPart(p.pb, p.nb); gl.uniform3fv(loc.uColor, p.color);
    if (style === "wire") { gl.uniform1f(loc.uAlpha, 1); gl.uniform1f(loc.uFlat, 0.6);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, p.eb); gl.drawElements(gl.LINES, p.lcount, gl.UNSIGNED_INT, 0); }
    else { gl.uniform1f(loc.uAlpha, xray ? 0.32 : 1); gl.uniform1f(loc.uFlat, 0); gl.drawArrays(gl.TRIANGLES, 0, p.count); } }
  gl.depthMask(true);
  // labels
  parts.forEach((p, i) => { const el = labelEls[i]; if (!labelsOn || !p.on || p.nolabel) { el.style.display = "none"; return; }
    const c = p.center, x = vp[0]*c[0]+vp[4]*c[1]+vp[8]*c[2]+vp[12], y = vp[1]*c[0]+vp[5]*c[1]+vp[9]*c[2]+vp[13],
          w = vp[3]*c[0]+vp[7]*c[1]+vp[11]*c[2]+vp[15];
    if (w <= 0) { el.style.display = "none"; return; }
    el.style.display = "block"; el.style.left = ((x/w)*0.5+0.5)*canvas.clientWidth + "px"; el.style.top = (1-((y/w)*0.5+0.5))*canvas.clientHeight + "px"; });
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ---------- one tab: follow Flexie's newest model ----------
// Flexie rewrites flexie_live.js next to this page whenever it builds or edits a model; this page then shows it
// (a plain <script> works on file:// pages, fetch() would not).
(function followFlexie() {
  const loadedAt = Date.now();
  const here = location.href.split("#")[0];
  function poll() {
    const s = document.createElement("script");
    s.src = new URL("flexie_live.js", here).href + "?t=" + Date.now();   // the page's folder (a <base> may point elsewhere)
    s.onload = s.onerror = function () {
      s.remove();
      const L = window.__FLEXIE_LIVE;
      if (L && L.v > loadedAt && L.page) {
        if (L.page === here) location.reload(); else location.replace(L.page);
      }
    };
    document.head.appendChild(s);
  }
  setInterval(poll, 1500);
})();
</script>
</body>
</html>
"""
