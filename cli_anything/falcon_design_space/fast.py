"""Fast, verified control paths for Falcon Design Space (added 2026-12-03).

Measured on this PC (3862x2182 window, 150% DPI):
  * Falcon's QML UI exposes no UIA controls (only window + title bar), and Falcon
    opens no local port, so there's no API. Control = project file + GUI input.
  * Project file (.fds) read/write is exact and instant (see fds.py). Falcon loads
    file-written values (verified: speed/power/passes/pulse/frequency/interval).
  * Windows OCR reads the layer panel in ~0.1 s (speed/power reliably; single-digit
    passes via glyph templates in digits.json), so changes are verified without
    screenshots being viewed.
  * One CLI process costs ~0.4 s (pywinauto import + window lookup), so `run`
    batches many steps in one process.

All geometry is expressed in logical pixels (96 dpi) anchored to window edges and
scaled by the window DPI, so it survives resizes as long as Falcon's layout holds.
"""
import json
import re
import time
from pathlib import Path

from . import fds

DIGITS_FILE = Path(__file__).with_name("digits.json")

# ---- layout (logical px; negative x = from right edge) -------------------------
PANEL = dict(left=-368, top=287, bottom_margin=200)      # layer list region
COL = dict(speed=-309, power=-169, passes=-87, adv=-36)  # field centres from right edge
TITLE = (190, 60, 870, 98)                               # project name, left anchored
TOOLBAR = (660, 127, 1470, 167)                          # Position/Size/Rotate values
AWAY = (-575, 1133)                                      # empty canvas margin for blur clicks (x from right)


def _s(window):
    from .cli import dpi_scale
    return dpi_scale(window)


def _size(window):
    from .cli import rect_of
    _, _, w, h = rect_of(window)
    return w, h


def to_px(window, x, y):
    """Logical (x from left, or negative = from right) -> window pixels."""
    s = _s(window)
    w, _ = _size(window)
    px = x * s if x >= 0 else w + x * s
    return int(round(px)), int(round(y * s))


def grab(window):
    img = window.capture_as_image()
    if img is None:
        raise ValueError("Capture failed (window minimized/off-screen?)")
    return img


def ocr_region(window, rect_px, scale=2.0, img=None):
    """OCR a window-pixel rect; returns lines with words in WINDOW pixel coords."""
    from . import ocr
    img = img or grab(window)
    x0, y0, x1, y1 = rect_px
    lines = ocr.recognize(img.crop((x0, y0, x1, y1)), scale)
    for line in lines:
        for wd in line["words"]:
            wd["x"] += x0
            wd["y"] += y0
            wd["cx"] = wd["x"] + wd["w"] / 2
            wd["cy"] = wd["y"] + wd["h"] / 2
    return lines


def find_text(window, text, rect_px=None, img=None, exact=True):
    """Find a phrase (case-insensitive, whole words unless exact=False) via OCR; returns list of {text, cx, cy, rect}."""
    w, h = _size(window)
    rect_px = rect_px or (0, 0, w, h)
    want = text.lower().split()
    hits = []
    for line in ocr_region(window, rect_px, 1.5, img):
        words = line["words"]
        toks = [x["text"].lower() for x in words]
        for i in range(len(toks) - len(want) + 1):
            seg = toks[i:i + len(want)]
            ok = seg == want if exact else all(a in b for a, b in zip(want, seg))
            if ok:
                ws = words[i:i + len(want)]
                x0 = min(x["x"] for x in ws); y0 = min(x["y"] for x in ws)
                x1 = max(x["x"] + x["w"] for x in ws); y1 = max(x["y"] + x["h"] for x in ws)
                hits.append(dict(text=" ".join(x["text"] for x in ws), cx=round((x0 + x1) / 2),
                                 cy=round((y0 + y1) / 2), rect=[round(x0), round(y0), round(x1 - x0), round(y1 - y0)]))
    return hits


# ---- digits (single-glyph passes field) ----------------------------------------

