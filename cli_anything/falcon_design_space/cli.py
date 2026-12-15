"""Operate a locally running Falcon Design Space (Qt/QML) window.

Falcon exposes almost nothing through UI Automation (only its TitleBar), so the
main workflow is visual: take a screenshot, read control positions off it, then
send window-relative mouse clicks / keyboard input, then screenshot again to
verify. Native Windows dialogs (file open/save) DO expose UIA controls, so the
original UIA commands (inspect/invoke/set/select/file) still work on those.

Coordinates are pixels in the full-window screenshot produced by `screenshot`
(physical pixels, origin = window's top-left corner).

Safety: clicks inside protected zones (machine-facing controls such as Frame,
Go Processing, Autofocus, device/connection, camera) are refused unless
--allow-machine is given. Zones live in safety.json next to this file.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import sys
import time

DEFAULT_EXE = r"C:\Program Files\Falcon Design Space\FalconDesignSpace.exe"
SAFETY_FILE = Path(__file__).with_name("safety.json")
SEND_KEYS_SPECIAL = set("{}+^%~()")


# --------------------------------------------------------------------------- helpers

def _dpi_aware():
    try:  # PER_MONITOR_AWARE_V2 so capture and click coordinates are physical pixels
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


def describe(control):
    info = control.element_info
    return dict(name=info.name, id=info.automation_id, type=info.control_type,
                enabled=control.is_enabled(), visible=control.is_visible())


def rect_of(window):
    r = window.rectangle()
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def dpi_scale(window):
    try:
        return ctypes.windll.user32.GetDpiForWindow(window.handle) / 96.0
    except Exception:
        return 1.0


def load_safety():
    if SAFETY_FILE.exists():
        return json.loads(SAFETY_FILE.read_text(encoding="utf-8"))
    return {"zones": [], "blocked_keys": []}


def resolve_zones(window):
    """Return protected zones as window-pixel rects [x, y, w, h]."""
    _, _, ww, wh = rect_of(window)
    s = dpi_scale(window)
    out = []
    for z in load_safety().get("zones", []):
        x, y, w, h = (v * s for v in (z["x"], z["y"], z["w"], z["h"]))
        anchor = z.get("anchor", "tl")
        if "r" in anchor:
            x += ww
        if "b" in anchor:
            y += wh
        out.append(dict(name=z["name"], rect=[round(x), round(y), round(w), round(h)]))
    return out


def zone_hit(window, x, y):
    for z in resolve_zones(window):
        zx, zy, zw, zh = z["rect"]
        if zx <= x < zx + zw and zy <= y < zy + zh:
            return z["name"]
    return None


def process_windows(exe):
    """Visible top-level windows of the Falcon process, including owned dialogs
    (UIA's Desktop().windows() omits owned #32770 dialogs such as Open/Save)."""
    import psutil
    import win32gui
    import win32process
    from pywinauto import Desktop
    handles, cache = [], {}

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid not in cache:
            try:
                cache[pid] = Path(psutil.Process(pid).exe()) == exe
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                cache[pid] = False
        if cache[pid] and win32gui.GetWindowText(hwnd):
            handles.append(hwnd)
        return True

    win32gui.EnumWindows(cb, None)
    desktop = Desktop(backend="uia")
    out = []
    for h in handles:
        try:  # a dialog that is still being created can raise a COM error; skip it this round
            out.append(desktop.window(handle=h).wrapper_object())
        except Exception:
            continue
    return out


def foreground_is_falcon(exe):
    import psutil
    import win32gui
    import win32process
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return False
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    try:
        return Path(psutil.Process(pid).exe()) == exe
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def ensure_focus(window, exe):
    if not foreground_is_falcon(exe):
        try:
            window.set_focus()
        except Exception:
            pass
        time.sleep(0.25)
    if not foreground_is_falcon(exe):
        raise ValueError("Falcon is not the foreground window; refusing to send input.")


def escape_text(text):
    out = []
    for ch in text:
        if ch in SEND_KEYS_SPECIAL:
            out.append("{%s}" % ch)
        elif ch == "\n":
            out.append("{ENTER}")
        elif ch == "\t":
            out.append("{TAB}")
        else:
            out.append(ch)
    return "".join(out)


def capture(window, path, crop=None, zoom=1.0, grid=0, show_zones=False):
    from PIL import ImageDraw, ImageFont
    image = window.capture_as_image()
    if image is None:
        raise ValueError("Capture failed (window minimized or off-screen?).")
    full_w, full_h = image.size
    ox, oy = 0, 0
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("arial.ttf", max(12, int(14 * dpi_scale(window))))
    except Exception:
        font = ImageFont.load_default()
    if show_zones:
        for z in resolve_zones(window):
            x, y, w, h = z["rect"]
            draw.rectangle([x, y, x + w - 1, y + h - 1], outline=(255, 0, 0), width=4)
            draw.text((x + 6, y + 4), "PROTECTED: " + z["name"], fill=(255, 0, 0), font=font)
    if grid:
        for gx in range(0, full_w, grid):
            draw.line([(gx, 0), (gx, full_h)], fill=(255, 0, 255), width=1)
            draw.text((gx + 2, 2), str(gx), fill=(255, 0, 255), font=font)
        for gy in range(0, full_h, grid):
            draw.line([(0, gy), (full_w, gy)], fill=(255, 0, 255), width=1)
            draw.text((2, gy + 2), str(gy), fill=(255, 0, 255), font=font)
    if crop:
        x, y, w, h = crop
        image = image.crop((x, y, x + w, y + h))
        ox, oy = x, y
    if zoom and zoom != 1.0:
        image = image.resize((max(1, int(image.width * zoom)), max(1, int(image.height * zoom))))
    image.save(path, format="PNG")
    return dict(path=str(Path(path).resolve()), size=[image.width, image.height],
                window_size=[full_w, full_h], origin=[ox, oy], zoom=zoom)


# --------------------------------------------------------------------------- CLI

def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--exe", default=os.getenv("FALCON_EXE") or DEFAULT_EXE, help="Falcon executable path")
    p.add_argument("--window", type=int, help="Window handle from `windows` (needed when >1 window)")
    c = p.add_subparsers(dest="command", required=True)

    def after(sub):
        sub.add_argument("--shot", help="Save a screenshot to this path after the action")
        sub.add_argument("--wait", type=float, default=0.6, help="Seconds to wait before --shot (default 0.6)")

    c.add_parser("windows", help="List Falcon top-level windows (main window and dialogs)")
    c.add_parser("info", help="Window rect, DPI scale and resolved protected zones")
    c.add_parser("focus", help="Bring the Falcon window to the foreground")

    s = c.add_parser("screenshot", help="Capture the window to PNG")
    s.add_argument("value", help="Output PNG path")
    s.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"), help="Crop (window pixels)")
    s.add_argument("--zoom", type=float, default=1.0, help="Resize factor after crop (e.g. 2 to read small text)")
    s.add_argument("--grid", type=int, default=0, help="Overlay a labelled grid every N window pixels")
    s.add_argument("--show-zones", action="store_true", help="Outline protected zones in red")

    for name in ("click", "move"):
        s = c.add_parser(name, help=f"{name.title()} at window-relative pixel X Y")
        s.add_argument("x", type=int)
        s.add_argument("y", type=int)
        if name == "click":
            s.add_argument("--button", choices=("left", "right", "middle"), default="left")
            s.add_argument("--double", action="store_true")
            s.add_argument("--allow-machine", action="store_true", help="Permit clicks in protected zones")
        after(s)

    s = c.add_parser("drag", help="Left-drag from X1 Y1 to X2 Y2 (window pixels)")
    for a in ("x1", "y1", "x2", "y2"):
        s.add_argument(a, type=int)
    s.add_argument("--allow-machine", action="store_true")
    after(s)

    s = c.add_parser("scroll", help="Mouse-wheel at X Y; positive = up")
    s.add_argument("x", type=int)
    s.add_argument("y", type=int)
    s.add_argument("clicks", type=int)
    after(s)

    s = c.add_parser("keys", help="Send pywinauto key spec, e.g. '^o', '{ESC}', '^+s', '{TAB 3}'")
    s.add_argument("spec")
    after(s)

    s = c.add_parser("type", help="Type literal text (special chars escaped automatically)")
    s.add_argument("text")
    s.add_argument("--clear", action="store_true", help="Select-all (Ctrl+A) before typing")
    s.add_argument("--enter", action="store_true", help="Press Enter after typing")
    s.add_argument("--tab", action="store_true", help="Press Tab after typing")
    after(s)

    s = c.add_parser("field", help="Set a Falcon numeric/text field: double-click X Y, Ctrl+A, type VALUE, Enter")
    s.add_argument("x", type=int)
    s.add_argument("y", type=int)
    s.add_argument("value")
    s.add_argument("--away", type=int, nargs=2, metavar=("X", "Y"),
                   help="Click this empty spot afterwards to blur the field (must be outside protected zones)")
    s.add_argument("--verify", metavar="PATH",
                   help="Save a cropped close-up around the field after committing (read it to confirm)")
    after(s)

    s = c.add_parser("wait-window", help="Wait until a Falcon window whose title matches REGEX exists")
    s.add_argument("regex")
    s.add_argument("--timeout", type=float, default=10.0)

    # ---- fast paths (project file, OCR, batching) --------------------------------
    def layer_opts(sub):
        sub.add_argument("--layer", required=True, help="Layer name (bv, bz, ...) or index")
        for k, t in (("speed", float), ("power", float), ("pulse", int), ("frequency", int),
                     ("interval", float), ("passes", int)):
            sub.add_argument(f"--{k}", type=t)
        sub.add_argument("--output", choices=("on", "off"), help="Enable/disable layer output")

    s = c.add_parser("project-info", help="Read layer settings + shape counts straight from a .fds file (no GUI)")
    s.add_argument("path")
    s = c.add_parser("project-set", help="Write layer settings into a .fds file (no GUI); .bak kept when in-place")
    s.add_argument("path")
    layer_opts(s)
    s.add_argument("--out", help="Write to this path instead of in-place")
    s = c.add_parser("open", help="Open a .fds in Falcon: Ctrl+O, dialog, save-prompt handling, title verify")
    s.add_argument("path")
    s.add_argument("--if-prompt", choices=("fail", "no", "yes"), default="fail",
                   help="Answer to 'Save the current project?': fail (default, leaves it open), no=discard, yes=save")
    s.add_argument("--timeout", type=float, default=15.0)
    s = c.add_parser("save", help="Ctrl+S and verify (file mtime when --path given, else no error modal)")
    s.add_argument("--path", help="Expected project file, used to verify the write")
    s = c.add_parser("apply", help="project-set + reload in Falcon. If the file is open, saves GUI edits first")
    s.add_argument("path")
    layer_opts(s)
    s.add_argument("--no-save-first", action="store_true")
    s = c.add_parser("read", help="OCR live values: layers | title | toolbar | all")
    s.add_argument("what", choices=("layers", "title", "toolbar", "all"))
    s = c.add_parser("find", help="Locate on-screen text via OCR; --click to click it (zone guard applies)")
    s.add_argument("text")
    s.add_argument("--click", action="store_true")
    s.add_argument("--nth", type=int, default=0)
    s.add_argument("--contains", action="store_true", help="Substring match instead of whole words")
    s.add_argument("--region", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    s.add_argument("--allow-machine", action="store_true")
    s = c.add_parser("layer", help="Edit a layer row in the GUI (row index from top) and verify with OCR")
    s.add_argument("row", type=int)
    s.add_argument("--speed", type=float)
    s.add_argument("--power", type=float)
    s.add_argument("--passes", type=int)
    s = c.add_parser("calibrate-digits", help="Learn passes-digit glyphs from the visible rows (give true values)")
    s.add_argument("values", type=int, nargs="+")
    s = c.add_parser("button", help="Click a named button (see fast.BUTTONS); machine buttons need --allow-machine")
    s.add_argument("name")
    s.add_argument("--dry-run", action="store_true", help="Only report the resolved pixel position")
    s.add_argument("--allow-machine", action="store_true")
    s = c.add_parser("camera", help="Capture a new camera image (needs --allow-machine); waits for cam.jpg to update")
    s.add_argument("--save", help="Copy the new cam.jpg here")
    s.add_argument("--allow-machine", action="store_true")
    s = c.add_parser("run-job", help="Go Processing -> Start -> lid OK -> verify upload -> follow progress. Needs --allow-machine")
    s.add_argument("--allow-machine", action="store_true")
    s.add_argument("--follow", action="store_true", help="Wait until the job ends and report pause/alarms")
    s.add_argument("--timeout", type=float, default=900)
    s = c.add_parser("project-move", help="Move every shape in a .fds by DX DY mm (ruler coords, +y up); grouped text included")
    s.add_argument("path")
    s.add_argument("dx", type=float)
    s.add_argument("dy", type=float)
    s.add_argument("--out")
    s = c.add_parser("project-rotate", help="Rotate every shape in a .fds by DEG counter-clockwise (as seen on screen) about the design centre")
    s.add_argument("path")
    s.add_argument("degrees", type=float)
    s.add_argument("--about", type=float, nargs=2, metavar=("X", "Y"), help="pivot in ruler mm (default: design centre)")
    s.add_argument("--out")
    s = c.add_parser("align-dots", help="Write a scratch project of 3 tiny dots on a circle to Frame against a real object")
    s.add_argument("base", help="any .fds with a fill layer and a rectangle to copy from")
    s.add_argument("out")
    s.add_argument("--center", type=float, nargs=2, required=True, metavar=("X", "Y"), help="object centre, ruler mm (+y up)")
    s.add_argument("--diameter", type=float, required=True, help="object diameter in mm")
    s.add_argument("--angles", type=float, nargs="+", default=[90, 180, 0], help="dot angles in degrees (default top, left, right)")
    s.add_argument("--size", type=float, default=0.6)
    s = c.add_parser("align-place", help="Centre a design on the aligned object from align-dots (writes in place unless --out)")
    s.add_argument("design")
    s.add_argument("align_json")
    s.add_argument("--shift", type=float, nargs=2, default=[0.0, 0.0], metavar=("DX", "DY"), help="fine correction, ruler mm")
    s.add_argument("--out")
    s = c.add_parser("log", help="Tail Falcon's own log (redacted). --uploads checks for jobs sent to the laser")
    s.add_argument("--lines", type=int, default=30)
    s.add_argument("--grep")
    s.add_argument("--minutes", type=float, help="Only lines from the last N minutes")
    s.add_argument("--uploads", action="store_true", help="Report [processing-upload] lines (job sends) in the window")
    s = c.add_parser("run", help="Run several commands in ONE process: lines or ';;'-separated, or @file")
    s.add_argument("script")
    s.add_argument("--keep-going", action="store_true")

    # original UIA commands (useful for native file dialogs)
    for command in ("inspect", "invoke", "set", "select", "file"):
        sub = c.add_parser(command, help="UIA: " + command)
        if command != "inspect":
            sub.add_argument("--name", help="Exact accessible name")
            sub.add_argument("--id", help="Exact automation ID")
            sub.add_argument("--type", help="Exact UIA control type")
        if command in ("set", "select", "file"):
            sub.add_argument("value")
    return p


def run(args):
    if sys.platform != "win32":
        raise ValueError("Run this command in the interactive Windows desktop session.")
    _dpi_aware()
    from pywinauto import keyboard, mouse

    exe = Path(args.exe).resolve(strict=True)

    # ---- commands that need no window
    from . import fds
    if args.command == "project-info":
        return fds.summary(args.path)
    if args.command == "project-set":
        return fds.set_layer(args.path, args.out or args.path, args.layer, _layer_changes(args))
    if args.command == "run":
        return _run_script(args)
    if args.command == "project-move":
        return fds.translate(args.path, args.out or args.path, args.dx, args.dy)
    if args.command == "project-rotate":
        return fds.rotate(args.path, args.out or args.path, args.degrees, tuple(args.about) if args.about else None)
    if args.command == "align-dots":
        return fds.make_align_dots(args.base, args.out, tuple(args.center), args.diameter, tuple(args.angles), args.size)
    if args.command == "align-place":
        return fds.align_place(args.design, args.align_json, args.out, tuple(args.shift))
    if args.command == "log":
        from . import fast
        lines = fast.log_tail(args.lines, args.grep, args.minutes)
        out = dict(log=str(fast.log_path()), lines=lines)
        if args.uploads:
            out["uploads"] = fast.log_tail(1000, re.escape(fast.LOG_UPLOAD), args.minutes)
            out["machine_idle"] = not out["uploads"]
        return out

    windows = process_windows(exe)

    if args.command == "windows":
        return [dict(handle=w.handle, title=w.window_text(), rect=list(rect_of(w))) for w in windows]
    if args.command == "wait-window":
        end = time.time() + args.timeout
        rx = re.compile(args.regex)
        while time.time() < end:
            hits = [w for w in process_windows(exe) if rx.search(w.window_text() or "")]
            if hits:
                return [dict(handle=w.handle, title=w.window_text()) for w in hits]
            time.sleep(0.3)
        raise ValueError(f"No Falcon window matching {args.regex!r} within {args.timeout}s")

    matches = [w for w in windows if args.window is None or w.handle == args.window]
    if args.window is None and len(matches) > 1:
        main = [w for w in matches if w.window_text() == "Falcon Design Space"]
        matches = main if len(main) == 1 else matches
    if len(matches) != 1:
        raise ValueError(f"Expected one Falcon window, found {len(matches)}. Use `windows` and pass --window HANDLE.")
    window = matches[0]
    left, top, width, height = rect_of(window)

    def finish(result):
        if getattr(args, "shot", None):
            time.sleep(args.wait)
            result["shot"] = capture(window, args.shot)["path"]
        return result

    def guard(x, y):
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(f"({x},{y}) is outside the window ({width}x{height}).")
        zone = zone_hit(window, x, y)
        if zone and not getattr(args, "allow_machine", False):
            raise ValueError(f"({x},{y}) is in protected zone '{zone}'. Refused; pass --allow-machine "
                             "only with the operator's explicit OK.")
        return zone

    from . import fast
    t0 = time.perf_counter()

    def click_at(x, y, double=False):
        guard(x, y)
        ensure_focus(window, exe)
        (mouse.double_click if double else mouse.click)(coords=(left + x, top + y))

    def set_field(x, y, value):
        guard(x, y)
        ensure_focus(window, exe)
        mouse.double_click(coords=(left + x, top + y))
        time.sleep(0.2)
        keyboard.send_keys("{END}{BACKSPACE 24}", pause=0.01)
        keyboard.send_keys(escape_text(str(value)), with_spaces=True, pause=0.02)
        keyboard.send_keys("{ENTER}")
        time.sleep(0.15)

    def blur():
        ax, ay = fast.to_px(window, *fast.AWAY)
        click_at(ax, ay)

    def do_open(path, if_prompt, timeout):
        path = Path(path).resolve(strict=True)
        mark = fast.log_offset()
        ensure_focus(window, exe)
        keyboard.send_keys("{ESC}")
        keyboard.send_keys("^o")
        dlg = fast.poll(lambda: [w for w in process_windows(exe) if w.window_text() == "Open Project"], 10)
        if not dlg:
            raise ValueError("Open Project dialog did not appear")
        dlg = dlg[0]
        edit = [ctl for ctl in dlg.descendants() if ctl.element_info.automation_id == "1148"
                and ctl.element_info.control_type == "Edit"][0]
        edit.iface_value.SetValue(str(path))
        [ctl for ctl in dlg.descendants() if ctl.element_info.automation_id == "1"
         and ctl.element_info.control_type == "Button"][0].iface_invoke.Invoke()
        want = path.stem.lower()
        answered = None
        # Wait for the native dialog to close before judging anything on the canvas.
        fast.poll(lambda: not [w for w in process_windows(exe) if w.window_text() == "Open Project"], 5)
        closed_at = time.time()
        grace = 3.0  # Falcon's save prompt can take 1-2 s to appear; title alone is not proof of a reload
        end = time.time() + timeout
        title = ""
        while time.time() < end:
            img = fast.grab(window)
            prompt = fast.save_prompt(window, img) if answered is None else None
            if not prompt:
                title = fast.read_title(window, img)
                imported = any(fast.LOG_IMPORT_DONE in l for l in fast.log_since(mark))
                settled = imported or time.time() - closed_at > grace + (2 if answered else 0)
                if fast.norm_title(title) == fast.norm_title(want) and settled:
                    time.sleep(0.6)  # let the layer panel repaint
                    return dict(action="open", path=str(path), title=title, prompt=answered,
                                import_logged=imported, seconds=round(time.perf_counter() - t0, 2))
            if prompt:
                if if_prompt == "fail":
                    raise ValueError("Falcon asks 'Save the current project?'. Re-run with --if-prompt no "
                                     "(discard) or yes (save). The modal is still open.")
                target = prompt["yes" if if_prompt == "yes" else "no"]
                if not target:
                    raise ValueError("Save prompt found but its buttons were not located")
                click_at(*target)
                answered = if_prompt
            time.sleep(0.2)
        raise ValueError(f"Title did not become {path.stem!r} within {timeout}s (last: {title!r})")

    if args.command == "open":
        return do_open(args.path, args.if_prompt, args.timeout)

    if args.command == "save":
        before = Path(args.path).stat().st_mtime if args.path else None
        ensure_focus(window, exe)
        keyboard.send_keys("^s")
        if args.path:
            ok = fast.poll(lambda: Path(args.path).stat().st_mtime != before, 8)
            if not ok:
                raise ValueError("File mtime did not change after Ctrl+S")
        else:
            time.sleep(0.8)
        return dict(action="save", verified_by="mtime" if args.path else "none",
                    seconds=round(time.perf_counter() - t0, 2))

    if args.command == "apply":
        path = Path(args.path).resolve(strict=True)
        is_open = fast.norm_title(fast.read_title(window)) == fast.norm_title(path.stem)
        saved = False
        if is_open and not args.no_save_first:
            before = path.stat().st_mtime
            ensure_focus(window, exe)
            keyboard.send_keys("{ESC}")
            keyboard.send_keys("^s")
            if not fast.poll(lambda: path.stat().st_mtime != before, 8):
                raise ValueError("Ctrl+S did not update the file; refusing to overwrite GUI edits")
            saved = True
        layer = fds.set_layer(path, path, args.layer, _layer_changes(args))
        opened = do_open(path, "no" if is_open else "fail", 15)
        live = fast.read_layers(window)
        row = live[layer["index"]] if layer["index"] < len(live) else None
        checks = {}
        if row:
            for k in ("speed", "power", "passes"):
                if row.get(k) is not None:
                    checks[k] = abs(row[k] - layer[k]) < 0.051
        return dict(action="apply", layer=layer, saved_gui_first=saved, reopened=opened,
                    live=row, verified=checks, seconds=round(time.perf_counter() - t0, 2))

    if args.command == "read":
        img = fast.grab(window)
        out = {}
        if args.what in ("title", "all"):
            out["title"] = fast.read_title(window, img)
        if args.what in ("toolbar", "all"):
            out["toolbar"] = fast.read_toolbar(window, img)
        if args.what in ("layers", "all"):
            out["layers"] = fast.read_layers(window, img)
        out["seconds"] = round(time.perf_counter() - t0, 2)
        return out

    if args.command == "find":
        rect = None
        if args.region:
            x, y, w, h = args.region
            rect = (x, y, x + w, y + h)
        hits = fast.find_text(window, args.text, rect, exact=not args.contains) or fast.find_text_any(window, args.text, rect)
        if args.click:
            if len(hits) <= args.nth:
                raise ValueError(f"{args.text!r} not found on screen")
            click_at(hits[args.nth]["cx"], hits[args.nth]["cy"])
        return dict(hits=hits, clicked=hits[args.nth] if args.click else None,
                    seconds=round(time.perf_counter() - t0, 2))

    if args.command == "layer":
        rows = fast.layer_rows(window)
        if args.row >= len(rows):
            raise ValueError(f"row {args.row} not visible ({len(rows)} rows found)")
        y = rows[args.row]
        changes = {k: getattr(args, k) for k in ("speed", "power", "passes") if getattr(args, k) is not None}
        for k, v in changes.items():
            x, _ = fast.to_px(window, fast.COL[k], 0)
            set_field(x, y, int(v) if float(v).is_integer() else v)
        blur()
        time.sleep(0.3)
        live = fast.read_layers(window)[args.row]
        verified = {k: (live.get(k) is not None and abs(live[k] - v) < 0.051) for k, v in changes.items()}
        return dict(action="layer", row=args.row, set=changes, live=live, verified=verified,
                    seconds=round(time.perf_counter() - t0, 2))

    if args.command == "button":
        x, y, machine = fast.button_px(window, args.name)
        if args.dry_run:
            return dict(button=args.name, at=[x, y], machine=machine, zone=zone_hit(window, x, y))
        if machine and not args.allow_machine:
            raise ValueError(f"'{args.name}' is a machine button; pass --allow-machine only with the operator's OK")
        click_at(x, y)
        return dict(action="button", button=args.name, at=[x, y])

    if args.command == "camera":
        if not args.allow_machine:
            raise ValueError("camera capture uses the machine; pass --allow-machine when the operator asked for it")
        before = fast.CAM_JPG.stat().st_mtime if fast.CAM_JPG.exists() else 0
        ensure_focus(window, exe)
        keyboard.send_keys("{ESC}")
        click_at(*fast.button_px(window, "camera")[:2])
        time.sleep(1.2)
        click_at(*fast.button_px(window, "camera_capture")[:2])
        ok = fast.poll(lambda: fast.CAM_JPG.exists() and fast.CAM_JPG.stat().st_mtime != before, 20, 0.3)
        mouse.move(coords=(left + width // 2, top + height - 40))
        if not ok:
            raise ValueError("cam.jpg did not update within 20 s")
        out = dict(action="camera", image=str(fast.CAM_JPG), seconds=round(time.perf_counter() - t0, 2))
        if args.save:
            import shutil
            shutil.copy(fast.CAM_JPG, args.save)
            out["saved"] = str(Path(args.save).resolve())
        return out

    if args.command == "run-job":
        if not args.allow_machine:
            raise ValueError("run-job sends a job to the laser; requires the owner's approval and --allow-machine")
        mark = fast.log_offset()
        ensure_focus(window, exe)
        keyboard.send_keys("{ESC}")
        click_at(*fast.button_px(window, "go_processing")[:2])
        w_, h_ = fast._size(window)
        # The dialog title sits at ~29% of the window height (measured 2026-12-05), so search from 15%.
        # Big jobs (hundreds of shapes) take Falcon 20+ s to plan before the dialog appears.
        center = (int(w_ * 0.2), int(h_ * 0.15), int(w_ * 0.8), int(h_ * 0.8))
        if not fast.poll(lambda: fast.find_text(window, "Processing Confirmation", center, exact=False), 60, 0.5):
            raise ValueError("Processing Confirmation did not appear within 60 s")
        click_at(*fast.button_px(window, "start")[:2])
        lid = fast.poll(lambda: fast.find_text(window, "Stop on Lid Open", center, exact=False), 4, 0.3)
        if lid:
            click_at(*fast.button_px(window, "lid_ok")[:2])
        if not fast.poll(lambda: fast.progress_since(mark)["uploaded"], 20, 0.5):
            raise ValueError("No successful [processing-upload] in the log within 20 s")
        res = dict(action="run-job", uploaded=True, lid_warning_accepted=bool(lid))
        if args.follow:
            end = time.time() + args.timeout
            while time.time() < end:
                st = fast.progress_since(mark)
                if st["ended"]:
                    break
                time.sleep(2)
            res.update(fast.progress_since(mark))
            res["completed"] = res["ended"] and not res["paused"] and (res["progress"] or 0) >= 99
        else:
            res.update(fast.progress_since(mark))
        res["seconds"] = round(time.perf_counter() - t0, 1)
        return res

    if args.command == "calibrate-digits":
        return dict(templates=fast.calibrate_digits(window, args.values))

    if args.command == "info":
        return dict(handle=window.handle, title=window.window_text(), rect=[left, top, width, height],
                    dpi_scale=dpi_scale(window), zones=resolve_zones(window),
                    foreground=foreground_is_falcon(exe))
    if args.command == "focus":
        ensure_focus(window, exe)
        return dict(action="focus", foreground=True)
    if args.command == "screenshot":
        return capture(window, args.value, args.crop, args.zoom, args.grid, args.show_zones)

    if args.command in ("click", "move", "drag", "scroll"):
        if args.command == "drag":
            zone = guard(args.x1, args.y1) or guard(args.x2, args.y2)
        elif args.command == "click":
            zone = guard(args.x, args.y)
        else:
            if not (0 <= args.x < width and 0 <= args.y < height):
                raise ValueError("Point outside the window.")
            zone = None
        ensure_focus(window, exe)
        if args.command == "click":
            pos = (left + args.x, top + args.y)
            if args.double:
                mouse.double_click(button=args.button, coords=pos)
            else:
                mouse.click(button=args.button, coords=pos)
            return finish(dict(action="click", at=[args.x, args.y], button=args.button,
                               double=args.double, zone=zone))
        if args.command == "move":
            mouse.move(coords=(left + args.x, top + args.y))
            return finish(dict(action="move", at=[args.x, args.y]))
        if args.command == "scroll":
            mouse.scroll(coords=(left + args.x, top + args.y), wheel_dist=args.clicks)
            return finish(dict(action="scroll", at=[args.x, args.y], clicks=args.clicks))
        # drag: press, move in steps (Qt needs intermediate moves), release
        a = (left + args.x1, top + args.y1)
        b = (left + args.x2, top + args.y2)
        mouse.press(coords=a)
        for i in range(1, 11):
            mouse.move(coords=(a[0] + (b[0] - a[0]) * i // 10, a[1] + (b[1] - a[1]) * i // 10))
            time.sleep(0.02)
        mouse.release(coords=b)
        return finish(dict(action="drag", start=[args.x1, args.y1], end=[args.x2, args.y2], zone=zone))

    if args.command == "field":
        # Falcon layer-panel inputs: first click selects the row, second focuses the input.
        zone = guard(args.x, args.y)
        if args.away:
            guard(*args.away)
        ensure_focus(window, exe)
        mouse.double_click(coords=(left + args.x, top + args.y))
        time.sleep(0.25)
        # Ctrl+A does not select in Falcon's spinboxes (e.g. passes); End + Backspace works everywhere.
        keyboard.send_keys("{END}{BACKSPACE 24}", pause=0.01)
        keyboard.send_keys(escape_text(args.value), with_spaces=True, pause=0.02)
        keyboard.send_keys("{ENTER}")
        time.sleep(0.2)
        if args.away:
            mouse.click(coords=(left + args.away[0], top + args.away[1]))
        result = dict(action="field", at=[args.x, args.y], value=args.value, zone=zone)
        if args.verify:
            time.sleep(0.4)
            s = dpi_scale(window)
            cx, cy = max(0, int(args.x - 150 * s)), max(0, int(args.y - 60 * s))
            result["verify"] = capture(window, args.verify,
                                       crop=[cx, cy, min(int(370 * s), width - cx), min(int(110 * s), height - cy)])["path"]
        return finish(result)

    if args.command in ("keys", "type"):
        blocked = {k.lower() for k in load_safety().get("blocked_keys", [])}
        if args.command == "keys" and args.spec.lower() in blocked:
            raise ValueError(f"Key spec {args.spec!r} is blocked in safety.json.")
        ensure_focus(window, exe)
        if args.command == "keys":
            keyboard.send_keys(args.spec, pause=0.03)
            return finish(dict(action="keys", spec=args.spec))
        if args.clear:
            keyboard.send_keys("^a", pause=0.03)
        keyboard.send_keys(escape_text(args.text), with_spaces=True, pause=0.02)
        if args.enter:
            keyboard.send_keys("{ENTER}")
        if args.tab:
            keyboard.send_keys("{TAB}")
        return finish(dict(action="type", text=args.text, clear=args.clear, enter=args.enter, tab=args.tab))

    # ---- original UIA commands
    controls = window.descendants()
    if args.command == "inspect":
        return [describe(ctl) for ctl in controls]
    selector = {k: getattr(args, k) for k in ("id", "name", "type") if getattr(args, k) is not None}
    if not selector:
        raise ValueError("Supply a control selector from inspect.")
    targets = [ctl for ctl in controls
               if (d := describe(ctl))["visible"] and d["enabled"]
               and all(d[k] == v for k, v in selector.items())]
    if len(targets) != 1:
        raise ValueError(f"Selector matched {len(targets)} available controls. Inspect again.")
    target = targets[0]
    if args.command == "invoke":
        target.iface_invoke.Invoke()
    elif args.command == "select":
        target.select(args.value)
    else:
        value = args.value
        if args.command == "file":
            path = Path(value).resolve(strict=True)
            if not path.is_file():
                raise ValueError("Expected an existing file.")
            value = str(path)
        target.iface_value.SetValue(value)
        if target.iface_value.CurrentValue != value:
            raise ValueError("Value changed or was rejected during readback. Inspect before continuing.")
    return dict(action=args.command, selector=selector)


def _layer_changes(args):
    ch = {k: getattr(args, k) for k in ("speed", "power", "pulse", "frequency", "interval", "passes")
          if getattr(args, k, None) is not None}
    if getattr(args, "output", None):
        ch["output"] = args.output == "on"
    if not ch:
        raise ValueError("Give at least one of --speed --power --pulse --frequency --interval --passes --output")
    return ch


def _run_script(args):
    """Execute many CLI commands in this one process (saves ~0.4 s/command)."""
    import shlex
    text = Path(args.script[1:]).read_text(encoding="utf-8") if args.script.startswith("@") else args.script
    steps = [s.strip() for chunk in text.split(";;") for s in chunk.splitlines()]
    steps = [s for s in steps if s and not s.startswith("#")]
    results, t0 = [], time.perf_counter()
    p = parser()
    for step in steps:
        argv = shlex.split(step.replace("\\", "/"))
        if argv and argv[0] == "run":
            raise ValueError("nested run is not allowed")
        if args.window is not None and "--window" not in argv:
            argv = ["--window", str(args.window)] + argv
        ts = time.perf_counter()
        try:
            sub = p.parse_args(["--exe", args.exe] + argv)
            res = run(sub)
            results.append(dict(step=step, ok=True, result=res, s=round(time.perf_counter() - ts, 2)))
        except SystemExit:
            results.append(dict(step=step, ok=False, error="bad arguments"))
            if not args.keep_going:
                break
        except Exception as e:
            results.append(dict(step=step, ok=False, error=str(e) or type(e).__name__))
            if not args.keep_going:
                break
    return dict(steps=results, ok=all(r["ok"] for r in results), seconds=round(time.perf_counter() - t0, 2))


def main():
    args = parser().parse_args()
    try:
        print(json.dumps(run(args), ensure_ascii=True))
    except Exception as error:
        print(json.dumps(dict(error=str(error) or type(error).__name__)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
