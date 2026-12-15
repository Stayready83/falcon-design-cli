"""Read/write Falcon Design Space project files (.fds).

Format (reverse-engineered 2026-12-03, Falcon Design Space for Windows, Qt 6):
  file   = chunk*
  chunk  = uint32 LE  blob_length
           blob = uint32 BE raw_length + zlib(raw)      (Qt qCompress)
  raw    = compact UTF-8 JSON (separators ',' ':', non-ASCII unescaped)

Chunk 0: {deviceName, engraveKit, material, power, powerString, projectId, ...}
Chunk 1: {defaultMaterial, layers[], shapes[]}   <- layer settings + geometry
Chunk 2: {crtystalEngrave: {...}}

Layer: name ("bv"...), color, mode (0 line engrave, 1 fill engrave, 2 line cut,
3 image engrave, ...), output (enabled), show, params[] indexed BY MODE:
  speed (mm/min -> mm/s * 60), power (%), pulse (ns), frequency (kHz),
  fillInterval (mm), workNum (passes), minPower, ...
Shape: shape.layerIndex = index into layers[] (object -> layer mapping).

JSON round-trips byte-exactly with json.dumps(separators=(',', ':'), ensure_ascii=False).
"""
import json
import struct
import zlib
from pathlib import Path

MODE_NAMES = {0: "line-engrave", 1: "fill-engrave", 2: "line-cut", 3: "image-engrave"}

# Pulse widths offered by the 60W MOPA dropdown (observed in the UI). Frequency
# auto-follows the pulse in the UI; values seen: 2ns->1950kHz, 4->1350, 100->80..100,
# 150->57, 200->48. Writing an unlisted pulse via file is refused.
MOPA_PULSES = [2, 4, 6, 9, 13, 20, 30, 45, 60, 80, 100, 150, 200, 250, 350, 500]


def read_chunks(path):
    data = Path(path).read_bytes()
    chunks, pos = [], 0
    while pos < len(data):
        n = struct.unpack("<I", data[pos:pos + 4])[0]
        blob = data[pos + 4:pos + 4 + n]
        raw = zlib.decompress(blob[4:])
        if struct.unpack(">I", blob[:4])[0] != len(raw):
            raise ValueError(f"chunk at {pos}: length mismatch")
        chunks.append(json.loads(raw))
        pos += 4 + n
    if pos != len(data):
        raise ValueError("trailing bytes in .fds")
    return chunks


def encode(obj):
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    blob = struct.pack(">I", len(raw)) + zlib.compress(raw)
    return struct.pack("<I", len(blob)) + blob


def write_chunks(path, chunks):
    Path(path).write_bytes(b"".join(encode(c) for c in chunks))


def layer_summary(layer, index):
    p = layer["params"][layer["mode"]]
    return dict(index=index, name=layer["name"], color=layer["color"],
                mode=layer["mode"], mode_name=MODE_NAMES.get(layer["mode"], str(layer["mode"])),
                output=layer.get("output"), speed=round(p["speed"] / 60, 3), power=p["power"],
                pulse=p["pulse"], frequency=p["frequency"], interval=p["fillInterval"],
                passes=p["workNum"])


def shapes_by_layer(design):
    counts = {}
    for s in design["shapes"]:
        idx = s.get("shape", {}).get("layerIndex")
        counts[idx] = counts.get(idx, 0) + 1
    return counts


def summary(path):
    chunks = read_chunks(path)
    design = chunks[1]
    layers = [layer_summary(l, i) for i, l in enumerate(design["layers"])]
    counts = shapes_by_layer(design)
    for l in layers:
        l["shapes"] = counts.get(l["index"], 0)
    mat = chunks[0].get("material", {})
    return dict(path=str(Path(path).resolve()), device=chunks[0].get("deviceName"),
                material_code=design["layers"][0].get("materialNameCode") if design["layers"] else None,
                layers=layers, shape_count=len(design["shapes"]), material_keys=list(mat)[:5])


SETTABLE = {"speed", "power", "pulse", "frequency", "interval", "passes", "output"}


