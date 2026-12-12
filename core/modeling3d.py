"""Flexie's own 3D modelling engine: build a model from simple parts and export it as OBJ (+MTL colours) and STL.

A model is a *scene spec* (plain data, never code):

    {"name": "mug",
     "parts": [{"shape": "cylinder", "size": {"radius": 4, "height": 9}, "position": [0, 4.5, 0],
                "rotation": [0, 0, 0], "color": "#f5f5f0", "name": "body"}, ...]}

Shapes (Y is up, every shape is centred on its own origin before it is moved):
    box        size: width, height, depth
    sphere     size: radius
    hemisphere size: radius                 (dome, flat side down)
    cylinder   size: radius, height
    cone       size: radius, height         (tip up)
    torus      size: radius, tube           (ring lying flat, around the Y axis)
    pyramid    size: width, height, depth   (square base, tip up)
    frustum    size: radius_bottom, radius_top, height   (tapered cylinder)
    lathe      profile: [[radius, y], ...] bottom to top, spun around the Y axis (nose cones, engine bells,
               bottles, vases); a radius of 0 at either end closes it to a point
    rod        from: [x, y, z], to: [x, y, z], size: radius - a stick between two points (bonds, legs, pipes,
               struts, cables); position / rotation / axis are ignored
    extrude    points: [[x, y], ...] a flat outline in the XY plane, size: depth (thickness along Z)
               (fins, wings, letters, signs)
Every part may also have "scale": [sx, sy, sz] (applied before rotation), e.g. a sphere scaled into an ellipsoid.
Round parts (cylinder, cone, frustum, lathe, torus, hemisphere) may set "axis": "x" | "y" | "z" (default y) - the
direction they run along (a plane's fuselage: "x"; a wheel's axle: "z"). Extrudes may set "plane": "xy" | "xz" | "yz"
(default xy) - the flat plane the outline lies in ("xz" lies flat like a wing, "xy" / "yz" stand upright like a fin).

Rotation is in degrees about X, then Y, then Z. Parts are unioned visually (overlapping meshes); there are no
boolean cuts, so a hollow mug is drawn with a dark disc for the coffee rather than carved out.

Specs from a language model are validated by :func:`validate_spec` (known shapes only, finite numbers, sizes and
counts capped) before anything is built, so a model reply can never run code or produce a runaway file.
Only numpy is used.
"""
from __future__ import annotations

import json
import math
import os
import re
import struct

import numpy as np

SHAPES = ("box", "sphere", "hemisphere", "cylinder", "cone", "torus", "pyramid", "frustum", "lathe", "extrude", "rod")
MAX_PROFILE = 64
MAX_PARTS = 600
MAX_DIM = 1000.0
MIN_DIM = 0.001
MAX_POS = 10000.0
_SEG = 32


class SpecError(ValueError):
    """The scene spec is not something Flexie will build."""


# ------------------------------------------------------------------------------------------------ primitives
def _box(w, h, d):
    x, y, z = w / 2, h / 2, d / 2
    v = np.array([[-x, -y, -z], [x, -y, -z], [x, y, -z], [-x, y, -z],
                  [-x, -y, z], [x, -y, z], [x, y, z], [-x, y, z]], float)
    f = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                  [2, 3, 7], [2, 7, 6], [1, 2, 6], [1, 6, 5], [0, 4, 7], [0, 7, 3]], int)
    return v, f


def _sphere(r, rings=16, segs=_SEG, half=False):
    verts = [[0.0, r, 0.0]]
    last_ring = rings if not half else rings // 2
    for i in range(1, last_ring + (1 if half else 0)):
        phi = math.pi * i / rings
        y, rr = r * math.cos(phi), r * math.sin(phi)
        for j in range(segs):
            th = 2 * math.pi * j / segs
            verts.append([rr * math.cos(th), y, rr * math.sin(th)])
    faces = []
    n_rings = (last_ring - 1) + (1 if half else 0)
    for j in range(segs):                                         # top cap
        faces.append([0, 1 + (j + 1) % segs, 1 + j])
    for i in range(n_rings - 1):
        a0, b0 = 1 + i * segs, 1 + (i + 1) * segs
        for j in range(segs):
            a, a1 = a0 + j, a0 + (j + 1) % segs
            b, b1 = b0 + j, b0 + (j + 1) % segs
            faces += [[a, a1, b1], [a, b1, b]]
    last = 1 + (n_rings - 1) * segs
    bottom = len(verts)
    verts.append([0.0, -r if not half else 0.0, 0.0])
    for j in range(segs):                                         # bottom cap (or flat base of the dome)
        faces.append([bottom, last + j, last + (j + 1) % segs])
    v = np.array(verts, float)
    if half:
        v[:, 1] -= 0.0                                            # flat side already at y = 0; centre the dome below
        v[:, 1] -= r / 2
    return v, np.array(faces, int)


def _lathe(r_bottom, r_top, h, segs=_SEG):
    """Cylinder / cone / frustum along Y, centred."""
    verts, faces = [], []
    y0, y1 = -h / 2, h / 2
    for j in range(segs):
        th = 2 * math.pi * j / segs
        c, s = math.cos(th), math.sin(th)
        verts.append([r_bottom * c, y0, r_bottom * s])
        verts.append([r_top * c, y1, r_top * s])
    for j in range(segs):
        a, b = 2 * j, 2 * ((j + 1) % segs)
        faces += [[a, b + 1, b], [a, a + 1, b + 1]]
    cb, ct = len(verts), len(verts) + 1
    verts += [[0, y0, 0], [0, y1, 0]]
    for j in range(segs):
        a, b = 2 * j, 2 * ((j + 1) % segs)
        faces.append([cb, a, b])
        faces.append([ct, b + 1, a + 1])
    return np.array(verts, float), np.array(faces, int)