def _glyph(img_l):
    """Binarize, crop to ink, normalise to 12x18 list of 0/1."""
    bw = img_l.point(lambda v: 255 if v < 150 else 0)
    box = bw.getbbox()
    if not box:
        return None
    g = bw.crop(box).resize((12, 18))
    data = g.get_flattened_data() if hasattr(g, "get_flattened_data") else g.getdata()
    return [1 if v > 127 else 0 for v in data]


def _load_digits():
    return json.loads(DIGITS_FILE.read_text()) if DIGITS_FILE.exists() else {}


def read_digit_field(img, cx, cy, s):
    """Read a short integer field centred at (cx, cy) using glyph templates."""
    crop = img.crop((int(cx - 14 * s), int(cy - 13 * s), int(cx + 14 * s), int(cy + 13 * s))).convert("L")
    # split into glyphs by empty columns
    bw = crop.point(lambda v: 255 if v < 150 else 0)
    w, h = bw.size
    px = bw.load()
    cols = [any(px[x, y] for y in range(h)) for x in range(w)]
    spans, start = [], None
    for x, on in enumerate(cols + [False]):
        if on and start is None:
            start = x
        elif not on and start is not None:
            spans.append((start, x)); start = None
    templates = _load_digits()
    out, glyphs = "", []
    for a, b in spans:
        g = _glyph(crop.crop((a, 0, b, h)))
        if g is None:
            continue
        glyphs.append(g)
        if not templates:
            out += "?"
            continue
        best = min(templates.items(), key=lambda kv: min(sum(p != q for p, q in zip(g, t)) for t in kv[1]))
        dist = min(sum(p != q for p, q in zip(g, t)) for t in best[1])
        out += best[0] if dist <= 40 else "?"
    return (out or None), glyphs


def calibrate_digits(window, expected):
    """expected: list of passes values per visible layer row (top->bottom)."""
    img = grab(window)
    s = _s(window)
    rows = layer_rows(window, img)
    if len(rows) < len(expected):
        raise ValueError(f"found {len(rows)} rows, expected {len(expected)}")
    if panel_dimmed(window, img):
        raise ValueError("UI is dimmed by a modal/popup; dismiss it before calibrating")
    data = _load_digits()
    px, _ = to_px(window, COL["passes"], 0)
    for row, val in zip(rows, expected):
        _, glyphs = read_digit_field(img, px, row, s)
        if len(glyphs) != len(str(val)):
            continue
        for ch, g in zip(str(val), glyphs):
            data.setdefault(ch, [])
            if g not in data[ch]:
                data[ch].append(g)
    DIGITS_FILE.write_text(json.dumps(data))
    return {k: len(v) for k, v in sorted(data.items())}


# ---- layer panel ---------------------------------------------------------------

def layer_rows(window, img=None):
    """Window-pixel y of each layer row's input line, found via the 'mm/s' unit labels."""
    w, h = _size(window)
    s = _s(window)
    x0 = int(w + PANEL["left"] * s)
    rect = (x0, int(PANEL["top"] * s), w, int(h - PANEL["bottom_margin"] * s))
    ys = []
    for line in ocr_region(window, rect, 1.5, img):
        for wd in line["words"]:
            if wd["text"].lower().replace(" ", "") in ("mm/s", "mmls", "mm/5"):
                ys.append(round(wd["cy"]))
    ys = sorted(set(ys))
    dedup = []
    for y in ys:
        if not dedup or y - dedup[-1] > 20 * s:
            dedup.append(y)
    return dedup


def _num(text):
    m = re.search(r"-?\d+(?:\.\d+)?", text.replace(",", "."))
    return float(m.group()) if m else None


def panel_dimmed(window, img):
    """True when a modal overlay darkens the UI (input fields stop being white)."""
    s = _s(window)
    w, h = _size(window)
    rows = layer_rows(window, img)
    if not rows:
        return True
    cx, _ = to_px(window, COL["speed"], 0)
    probe = img.convert("L").crop((int(cx - 40 * s), rows[0] - 4, int(cx - 20 * s), rows[0] + 4))
    vals = list(probe.get_flattened_data()) if hasattr(probe, "get_flattened_data") else list(probe.getdata())
    # field interior is white (~255) normally; ~90 under a modal. Digits are excluded by the
    # probe position (left of the number text start is padding).
    return max(vals) < 200