def set_layer(path, out_path, layer_name, changes):
    """Apply changes to layer `layer_name` (by name or index) and write out_path.
    changes: dict with keys in SETTABLE (speed in mm/s)."""
    bad = set(changes) - SETTABLE
    if bad:
        raise ValueError(f"unknown keys {sorted(bad)}; allowed {sorted(SETTABLE)}")
    chunks = read_chunks(path)
    layers = chunks[1]["layers"]
    match = [l for i, l in enumerate(layers) if l["name"] == layer_name or str(i) == str(layer_name)]
    if len(match) != 1:
        raise ValueError(f"layer {layer_name!r} not found; have {[l['name'] for l in layers]}")
    layer = match[0]
    p = layer["params"][layer["mode"]]
    if "pulse" in changes and int(changes["pulse"]) not in MOPA_PULSES:
        raise ValueError(f"pulse {changes['pulse']} not in UI list {MOPA_PULSES}")
    for k, v in changes.items():
        if k == "speed":
            p["speed"] = round(float(v) * 60, 6)
            if float(p["speed"]).is_integer():
                p["speed"] = int(p["speed"])
        elif k == "interval":
            p["fillInterval"] = float(v)
        elif k == "passes":
            p["workNum"] = int(v)
        elif k == "output":
            layer["output"] = bool(v) if not isinstance(v, str) else v.lower() in ("1", "true", "on", "yes")
        elif k in ("pulse", "frequency"):
            p[k] = int(v)
        else:
            p[k] = float(v) if not float(v).is_integer() else int(float(v))
    if Path(out_path).resolve() == Path(path).resolve():
        backup = Path(path).with_suffix(".fds.bak")
        backup.write_bytes(Path(path).read_bytes())
    write_chunks(out_path, chunks)
    return layer_summary(layer, layers.index(layer))


# ---- test array generator ---------------------------------------------------------
WORK_H = 175.0  # internal y runs DOWN from the top of a 175 mm work area: y_ruler = 175 - y_internal


def _square_shape(template, x, y, size, layer_index):
    import copy
    s = copy.deepcopy(template)
    sh = s["shape"]
    sh["type"] = "Custom"
    sh["layerIndex"] = layer_index
    sh["transform"] = {"dx": x, "dy": y, "m11": 1, "m12": 0, "m21": 0, "m22": 1}
    pts = [(0, 0), (size, 0), (size, size), (0, size), (0, 0)]
    sh["path"] = [{"p": {"x": px, "y": py}, "t": 0 if i == 0 else 1} for i, (px, py) in enumerate(pts)]
    return s