def _torus(R, r, segs=_SEG, tube_segs=16):
    verts, faces = [], []
    for i in range(segs):
        u = 2 * math.pi * i / segs
        for j in range(tube_segs):
            w = 2 * math.pi * j / tube_segs
            x = (R + r * math.cos(w)) * math.cos(u)
            z = (R + r * math.cos(w)) * math.sin(u)
            y = r * math.sin(w)
            verts.append([x, y, z])
    for i in range(segs):
        for j in range(tube_segs):
            a = i * tube_segs + j
            b = ((i + 1) % segs) * tube_segs + j
            a1 = i * tube_segs + (j + 1) % tube_segs
            b1 = ((i + 1) % segs) * tube_segs + (j + 1) % tube_segs
            faces += [[a, b1, b], [a, a1, b1]]
    return np.array(verts, float), np.array(faces, int)


def _pyramid(w, h, d):
    x, z, y0, y1 = w / 2, d / 2, -h / 2, h / 2
    v = np.array([[-x, y0, -z], [x, y0, -z], [x, y0, z], [-x, y0, z], [0, y1, 0]], float)
    f = np.array([[0, 1, 2], [0, 2, 3], [0, 4, 1], [1, 4, 2], [2, 4, 3], [3, 4, 0]], int)
    return v, f


def _lathe_profile(profile, segs=48):
    """Surface of revolution of [(radius, y), ...] (bottom to top) around Y; closed with caps or apex points."""
    prof = [(max(0.0, float(r)), float(y)) for r, y in profile]
    if prof[0][1] > prof[-1][1]:
        prof.reverse()
    # interior zero radii would pinch the surface into separate shells: keep them just above zero
    prof = [(r if (i in (0, len(prof) - 1) or r > 0) else MIN_DIM, y) for i, (r, y) in enumerate(prof)]
    bottom_apex, top_apex = prof[0][0] <= 0, prof[-1][0] <= 0
    rings = prof[1 if bottom_apex else 0: len(prof) - 1 if top_apex else len(prof)]
    if not rings:
        raise SpecError("a lathe profile needs at least one point with a radius")
    verts, faces = [], []
    for r, y in rings:
        for j in range(segs):
            th = 2 * math.pi * j / segs
            verts.append([r * math.cos(th), y, r * math.sin(th)])
    for k in range(len(rings) - 1):
        for j in range(segs):
            a, b = k * segs + j, k * segs + (j + 1) % segs
            a1, b1 = a + segs, b + segs
            faces += [[a, b1, b], [a, a1, b1]]
    first, last = 0, (len(rings) - 1) * segs
    cb = len(verts)
    verts.append([0.0, prof[0][1], 0.0])
    for j in range(segs):
        faces.append([cb, first + j, first + (j + 1) % segs])
    ct = len(verts)
    verts.append([0.0, prof[-1][1], 0.0])
    for j in range(segs):
        faces.append([ct, last + (j + 1) % segs, last + j])
    return np.array(verts, float), np.array(faces, int)


def _triangulate(poly):
    """Ear clipping for a simple counter-clockwise polygon. Returns index triples."""
    idx = list(range(len(poly)))
    tris = []

    def area2(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def inside(p, a, b, c):
        return area2(a, b, p) >= 0 and area2(b, c, p) >= 0 and area2(c, a, p) >= 0

    guard = 0
    while len(idx) > 3 and guard < 10000:
        guard += 1
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = poly[i0], poly[i1], poly[i2]
            if area2(a, b, c) <= 1e-12:
                continue
            if any(inside(poly[j], a, b, c) for j in idx if j not in (i0, i1, i2)):
                continue
            tris.append((i0, i1, i2))
            idx.pop(k)
            break
        else:
            raise SpecError("the extrude outline crosses itself")
    tris.append(tuple(idx))
    return tris


def _extrude(points, depth):
    pts = [(float(x), float(y)) for x, y in points]
    area = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
    if abs(area) < 1e-9:
        raise SpecError("the extrude outline has no area")
    if area < 0:
        pts.reverse()                                            # counter-clockwise seen from +Z
    n, z = len(pts), depth / 2
    verts = [[x, y, z] for x, y in pts] + [[x, y, -z] for x, y in pts]
    faces = []
    for a, b, c in _triangulate(pts):
        faces.append([a, b, c])                                  # front, facing +Z
        faces.append([n + a, n + c, n + b])                      # back, facing -Z
    for i in range(n):
        j = (i + 1) % n
        faces += [[i, n + i, n + j], [i, n + j, j]]              # sides, facing outward
    v = np.array(verts, float)
    v[:, :2] -= v[:, :2].mean(0)                                 # centre the outline on the part's origin
    return v, np.array(faces, int)


def _rot(deg):
    ax, ay, az = (math.radians(float(a)) for a in deg)
    cx, sx, cy, sy, cz, sz = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay), math.cos(az), math.sin(az)
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return rz @ ry @ rx


_ROUND = {"cylinder", "cone", "frustum", "lathe", "torus", "hemisphere"}
_AXIS_TURN = {"x": (0, 0, -90), "z": (90, 0, 0)}                 # Y-up shape -> runs along X / Z
_PLANE_TURN = {"xz": (90, 0, 0), "yz": (0, -90, 0)}              # XY outline -> lying flat / side-on