def read_layers(window, img=None):
    img = img or grab(window)
    s = _s(window)
    if panel_dimmed(window, img):
        raise ValueError("UI is dimmed by a modal/popup; dismiss it before reading layers")
    rows = layer_rows(window, img)
    out = []
    for i, y in enumerate(rows):
        vals = {}
        for key in ("speed", "power"):
            cx, _ = to_px(window, COL[key], 0)
            half = 60 * s if key == "speed" else 30 * s
            lines = ocr_region(window, (int(cx - half), int(y - 14 * s), int(cx + half), int(y + 14 * s)), 3.0, img)
            vals[key] = _num(" ".join(l["text"] for l in lines))
        px, _ = to_px(window, COL["passes"], 0)
        passes, _ = read_digit_field(img, px, y, s)
        vals["passes"] = int(passes) if passes and passes.isdigit() else None
        out.append(dict(row=i, y=y, **vals))
    return out


def norm_title(t):
    """Fold OCR look-alikes so 'Test1' == 'Testi', 'O' == '0'."""
    t = t.lower().strip()
    return t.translate(str.maketrans({"1": "i", "l": "i", "|": "i", "!": "i", "0": "o"})).replace(" ", "")


def read_title(window, img=None):
    x0, y0 = to_px(window, TITLE[0], TITLE[1])
    x1, y1 = to_px(window, TITLE[2], TITLE[3])
    return " ".join(l["text"] for l in ocr_region(window, (x0, y0, x1, y1), 2.0, img)).strip()


def read_toolbar(window, img=None):
    x0, y0 = to_px(window, TOOLBAR[0], TOOLBAR[1])
    x1, y1 = to_px(window, TOOLBAR[2], TOOLBAR[3])
    words = [l["text"] for l in ocr_region(window, (x0, y0, x1, y1), 2.0, img)]
    keys = ["x", "y", "w", "h", "rotate"]
    nums = [_num(t) for t in words]
    nums = [n for n in nums if n is not None]
    return dict(zip(keys, nums), raw=words)


def save_prompt(window, img=None):
    """Detect Falcon's in-app 'Save the current project?' modal; return Yes/No centres."""
    w, h = _size(window)
    img = img or grab(window)
    rect = (int(w * 0.3), int(h * 0.35), int(w * 0.7), int(h * 0.65))
    if not find_text(window, "save the current project", rect, img, exact=False):
        return None
    yes = [x for x in find_text(window, "Yes", rect, img, exact=True)]
    no = [x for x in find_text(window, "No", rect, img, exact=True)]
    return dict(yes=(yes[0]["cx"], yes[0]["cy"]) if yes else None, no=(no[0]["cx"], no[0]["cy"]) if no else None)


# ---- Falcon's own log (event signals without screenshots) -----------------------
LOG_DIR = Path.home() / "AppData" / "Local" / "Falcon Design Space" / "Logs"
LOG_IMPORT_DONE = "项目导入完成"          # "[qml] project import complete" after every open
LOG_UPLOAD = "[processing-upload]"       # a job was sent to the machine