def make_test_array(base, out, center, rows, powers, size=6.0, pitch=7.5, marker=True):
    """Build a tone test grid. center = (x, y_ruler) in mm (canvas ruler coords).
    rows = list of dicts {label, pulse, frequency, interval, speed(mm/s), passes};
    powers = list of % (columns). Each cell gets its own fill layer. Returns the layout."""
    import copy
    chunks = read_chunks(base)
    d = chunks[1]
    fill_tpl = next(l for l in d["layers"] if l["mode"] == 1)
    shape_tpl = next(s for s in d["shapes"] if s["shape"]["type"] == "Custom" and "leftupRadius" in s)
    layers, shapes, layout = [], [], []
    W = len(powers) * pitch - (pitch - size)
    H = len(rows) * pitch - (pitch - size)
    x0 = center[0] - W / 2
    y0 = (WORK_H - center[1]) - H / 2
    for r, row in enumerate(rows):
        if row.get("pulse") is not None and int(row["pulse"]) not in MOPA_PULSES:
            raise ValueError(f"row {r}: pulse {row['pulse']} not in {MOPA_PULSES}")
        for c, pw in enumerate(powers):
            L = copy.deepcopy(fill_tpl)
            name = f"r{r + 1}c{c + 1}"
            L["name"] = L["layer"] = name
            hue = (r * len(powers) + c) * 360 // (len(rows) * len(powers))
            import colorsys
            rr, gg, bb = colorsys.hsv_to_rgb(hue / 360, 0.75, 0.9)
            L["color"] = L["originalColor"] = "#%02x%02x%02x" % (int(rr * 255), int(gg * 255), int(bb * 255))
            p = L["params"][L["mode"]]
            p["power"] = pw
            p["speed"] = int(row.get("speed", 2000) * 60)
            p["pulse"] = int(row.get("pulse", p["pulse"]))
            p["frequency"] = int(row.get("frequency", p["frequency"]))
            p["fillInterval"] = float(row.get("interval", p["fillInterval"]))
            p["workNum"] = int(row.get("passes", 1))
            L["output"] = True
            layers.append(L)
            sx, sy = x0 + c * pitch, y0 + r * pitch
            shapes.append(_square_shape(shape_tpl, sx, sy, size, len(layers) - 1))
            layout.append(dict(layer=name, row=r + 1, col=c + 1, label=row.get("label", ""), power=pw,
                               x_mm=round(sx, 2), y_ruler_top_mm=round(WORK_H - sy, 2)))
    if marker:  # orientation dot left of row 1, preset-ish settings on its own layer
        L = copy.deepcopy(fill_tpl)
        L["name"] = L["layer"] = "mark"
        L["color"] = L["originalColor"] = "#000000"
        layers.append(L)
        shapes.append(_square_shape(shape_tpl, x0 - 3.5, y0 + size / 2 - 1, 2.0, len(layers) - 1))
    d["layers"] = layers
    d["shapes"] = shapes
    write_chunks(out, chunks)
    return dict(out=str(Path(out).resolve()), grid_mm=[round(W, 2), round(H, 2)],
                bbox_ruler=dict(x=[round(x0, 2), round(x0 + W, 2)], y=[round(center[1] - H / 2, 2), round(center[1] + H / 2, 2)]),
                cells=layout)


def translate(path, out, dx_mm, dy_ruler_mm):
    """Move every shape by (dx, dy) in canvas ruler mm (+y = up).
    Grouped text renders from originShapes[*].shape.transform, so both transforms are
    shifted (shifting only shape.transform leaves grouped text behind)."""
    chunks = read_chunks(path)
    n = 0
    for s in chunks[1]["shapes"]:
        t = s["shape"]["transform"]
        t["dx"] += dx_mm
        t["dy"] -= dy_ruler_mm
        n += 1
        for o in s.get("originShapes") or []:
            ot = o.get("shape", {}).get("transform")
            if ot:
                ot["dx"] += dx_mm
                ot["dy"] -= dy_ruler_mm
    write_chunks(out, chunks)
    return dict(out=str(Path(out).resolve()), shapes_moved=n, dx=dx_mm, dy=dy_ruler_mm)