def _rod(a, b, r, segs=16):
    a, b = np.array(a, float), np.array(b, float)
    d = b - a
    length = float(np.linalg.norm(d))
    if length < 1e-9:
        raise SpecError("a rod needs two different end points")
    v, f = _lathe(r, r, length, segs)
    y = d / length                                              # rotate +Y onto the rod direction (Rodrigues)
    c = float(y[1])
    if c < -0.999999:
        rot = np.diag([1.0, -1.0, -1.0])
    else:
        k = np.array([y[2], 0.0, -y[0]])                        # (0,1,0) x y
        kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
        rot = np.eye(3) + kx + kx @ kx / (1 + c)
    return v @ rot.T + (a + b) / 2, f


def build_part(part: dict):
    """(vertices Nx3, faces Mx3) for one validated part, already rotated and moved."""
    s, size = part["shape"], part["size"]
    low = part.get("detail") == "low"
    if s == "rod":
        return _rod(part["from"], part["to"], size["radius"], segs=10 if low else 16)
    if s == "box":
        v, f = _box(size["width"], size["height"], size["depth"])
    elif s == "sphere":
        v, f = _sphere(size["radius"], rings=10, segs=20) if low else _sphere(size["radius"])
    elif s == "hemisphere":
        v, f = _sphere(size["radius"], half=True)
    elif s == "cylinder":
        v, f = _lathe(size["radius"], size["radius"], size["height"])
    elif s == "cone":
        v, f = _lathe(size["radius"], 0.0, size["height"])
    elif s == "torus":
        v, f = _torus(size["radius"], size["tube"])
    elif s == "pyramid":
        v, f = _pyramid(size["width"], size["height"], size["depth"])
    elif s == "frustum":
        v, f = _lathe(size["radius_bottom"], size["radius_top"], size["height"])
    elif s == "lathe":
        v, f = _lathe_profile(part["profile"])
    elif s == "extrude":
        v, f = _extrude(part["points"], size["depth"])
    else:                                                       # validate_spec makes this unreachable
        raise SpecError(f"unknown shape {s}")
    v = v * np.array(part.get("scale", [1.0, 1.0, 1.0]), float)
    turn = _AXIS_TURN.get(part.get("axis", "y")) if s != "extrude" else _PLANE_TURN.get(part.get("plane", "xy"))
    if turn:
        v = v @ _rot(turn).T
    v = v @ _rot(part["rotation"]).T + np.array(part["position"], float)
    return v, f


# ------------------------------------------------------------------------------------------------ validation
_SIZE_KEYS = {"box": ("width", "height", "depth"), "pyramid": ("width", "height", "depth"),
              "sphere": ("radius",), "hemisphere": ("radius",), "cylinder": ("radius", "height"),
              "cone": ("radius", "height"), "torus": ("radius", "tube"),
              "frustum": ("radius_bottom", "radius_top", "height"), "lathe": (), "extrude": ("depth",),
              "rod": ("radius",)}
_SHAPE_ALIASES = {"cube": "box", "cuboid": "box", "block": "box", "ball": "sphere", "dome": "hemisphere",
                  "tube": "cylinder", "disc": "cylinder", "disk": "cylinder", "ring": "torus", "donut": "torus",
                  "revolve": "lathe", "revolution": "lathe", "prism": "extrude", "tapered_cylinder": "frustum",
                  "stick": "rod", "bar": "rod", "line": "rod", "pipe": "rod", "beam": "rod"}
_HEX = re.compile(r"^#?[0-9a-fA-F]{6}$")
_NAMED_COLORS = {"white": "#f2f2f2", "black": "#1a1a1a", "red": "#d32f2f", "green": "#388e3c", "blue": "#1976d2",
                 "yellow": "#fbc02d", "orange": "#f57c00", "brown": "#795548", "grey": "#9e9e9e", "gray": "#9e9e9e",
                 "pink": "#ec407a", "purple": "#7b1fa2", "silver": "#c0c0c0", "gold": "#d4af37", "teal": "#00897b"}


def _num(x, lo, hi, what):
    try:
        f = float(x)
    except (TypeError, ValueError):
        raise SpecError(f"{what} is not a number") from None
    if not math.isfinite(f):
        raise SpecError(f"{what} is not finite")
    return min(max(f, lo), hi)


def _vec(x, what, lo=-MAX_POS, hi=MAX_POS):
    if x is None:
        return [0.0, 0.0, 0.0]
    if not isinstance(x, (list, tuple)) or len(x) != 3:
        raise SpecError(f"{what} must be three numbers")
    return [_num(a, lo, hi, what) for a in x]


def _color(c):
    if isinstance(c, str):
        c = c.strip().lower()
        if c in _NAMED_COLORS:
            return _NAMED_COLORS[c]
        if _HEX.match(c):
            return "#" + c.lstrip("#")
    return "#b0b0b0"


def _pairs(x, need, what, radius_first=False):
    if not isinstance(x, list) or not (need <= len(x) <= MAX_PROFILE):
        raise SpecError(f"{what} must be a list of {need} to {MAX_PROFILE} [a, b] pairs")
    out = []
    for pt in x:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise SpecError(f"{what} must hold [a, b] pairs")
        a = _num(pt[0], 0.0 if radius_first else -MAX_DIM, MAX_DIM, what)
        out.append([a, _num(pt[1], -MAX_DIM, MAX_DIM, what)])
    return out