def log_path():
    files = sorted(LOG_DIR.glob("fds_*.log"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def log_offset():
    p = log_path()
    return (p, p.stat().st_size) if p else (None, 0)


def log_since(mark):
    p, off = mark
    cur = log_path()
    if cur is None:
        return []
    if p != cur:
        off = 0
    with open(cur, "rb") as f:
        f.seek(off)
        return f.read().decode("utf-8", "replace").splitlines()


def log_tail(lines=50, grep=None, minutes=None):
    import datetime as dt
    p = log_path()
    if not p:
        return []
    text = p.read_bytes()[-2_000_000:].decode("utf-8", "replace").splitlines()
    if minutes:
        cutoff = (dt.datetime.now() - dt.timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
        text = [l for l in text if l[1:20] >= cutoff]
    if grep:
        text = [l for l in text if re.search(grep, l, re.I)]
    # redact anything token-like before it reaches a transcript
    text = [re.sub(r"(token|key|sign|auth|password)\s*[=:]\s*\S+", r"\1=<redacted>", l, flags=re.I) for l in text]
    return text[-lines:]


def poll(fn, timeout, interval=0.15):
    end = time.time() + timeout
    while True:
        v = fn()
        if v or time.time() >= end:
            return v
        time.sleep(interval)


# ---- named buttons (logical px, anchors: tl/tr/bl/br from corners, c from window centre) ----
# Measured 2026-12-03 at 150% DPI on a 3862x2182 window. Verify with `button NAME --dry-run`.
BUTTONS = {
    "autofocus":      ("br", -211.3, -132.7, True),   # machine action
    "frame":          ("br", -211.3, -88.0, True),    # machine action (moves head)
    "go_processing":  ("br", -211.3, -44.7, True),    # opens Processing Confirmation
    "camera":         ("tr", -532.0, 78.7, True),     # opens Camera Positioning popover
    "camera_capture": ("tr", -554.7, 127.3, True),    # capture button inside that popover
    "start":          ("c", 370.7, 296.7, False),     # Processing Confirmation -> Start
    "lid_ok":         ("c", 70.7, 84.7, False),       # "Stop on Lid Open is disabled" -> OK
    "done":           ("c", 456.0, 292.7, False),     # Processing Completed -> Done
    "prompt_no":      ("c", -74.0, 66.0, False),      # "Save the current project?" -> No
    "prompt_yes":     ("c", 69.3, 66.0, False),
}
CAM_JPG = Path.home() / "AppData" / "Local" / "Falcon Design Space" / "image" / "cam.jpg"


def button_px(window, name):
    anchor, x, y, machine = BUTTONS[name]
    s = _s(window)
    w, h = _size(window)
    if anchor == "c":
        return int(round(w / 2 + x * s)), int(round(h / 2 + y * s)), machine
    px = (w if "r" in anchor else 0) + x * s
    py = (h if "b" in anchor else 0) + y * s
    return int(round(px)), int(round(py)), machine


def find_text_any(window, text, rect_px=None, img=None):
    """find_text, then retry on an inverted image (white text on dark buttons, e.g. 'OK', 'Start')."""
    hits = find_text(window, text, rect_px, img)
    if hits:
        return hits
    from PIL import ImageOps
    img = img or grab(window)
    inv = ImageOps.invert(img.convert("RGB"))
    return find_text(window, text, rect_px, inv)


def progress_since(mark):
    """Latest job progress / pause / end / alarm seen in Falcon's log since `mark`."""
    st = dict(uploaded=False, progress=None, paused=False, ended=False, alarms=[])
    for l in log_since(mark):
        if LOG_UPLOAD in l and "success= true" in l:
            st["uploaded"] = True
        m = re.findall(r'progress[^0-9]*([0-9.]+)', l)
        if m:
            st["progress"] = float(m[-1])
        if "pause engraver: true" in l:
            st["paused"] = True
        # "deviceState end from= A to= B" is logged on EVERY state change, including the job start,
        # so only count it as the end once progress has been reported and the machine returns to idle (1).
        ds = re.search(r"deviceState end from= *(\d+) to= *(\d+)", l)
        if ds and ds.group(2) == "1" and st["progress"] is not None:
            st["ended"] = True
        if st["progress"] is not None and st["progress"] >= 100:
            st["ended"] = True
        a = re.search(r'"module\\?":\\?"alarm\\?",\\?"type\\?":(\d+),\\?"code\\?":\\?"(\d+)', l)
        if a and a.group(1) != "0":
            st["alarms"].append(dict(type=int(a.group(1)), code=a.group(2)))
    return st