# ---- 3-dot alignment --------------------------------------------------------------
def _bbox_internal(shape):
    """(x0, y0, x1, y1) of one shape in internal mm (y down): its points through the full transform
    (x' = m11 x + m21 y + dx ; y' = m12 x + m22 y + dy), so rotated shapes are measured correctly."""
    sh = shape["shape"]
    t = sh["transform"]
    if sh.get("path"):
        pts = [(p["p"]["x"], p["p"]["y"]) for p in sh["path"]]
    else:
        r = sh["rect"]
        pts = [(r["x"], r["y"]), (r["x"] + r["w"], r["y"]), (r["x"], r["y"] + r["h"]), (r["x"] + r["w"], r["y"] + r["h"])]
    xs = [t["m11"] * x + t["m21"] * y + t["dx"] for x, y in pts]
    ys = [t["m12"] * x + t["m22"] * y + t["dy"] for x, y in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def design_center(path):
    """Centre of the bounding box of every shape in a project, in ruler mm (+y up)."""
    boxes = [_bbox_internal(s) for s in read_chunks(path)[1]["shapes"]]
    if not boxes:
        raise ValueError("project has no shapes")
    return ((min(b[0] for b in boxes) + max(b[2] for b in boxes)) / 2,
            WORK_H - (min(b[1] for b in boxes) + max(b[3] for b in boxes)) / 2)


def make_align_dots(base, out, center, diameter, angles=(90, 180, 0), size=0.6):
    """Write a scratch project holding N tiny dots on a circle (centre in ruler mm, +y up).
    Frame traces the bounding box of the dots, so with the default angles (top, left, right)
    the frame's side lines touch the object's left, right and top edge and its bottom line
    runs through the middle. Move the object until that holds, then `align-place` the design.
    `base` = any project that has a fill layer and a plain shape to copy from."""
    import copy
    import math
    chunks = read_chunks(base)
    d = chunks[1]
    fill_tpl = next(l for l in d["layers"] if l["mode"] == 1)
    shape_tpl = next(s for s in d["shapes"] if s["shape"]["type"] == "Custom" and "leftupRadius" in s)
    L = copy.deepcopy(fill_tpl)
    L["name"] = L["layer"] = "align"
    L["color"] = L["originalColor"] = "#ff0000"
    p = L["params"][L["mode"]]
    p["power"], p["speed"], p["workNum"] = 1, 6000 * 60, 1   # alignment only: 1 % at 6000 mm/s leaves no mark
    L["output"] = True
    dots, shapes = [], []
    for a in angles:
        x = center[0] + diameter / 2 * math.cos(math.radians(a))
        y = center[1] + diameter / 2 * math.sin(math.radians(a))
        shapes.append(_square_shape(shape_tpl, x - size / 2, (WORK_H - y) - size / 2, size, 0))
        dots.append(dict(angle=a, x=round(x, 3), y=round(y, 3)))
    d["layers"], d["shapes"] = [L], shapes
    write_chunks(out, chunks)
    xs, ys = [q["x"] for q in dots], [q["y"] for q in dots]
    info = dict(project=str(Path(out).resolve()), center=list(center), diameter=diameter, dots=dots,
                frame_box=dict(x=[round(min(xs) - size / 2, 2), round(max(xs) + size / 2, 2)],
                               y=[round(min(ys) - size / 2, 2), round(max(ys) + size / 2, 2)]))
    Path(str(out) + ".align.json").write_text(json.dumps(info, indent=2))
    return info


def align_place(design, align_json, out=None, shift=(0.0, 0.0)):
    """Move `design` so the centre of its bounding box sits on the aligned centre (+ optional shift)."""
    a = json.loads(Path(align_json).read_text())
    cx, cy = design_center(design)
    dx, dy = a["center"][0] + shift[0] - cx, a["center"][1] + shift[1] - cy
    res = translate(design, out or design, dx, dy)
    res.update(center_before=[round(cx, 3), round(cy, 3)], center_after=[round(cx + dx, 3), round(cy + dy, 3)])
    return res


def rotate(path, out, degrees_ccw, about=None):
    """Rotate every shape by `degrees_ccw` (counter-clockwise as seen on screen) about `about`
    = (x, y_ruler) mm, default the centre of the design's bounding box. Edits each shape's transform."""
    import math
    chunks = read_chunks(path)
    cx, cy = about if about else design_center(path)
    px, py = cx, WORK_H - cy                      # pivot in internal mm (y down)
    a = math.radians(degrees_ccw)
    c, s = math.cos(a), math.sin(a)
    R = ((c, s), (-s, c))                         # y-down coordinates: visual CCW
    n = 0
    for sh in chunks[1]["shapes"]:
        for obj in [sh["shape"]] + [o.get("shape", {}) for o in sh.get("originShapes") or []]:
            t = obj.get("transform")
            if not t:
                continue
            A = ((t["m11"], t["m21"]), (t["m12"], t["m22"]))          # x' = m11 x + m21 y + dx ; y' = m12 x + m22 y + dy
            B = tuple(tuple(sum(R[i][k] * A[k][j] for k in range(2)) for j in range(2)) for i in range(2))
            tx, ty = t["dx"] - px, t["dy"] - py
            t["m11"], t["m21"], t["m12"], t["m22"] = B[0][0], B[0][1], B[1][0], B[1][1]
            t["dx"] = R[0][0] * tx + R[0][1] * ty + px
            t["dy"] = R[1][0] * tx + R[1][1] * ty + py
        n += 1
    write_chunks(out, chunks)
    return dict(out=str(Path(out).resolve()), shapes_rotated=n, degrees_ccw=degrees_ccw, about=[round(cx, 3), round(cy, 3)])