_SIZE_LIST_KEYS = {"box": ("width", "height", "depth"), "pyramid": ("width", "height", "depth"),
                   "cylinder": ("radius", "height"), "cone": ("radius", "height"), "torus": ("radius", "tube"),
                   "frustum": ("radius_bottom", "radius_top", "height"), "sphere": ("radius",),
                   "hemisphere": ("radius",), "rod": ("radius",), "extrude": ("depth",)}
_KEY_ALIASES = {"type": "shape", "kind": "shape", "pos": "position", "location": "position", "center": "position",
                "centre": "position", "colour": "color", "rotate": "rotation", "dimensions": "size", "dims": "size",
                "start": "from", "end": "to", "outline": "points", "shape_points": "points"}
_SIZE_ALIASES = {"w": "width", "h": "height", "d": "depth", "r": "radius", "length": "height", "len": "height",
                 "diameter": "_diameter", "thickness": "depth", "top_radius": "radius_top", "bottom_radius": "radius_bottom",
                 "r1": "radius_bottom", "r2": "radius_top"}


def _normalize_part(p: dict) -> dict:
    """Accept the usual small-model variants: 'type' for 'shape', 'pos', 'colour', a size given as a list or with short
    keys, a diameter instead of a radius, size keys written at the top level of the part."""
    if not isinstance(p, dict):
        return p
    q = {}
    for k, v in p.items():
        q[_KEY_ALIASES.get(str(k).lower(), str(k).lower())] = v
    shape = _SHAPE_ALIASES.get(str(q.get("shape", "")).strip().lower(), str(q.get("shape", "")).strip().lower())
    size = q.get("size")
    if isinstance(size, (list, tuple)):
        size = dict(zip(_SIZE_LIST_KEYS.get(shape, ()), size, strict=False))
    elif isinstance(size, (int, float)) and not isinstance(size, bool):
        size = {k: size for k in _SIZE_LIST_KEYS.get(shape, ())}
    size = dict(size) if isinstance(size, dict) else {}
    for k in list(q):                                            # size keys written beside "shape"
        if k in ("width", "height", "depth", "radius", "tube", "radius_top", "radius_bottom", "diameter", "length",
                 "r", "w", "h", "d"):
            size.setdefault(k, q.pop(k))
    fixed = {}
    for k, v in size.items():
        k = _SIZE_ALIASES.get(str(k).lower(), str(k).lower())
        if k == "_diameter":
            try:
                fixed.setdefault("radius", float(v) / 2)
            except (TypeError, ValueError):
                pass
        else:
            fixed.setdefault(k, v)
    q["size"] = fixed
    return q


def validate_spec(spec) -> dict:
    """A clean copy of ``spec`` that is safe to build, or SpecError."""
    if isinstance(spec, dict) and isinstance(spec.get("parts"), list):
        spec = dict(spec, parts=[_normalize_part(p) for p in spec["parts"]])
    elif isinstance(spec, list):                                  # a bare list of parts
        spec = {"name": "model", "parts": [_normalize_part(p) for p in spec]}
    if not isinstance(spec, dict):
        raise SpecError("the model must be an object with parts")
    parts = spec.get("parts")
    if not isinstance(parts, list) or not parts:
        raise SpecError("the model has no parts")
    if len(parts) > MAX_PARTS:
        raise SpecError(f"too many parts (max {MAX_PARTS})")
    clean = []
    for i, p in enumerate(parts):
        if not isinstance(p, dict):
            raise SpecError(f"part {i + 1} is not an object")
        shape = str(p.get("shape", "")).strip().lower()
        shape = _SHAPE_ALIASES.get(shape, shape)
        if shape not in SHAPES:
            raise SpecError(f"part {i + 1}: unknown shape {shape!r}")
        size_in = p.get("size") or {}
        if not isinstance(size_in, dict):
            raise SpecError(f"part {i + 1}: size must be an object")
        size = {}
        for k in _SIZE_KEYS[shape]:
            default = 1.0 if k != "tube" else 0.25
            size[k] = _num(size_in.get(k, default), MIN_DIM, MAX_DIM, f"part {i + 1} {k}")
        if shape == "torus":
            size["tube"] = min(size["tube"], size["radius"] * 0.95)
        if shape == "frustum":
            for k in ("radius_bottom", "radius_top"):            # one end may come to a point
                if _num(size_in.get(k, 1.0), 0.0, MAX_DIM, f"part {i + 1} {k}") == 0.0:
                    size[k] = 0.0
        item = {"shape": shape, "size": size, "position": _vec(p.get("position"), f"part {i + 1} position"),
                "rotation": _vec(p.get("rotation"), f"part {i + 1} rotation", -360.0, 360.0),
                "color": _color(p.get("color")), "name": re.sub(r"[^\w\-]", "_", str(p.get("name") or f"part{i + 1}"))[:40]}
        axis = str(p.get("axis", "y")).strip().lower()
        if shape in _ROUND and axis in ("x", "z"):
            item["axis"] = axis
        plane = str(p.get("plane", "xy")).strip().lower()
        if shape == "extrude" and plane in ("xz", "yz"):
            item["plane"] = plane
        if p.get("scale") is not None:
            item["scale"] = _vec(p.get("scale"), f"part {i + 1} scale", 0.01, 100.0)
        if shape == "lathe":
            item["profile"] = _pairs(p.get("profile"), 2, f"part {i + 1} profile", radius_first=True)
        if shape == "extrude":
            item["points"] = _pairs(p.get("points"), 3, f"part {i + 1} points")
        if shape == "rod":
            item["from"] = _vec(p.get("from") or p.get("start"), f"part {i + 1} from")
            item["to"] = _vec(p.get("to") or p.get("end"), f"part {i + 1} to")
            if item["from"] == item["to"]:
                raise SpecError(f"part {i + 1}: a rod needs two different end points")
            item["size"]["radius"] = _num((size_in or {}).get("radius", p.get("radius", 0.1)), MIN_DIM, MAX_DIM,
                                          f"part {i + 1} radius")
        for key, cap in (("label", 16), ("group", 24)):
            if p.get(key) is not None:
                item[key] = re.sub(r"[^\w\- +#()=.]", "", str(p[key]))[:cap]
        if p.get("nolabel"):
            item["nolabel"] = True
        if p.get("detail") == "low":
            item["detail"] = "low"
        clean.append(item)
    name = re.sub(r"[^\w\- ]", "", str(spec.get("name") or "model")).strip()[:60] or "model"
    out = {"name": name, "parts": clean}
    info = spec.get("info")
    if isinstance(info, dict):                                   # display text for the viewer (molecules: formula, key)
        txt = lambda x, n: re.sub(r"[<>&\x00-\x1f]", "", str(x))[:n]            # noqa: E731
        clean_info = {"subtitle": txt(info.get("subtitle", ""), 160), "labels": bool(info.get("labels")),
                      "floor": info.get("floor", True) is not False}
        legend = []
        for row in (info.get("legend") or [])[:20]:
            if isinstance(row, dict):
                legend.append({"key": txt(row.get("key", ""), 24), "label": txt(row.get("label", ""), 40),
                               "color": _color(row.get("color")), "count": int(_num(row.get("count", 0), 0, 1e6, "count"))})
        clean_info["legend"] = legend
        out["info"] = clean_info
    return out


