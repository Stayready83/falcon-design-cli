"""Generate a speed x power test grid for your material.

Usage:
    python make_speed_power_grid.py BASE.fds OUT.fds CENTER_X CENTER_Y

BASE.fds: any Falcon project saved with the right device, laser module and
material, containing at least one Fill layer and one drawn shape (the generator
copies their settings/structure). CENTER_X / CENTER_Y: where your test piece sits,
in Falcon's ruler millimetres (read it off the camera view).

Then:  falcon-cli open OUT.fds --if-prompt no   -> check the preview -> run it.
Start with conservative powers: thin material can burn through at low speed.
"""
import json
import sys

from cli_anything.falcon_design_space import fds

SPEEDS = [300, 600, 1000, 1500, 2500, 4000]   # columns, mm/s
POWERS = [10, 25, 40, 55, 70]                 # rows, %  (add 85/100 only for thick stock)

base, out, cx, cy = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
rows = [dict(label=f"{p}%", pulse=100, frequency=100, interval=0.02) for p in POWERS]
layout = fds.make_test_array(base, out, (cx, cy), rows, [0] * len(SPEEDS))

chunks = fds.read_chunks(out)
layers = {l["name"]: l for l in chunks[1]["layers"]}
for cell in layout["cells"]:
    p = layers[cell["layer"]]["params"][layers[cell["layer"]]["mode"]]
    p["power"] = POWERS[cell["row"] - 1]
    p["speed"] = SPEEDS[cell["col"] - 1] * 60      # Falcon stores mm/min
    cell.update(power=p["power"], speed=SPEEDS[cell["col"] - 1])
fds.write_chunks(out, chunks)

json.dump(layout, open(out.replace(".fds", ".layout.json"), "w"), indent=1)
print(f"wrote {out}: {len(layout['cells'])} cells, grid {layout['grid_mm']} mm, bbox {layout['bbox_ruler']}")
print("Marker dot = top-left (row 1 = lowest power, column 1 = slowest speed).")
