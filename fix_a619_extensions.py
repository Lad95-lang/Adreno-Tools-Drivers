#!/usr/bin/env python3
"""
Announce more Vulkan device extensions in Turnip (A6xx build).

Run from the root of a Mesa checkout:   python3 fix_a619_extensions.py

What it does (src/freedreno/vulkan/tu_device.cc, get_device_extensions()):
  * every extension that Turnip ALREADY implements but gates on GPU-generation
    flags (device->info->a7xx..., chip >= 7 ...) is switched to `true`;
  * optional extras: A6XX_EXT_EXTRA=KHR_foo,EXT_bar adds `ext->KHR_foo = true;`
    for names that are not in the table (build fails loudly if a name is invalid);
  * ray tracing / mesh shader / device-generated-commands are never touched.

Only the *announced extension list* changes. Feature bits stay as the hardware
reports them, so games that really need a missing hardware feature can still
fail or hang. The script writes ext_report.txt with everything it changed.

Env:
  A6XX_EXT_MODE  = hw (default) | off
  A6XX_EXT_EXTRA = comma separated extension names without the VK_ prefix
"""
import os
import pathlib
import re
import sys

PATH = pathlib.Path("src/freedreno/vulkan/tu_device.cc")
MODE = os.environ.get("A6XX_EXT_MODE", "hw").strip().lower()
EXTRA = [x.strip() for x in os.environ.get("A6XX_EXT_EXTRA", "").split(",") if x.strip()]
MARK = "/* A6XX_EXT_PATCH */"

NEVER = {
    "KHR_ray_query", "KHR_acceleration_structure", "KHR_ray_tracing_pipeline",
    "KHR_ray_tracing_maintenance1", "KHR_ray_tracing_position_fetch",
    "EXT_mesh_shader", "NV_mesh_shader", "EXT_device_generated_commands",
    "NV_device_generated_commands", "EXT_opacity_micromap",
}
HW_RE = re.compile(r"(->\s*info\b|\binfo->|\ba[678]xx\b|\bchip\b)")
PLATFORM_RE = re.compile(r"(ANDROID|VK_USE_PLATFORM|DETECT_OS|TU_USE_WSI|HAVE_|__ANDROID__)")


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    try:
        lines = PATH.read_text().splitlines()
        hits = [(i + 1, l) for i, l in enumerate(lines) if "vk_device_extension_table" in l]
        print("--- lines mentioning vk_device_extension_table:", file=sys.stderr)
        for n, l in hits[:20]:
            print(f"{n:5d}: {l}", file=sys.stderr)
    except Exception:
        pass
    sys.exit(code)


def match_brace(text, open_idx):
    depth, i = 0, open_idx
    while i < len(text):
        c = text[i]
        if c in "({[":
            depth += 1
        elif c in ")}]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


if MODE == "off" and not EXTRA:
    print("A6XX_EXT_MODE=off, nothing to do.")
    sys.exit(0)
if not PATH.exists():
    die(f"{PATH} not found (run from the Mesa root)")

text = PATH.read_text()
if MARK in text:
    print("Already patched, nothing to do.")
    sys.exit(0)

# --- locate the extension table initializer ----------------------------------
fm = re.search(r"get_device_extensions\s*\([^)]*\)\s*\{", text)
if not fm:
    die("get_device_extensions() not found in tu_device.cc")
body_open = fm.end() - 1
body_close = match_brace(text, body_open)
im = re.search(r"\*\s*ext\s*=\s*\(struct\s+vk_device_extension_table\)\s*\{", text[body_open:body_close])
if not im:
    die("`*ext = (struct vk_device_extension_table) {` initializer not found")
init_open = body_open + im.end() - 1
init_close = match_brace(text, init_open)
if init_close < 0:
    die("could not find the end of the extension initializer")
stmt_end = text.find(";", init_close)
if stmt_end < 0:
    die("could not find the end of the extension statement")

region = text[init_open:init_close + 1]

# --- walk the entries ---------------------------------------------------------
entry_re = re.compile(r"\.([A-Z][A-Za-z0-9]*_[A-Za-z0-9_]+)\s*=\s*")
edits, flipped, kept_hw, kept_other = [], [], [], []
pos = 0
while True:
    m = entry_re.search(region, pos)
    if not m:
        break
    name = m.group(1)
    start = m.end()
    depth, i = 0, start
    while i < len(region):
        c = region[i]
        if c in "({[":
            depth += 1
        elif c in ")}]":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            break
        i += 1
    expr = region[start:i]
    pos = i
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", expr, flags=re.S).strip()
    if clean == "true" or clean == "":
        continue
    if name == "table" or clean.startswith("{"):
        continue
    if name in NEVER:
        kept_other.append((name, clean))
        continue
    if PLATFORM_RE.search(clean) or not HW_RE.search(clean):
        kept_other.append((name, clean))
        continue
    if "#" in expr:      # preprocessor inside the expression: do not touch
        kept_other.append((name, clean))
        continue
    if MODE == "hw":
        edits.append((init_open + start, init_open + i, name, clean))
        flipped.append((name, clean))
    else:
        kept_hw.append((name, clean))

# apply edits from the end so offsets stay valid
new = text
for s, e, name, clean in sorted(edits, reverse=True):
    new = new[:s] + "true" + new[e:]

# optional extras
extra_lines = ""
if EXTRA:
    extra_lines = "\n   " + MARK + "\n" + "".join(f"   ext->{n} = true;\n" for n in EXTRA)
else:
    extra_lines = "\n   " + MARK + "\n"
shift = sum(len("true") - (e - s) for s, e, _, _ in edits)
ins = stmt_end + 1 + shift
new = new[:ins] + extra_lines + new[ins:]

PATH.write_text(new)

with open("ext_report.txt", "w") as f:
    f.write(f"mode={MODE} extra={EXTRA}\n\nFLIPPED to true ({len(flipped)}):\n")
    for n, c in flipped:
        f.write(f"  {n}  (was: {' '.join(c.split())})\n")
    f.write(f"\nKEPT (platform/RT/not hw-gated) ({len(kept_other)}):\n")
    for n, c in kept_other:
        f.write(f"  {n}  ({' '.join(c.split())[:80]})\n")
print(f"Patched tu_device.cc: {len(flipped)} extension(s) forced on, {len(EXTRA)} extra added")
print("Report: ext_report.txt")