def ground(spec: dict) -> dict:
    """Move a validated spec so its lowest point rests on y = 0 (models never float or sink)."""
    low = min(float(build_part(p)[0][:, 1].min()) for p in spec["parts"])
    if abs(low) > 1e-6:
        for p in spec["parts"]:
            p["position"][1] = round(p["position"][1] - low, 5)
            for key in ("from", "to"):
                if key in p:
                    p[key][1] = round(p[key][1] - low, 5)
    return spec


_WHEEL = re.compile(r"wheel|tyre|tire|rim\b|hubcap", re.I)


def tidy(spec: dict) -> dict:
    """Fix the mistakes small models make most: wheels standing upright (a wheel rolls along the vehicle, so its axle
    runs across it). Works for any vehicle; parts that are not wheels are left alone."""
    try:
        lo = np.min([build_part(p)[0].min(0) for p in spec["parts"]], axis=0)
        hi = np.max([build_part(p)[0].max(0) for p in spec["parts"]], axis=0)
    except SpecError:
        return spec
    across = "z" if (hi[0] - lo[0]) >= (hi[2] - lo[2]) else "x"   # axle runs across the long direction
    for p in spec["parts"]:
        if _WHEEL.search(p["name"]) and p["shape"] in ("cylinder", "torus", "lathe"):
            want = across if p["shape"] != "torus" else ("x" if across == "z" else "z")
            if p["shape"] == "torus":                             # a torus lies flat around its axis: stand it up
                p["axis"] = across
            elif p.get("axis", "y") == "y" and not any(abs(a) > 1e-6 for a in p["rotation"]):
                p["axis"] = want
    return spec


def report(spec: dict) -> str:
    """Plain-text measurement of what a spec actually builds, for the AI to check its own design."""
    boxes = []
    for p in spec["parts"]:
        v, _f = build_part(p)
        boxes.append((p["name"], p["shape"], v.min(0), v.max(0)))
    lo = np.min([b[2] for b in boxes], axis=0)
    hi = np.max([b[3] for b in boxes], axis=0)
    ext = hi - lo
    lines = [f"Whole model: {ext[0]:.2f} wide (x), {ext[1]:.2f} tall (y), {ext[2]:.2f} deep (z); "
             f"longest axis: {'xyz'[int(np.argmax(ext))]}."]
    tol = 0.02 * float(ext.max() or 1)
    for i, (name, shape, a, b) in enumerate(boxes):
        size = b - a
        touching = any(np.all(a <= b2 + tol) and np.all(a2 <= b + tol)
                       for j, (_n, _s, a2, b2) in enumerate(boxes) if j != i)
        lines.append(f"- {name} ({shape}): x {a[0]:.2f}..{b[0]:.2f}, y {a[1]:.2f}..{b[1]:.2f}, z {a[2]:.2f}..{b[2]:.2f}; "
                     f"longest along {'xyz'[int(np.argmax(size))]}" + ("" if touching or len(boxes) == 1 else
                                                                          "; NOT TOUCHING any other part (floating)"))
    return "\n".join(lines)


def parse_json(text: str):
    """Parse a model's reply as JSON, repairing what small / local models usually get wrong: prose around it, code
    fences, // and /* */ comments, trailing commas, single quotes, unquoted keys, Python True / False / None."""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```\s*$", "", t)
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    end = max(t.rfind("}"), t.rfind("]"))
    if start < 0 or end <= start:
        raise ValueError("no JSON in the reply")
    t = t[start:end + 1]
    try:
        return json.loads(t)
    except ValueError:
        pass
    t = re.sub(r"/\*.*?\*/", "", t, flags=re.S)
    t = re.sub(r"(?m)(?<![:\\\w])//[^\n]*$", "", t)
    t = re.sub(r",\s*([}\]])", r"\1", t)
    t = re.sub(r"\bTrue\b", "true", re.sub(r"\bFalse\b", "false", re.sub(r"\bNone\b", "null", t)))
    t = re.sub(r"([{,]\s*)([A-Za-z_][\w]*)\s*:", r'\1"\2":', t)
    if '"' not in t.replace('\\"', ""):
        t = t.replace("'", '"')
    else:
        t = re.sub(r"'([^'\n]*)'", r'"\1"', t)
    return json.loads(t)


# ------------------------------------------------------------------------------------------------ export
def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:50] or "model"


def output_dir() -> str:
    d = os.environ.get("FLEXIE_3D_DIR") or os.path.join(os.path.expanduser("~"), "Documents", "Flexie 3D")
    os.makedirs(d, exist_ok=True)
    return d


def _unique_base(folder: str, slug: str) -> str:
    base = os.path.join(folder, slug)
    n = 2
    while os.path.exists(base + ".obj") or os.path.exists(base + ".stl"):
        base = os.path.join(folder, f"{slug}_{n}")
        n += 1
    return base


def export(spec: dict, folder: str | None = None, base: str | None = None) -> dict:
    """Validate, build and write <name>.obj + .mtl + .stl. Returns paths and counts."""
    spec = validate_spec(spec)
    folder = folder or output_dir()
    os.makedirs(folder, exist_ok=True)
    base = base or _unique_base(folder, _slug(spec["name"]))          # base given = rewrite that model in place
    obj_path, mtl_path, stl_path = base + ".obj", base + ".mtl", base + ".stl"
    mats: dict[str, str] = {}
    all_tris = []
    lines = [f"# {spec['name']} - made by Flexie", f"mtllib {os.path.basename(mtl_path)}"]
    offset = 1
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for p in spec["parts"]:
        v, f = build_part(p)
        lo, hi = np.minimum(lo, v.min(0)), np.maximum(hi, v.max(0))
        mat = "mat_" + p["color"].lstrip("#")
        mats[mat] = p["color"]
        lines.append(f"o {p['name']}")
        lines.append(f"usemtl {mat}")
        lines += [f"v {x:.5f} {y:.5f} {z:.5f}" for x, y, z in v]
        lines += [f"f {a + offset} {b + offset} {c + offset}" for a, b, c in f]
        offset += len(v)
        all_tris.append(v[f])
    with open(obj_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    with open(mtl_path, "w", encoding="utf-8", newline="\n") as fh:
        for mat, hexc in mats.items():
            r, g, b = (int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5))
            fh.write(f"newmtl {mat}\nKd {r:.4f} {g:.4f} {b:.4f}\nKa 0 0 0\nKs 0.1 0.1 0.1\nd 1\nillum 2\n\n")
    tris = np.concatenate(all_tris)
    with open(stl_path, "wb") as fh:                              # binary STL: 80-byte header, count, triangles
        fh.write(f"{spec['name']} - Flexie".encode("ascii", "ignore")[:80].ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for t in tris:
            n = np.cross(t[1] - t[0], t[2] - t[0])
            ln = np.linalg.norm(n)
            n = n / ln if ln > 0 else n
            fh.write(struct.pack("<12fH", *n, *t[0], *t[1], *t[2], 0))
    size = hi - lo
    return {"name": spec["name"], "obj": obj_path, "mtl": mtl_path, "stl": stl_path, "parts": len(spec["parts"]),
            "triangles": int(len(tris)), "size": [round(float(x), 2) for x in size]}


# ------------------------------------------------------------------------------------------------ built-in designs
def _p(shape, position=(0, 0, 0), rotation=(0, 0, 0), color="#b0b0b0", name="", **size):
    return {"shape": shape, "size": size, "position": list(position), "rotation": list(rotation), "color": color,
            "name": name or shape}


TEMPLATES = {
    "mug": [_p("cylinder", (0, 4.5, 0), color="#f2f2ee", name="body", radius=4, height=9),
            _p("cylinder", (0, 8.6, 0), color="#4e342e", name="coffee", radius=3.6, height=0.9),
            _p("torus", (4.3, 4.8, 0), (90, 0, 0), "#f2f2ee", "handle", radius=2.4, tube=0.6)],
    "cup": "mug",
    "table": [_p("box", (0, 7.6, 0), color="#8d6e63", name="top", width=14, height=0.8, depth=9)] +
             [_p("box", (x, 3.6, z), color="#6d4c41", name=f"leg{i}", width=0.8, height=7.2, depth=0.8)
              for i, (x, z) in enumerate([(-6.2, -3.7), (6.2, -3.7), (-6.2, 3.7), (6.2, 3.7)])],
    "chair": [_p("box", (0, 4.6, 0), color="#a1887f", name="seat", width=5, height=0.5, depth=5),
              _p("box", (0, 7.6, -2.3), color="#a1887f", name="back", width=5, height=5.5, depth=0.4)] +
             [_p("box", (x, 2.2, z), color="#6d4c41", name=f"leg{i}", width=0.5, height=4.4, depth=0.5)
              for i, (x, z) in enumerate([(-2.2, -2.2), (2.2, -2.2), (-2.2, 2.2), (2.2, 2.2)])],
    "snowman": [_p("sphere", (0, 3, 0), color="white", name="base", radius=3),
                _p("sphere", (0, 7.2, 0), color="white", name="middle", radius=2.2),
                _p("sphere", (0, 10.3, 0), color="white", name="head", radius=1.5),
                _p("cone", (0, 10.3, 1.9), (90, 0, 0), "orange", "nose", radius=0.25, height=1.2),
                _p("sphere", (-0.5, 10.7, 1.3), color="black", name="eye_l", radius=0.17),
                _p("sphere", (0.5, 10.7, 1.3), color="black", name="eye_r", radius=0.17),
                _p("cylinder", (0, 11.9, 0), color="black", name="hat", radius=1.0, height=1.4),
                _p("cylinder", (0, 11.25, 0), color="black", name="brim", radius=1.6, height=0.15)],
    "house": [_p("box", (0, 3, 0), color="#ffe0b2", name="walls", width=10, height=6, depth=8),
              _p("pyramid", (0, 8, 0), color="#b71c1c", name="roof", width=11, height=4, depth=9),
              _p("box", (0, 1.6, 4.05), color="#5d4037", name="door", width=1.8, height=3.2, depth=0.2),
              _p("box", (-3, 3.6, 4.05), color="#81d4fa", name="window_l", width=1.6, height=1.4, depth=0.2),
              _p("box", (3, 3.6, 4.05), color="#81d4fa", name="window_r", width=1.6, height=1.4, depth=0.2)],
    "tree": [_p("cylinder", (0, 1.5, 0), color="#6d4c41", name="trunk", radius=0.6, height=3),
             _p("cone", (0, 4.5, 0), color="#2e7d32", name="leaves_low", radius=3, height=4),
             _p("cone", (0, 7, 0), color="#388e3c", name="leaves_high", radius=2.2, height=3.2)],
    "rocket": (
        [_p("frustum", (0, 1.3, 0), color="#37474f", name="engine_skirt", radius_bottom=1.55, radius_top=1.5, height=0.6),
         _p("cylinder", (0, 8.6, 0), color="#f5f5f5", name="first_stage", radius=1.5, height=14),
         _p("cylinder", (0, 2.2, 0), color="#212121", name="base_band", radius=1.52, height=0.6),
         _p("cylinder", (0, 12.0, 0), color="#1565c0", name="stripe", radius=1.52, height=0.35),
         _p("cylinder", (0, 16.2, 0), color="#212121", name="interstage", radius=1.52, height=1.2),
         _p("cylinder", (0, 19.3, 0), color="#f5f5f5", name="second_stage", radius=1.5, height=5),
         _p("frustum", (0, 22.05, 0), color="#eceff1", name="fairing_adapter", radius_bottom=1.5, radius_top=1.75, height=0.5),
         {"shape": "lathe", "name": "fairing", "color": "#fafafa", "position": [0, 22.3, 0], "rotation": [0, 0, 0],
          "size": {}, "profile": [[1.75, 0], [1.75, 3.5], [1.62, 4.6], [1.32, 5.5], [0.88, 6.2], [0.38, 6.75], [0, 6.95]]}]
        + [{"shape": "extrude", "name": f"fin{i}", "color": "#263238", "size": {"depth": 0.18},
            "points": [[0, 0], [2.2, -0.6], [2.2, 0.4], [0, 3.2]],
            "position": [2.55 * math.cos(math.radians(a)), 2.9, 2.55 * math.sin(math.radians(a))], "rotation": [0, -a, 0]}
           for i, a in enumerate((45, 135, 225, 315))]
        + [{"shape": "lathe", "name": f"engine{i}", "color": "#424242", "size": {}, "rotation": [0, 0, 0],
            "profile": [[0.25, 0], [0.3, -0.25], [0.45, -0.6], [0.62, -1.0]], "position": [x, 1.0, z]}
           for i, (x, z) in enumerate([(0, 0), (0.85, 0.85), (-0.85, 0.85), (0.85, -0.85), (-0.85, -0.85)])]
    ),
    "car": [_p("box", (0, 1.6, 0), color="#1976d2", name="body", width=10, height=1.8, depth=4.4),
            _p("box", (-0.5, 3.2, 0), color="#1565c0", name="cabin", width=5, height=1.6, depth=3.8),
            _p("box", (-0.5, 3.2, 0), color="#b3e5fc", name="glass", width=5.1, height=1.1, depth=3.85)] +
           [_p("cylinder", (x, 0.9, z), (90, 0, 0), "#212121", f"wheel{i}", radius=0.9, height=0.6)
            for i, (x, z) in enumerate([(-3.2, -2.2), (3.2, -2.2), (-3.2, 2.2), (3.2, 2.2)])],
}


def template(name: str) -> dict | None:
    t = TEMPLATES.get(name)
    if isinstance(t, str):
        name, t = t, TEMPLATES[t]
    return None if t is None else {"name": name, "parts": [dict(p) for p in t]}


_NUM = r"(\d+(?:\.\d+)?)"


def primitive_from_text(text: str) -> dict | None:
    """'a 3d sphere of radius 3', 'a red cube of size 5', 'cylinder radius 2 height 6' -> a one-part spec."""
    low = (text or "").lower()
    shape = next((s for s in list(SHAPES) + list(_SHAPE_ALIASES) if re.search(rf"\b{s}s?\b", low)), None)
    if not shape:
        return None
    shape = _SHAPE_ALIASES.get(shape, shape)

    def grab(*keys):
        for k in keys:
            m = re.search(rf"\b{k}\s*(?:of|=|:|is)?\s*{_NUM}", low)
            if m:
                return float(m.group(1))
        return None

    size_any = grab("size", "side", "length")
    size = {}
    for k in _SIZE_KEYS[shape]:
        val = grab(k) or ({"radius": grab("radius", "r"), "width": size_any, "height": grab("height", "tall") or size_any,
                           "depth": size_any, "tube": grab("thickness", "tube")}.get(k))
        if val is not None:
            size[k] = val
    color = next((c for c in _NAMED_COLORS if re.search(rf"\b{c}\b", low)), "#90caf9")
    return {"name": shape, "parts": [{"shape": shape, "size": size, "position": [0, 0, 0], "color": color,
                                      "name": shape}]}


SPEC_PROMPT = """You turn a request into a 3D model made of simple parts. Output ONLY one JSON object.

FORMAT
{"name": "...", "parts": [{"name": "...", "shape": "...", "size": {...}, "position": [x, y, z], "color": "#rrggbb"}]}

WORLD
- 1 unit = 10 cm. Y is up; the object stands on the ground (its lowest point at y = 0).
- X is left / right, Z is front / back. "position" is the CENTRE of the part.

SHAPES and their size keys
- box {width, height, depth} | sphere {radius} | hemisphere {radius} (dome up) | pyramid {width, height, depth}
- cylinder {radius, height} | cone {radius, height} (tip up) | frustum {radius_bottom, radius_top, height}
- torus {radius, tube} (a ring lying flat)
- rod: "from": [x, y, z], "to": [x, y, z], size {radius} - a stick between two points. Use it for legs, arms,
  poles, pipes, handles, frames, antennas: give the two end points, no rotation needed.
- lathe: "profile": [[radius, height], ...] from bottom to top, spun into a round body (bottles, vases, rocket
  noses, nozzles, domes, lamp shades); "position" is the centre of its bottom.
- extrude: "points": [[a, b], ...] a flat outline + size {depth} (its thickness) + "plane": "xz" for flat parts
  like wings and table signs, "xy" or "yz" for upright flat parts like fins and signs.
- A round part lying down: add "axis": "x" (left-right) or "z" (front-back). Default "y" = standing up.
- Optional: "rotation": [rx, ry, rz] in degrees for tilts, "scale": [sx, sy, sz] to stretch.

STEPS (think them through silently, write only the JSON)
1. Name the main parts of the real object and its real size in units.
2. Place the biggest part first. Attach every other part so it touches the part it hangs on (overlap a little).
3. Give each part its real colour. Use 6 to 40 parts. Every number must be a plain number.

EXAMPLE 1 - a table:
{"name": "table", "parts": [
 {"name": "top", "shape": "box", "size": {"width": 12, "height": 0.6, "depth": 7}, "position": [0, 7.2, 0], "color": "#8d6e63"},
 {"name": "leg1", "shape": "rod", "from": [-5.5, 0, -3], "to": [-5.5, 7, -3], "size": {"radius": 0.3}, "color": "#6d4c41"},
 {"name": "leg2", "shape": "rod", "from": [5.5, 0, -3], "to": [5.5, 7, -3], "size": {"radius": 0.3}, "color": "#6d4c41"},
 {"name": "leg3", "shape": "rod", "from": [-5.5, 0, 3], "to": [-5.5, 7, 3], "size": {"radius": 0.3}, "color": "#6d4c41"},
 {"name": "leg4", "shape": "rod", "from": [5.5, 0, 3], "to": [5.5, 7, 3], "size": {"radius": 0.3}, "color": "#6d4c41"}]}
EXAMPLE 2 - a rocket (shortened): """ + json.dumps({"name": "rocket", "parts": [
    {"name": "body", "shape": "cylinder", "size": {"radius": 1.5, "height": 14}, "position": [0, 8.6, 0], "color": "#f5f5f5"},
    {"name": "band", "shape": "cylinder", "size": {"radius": 1.52, "height": 1.2}, "position": [0, 16.2, 0], "color": "#212121"},
    {"name": "nose", "shape": "lathe", "profile": [[1.5, 0], [1.5, 3.5], [1.3, 5], [0.8, 6.2], [0, 7]],
     "position": [0, 16.8, 0], "color": "#fafafa"},
    {"name": "fin1", "shape": "extrude", "points": [[0, 0], [2.2, -0.6], [2.2, 0.4], [0, 3.2]], "size": {"depth": 0.2},
     "position": [2.5, 2.9, 0], "color": "#263238"},
    {"name": "engine", "shape": "lathe", "profile": [[0.62, 0], [0.45, 0.4], [0.3, 0.75], [0.25, 1]],
     "position": [0, 0, 0], "color": "#424242"}]}, separators=(",", ":")) + """

Now model this: """

REVIEW_PROMPT = """You designed a 3D model of: {subject}
This is what your JSON actually builds (measured, Y is up, ground is y = 0):
{report}
Compare it with the real {subject}: is the longest dimension along the right axis? Are wings / fins / wheels / legs
lying in the right plane? Is every part attached (fix anything marked NOT TOUCHING)? Are the proportions and
colours realistic, and is any major part missing? Fix every problem using "axis" and "plane" rather than rotation.
Reply with ONLY the complete corrected JSON object (same format as before), nothing else.
Your previous JSON:
{spec}"""
