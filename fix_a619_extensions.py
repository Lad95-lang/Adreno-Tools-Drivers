#!/usr/bin/env python3
"""
Announce more Vulkan device extensions in Turnip (A6xx build).

Run from the root of a Mesa checkout:   python3 fix_a619_extensions.py

Target file: src/freedreno/vulkan/tu_device.cc, get_device_extensions().

Three independent steps:
  1. A6XX_EXT_MODE=hw (default): every extension Turnip already implements but
     gates on GPU-generation flags (device->info->a7xx..., chip >= 7) is
     switched to `true`. Ray tracing / mesh shader / DGC are skipped here.
  2. A6XX_EXT_PRESET=target170: force on every name listed in ext_target170.txt
     (the list Winlator shows for the "All Features" driver). Ray tracing names
     in that list ARE included on purpose.
  3. A6XX_EXT_EXTRA=KHR_foo,EXT_bar: extra names (no VK_ prefix).
  4. A6XX_EXT_STRICT=1: make the table match the preset EXACTLY: every table
     entry that is NOT in the preset/extra list is switched to `false`
     (ANDROID_* entries are protected). Use together with A6XX_EXT_PRESET.

Names that are unknown to this Mesa checkout (checked against
src/vulkan/registry/vk.xml when present) are skipped with a note instead of
breaking the build.

Only the *announced extension list* changes. Feature bits stay as the hardware
reports them, so games that really need a missing hardware feature can still
fail or hang. ext_report.txt lists everything that was changed.
"""
import os
import pathlib
import re
import sys

PATH = pathlib.Path("src/freedreno/vulkan/tu_device.cc")
XML = pathlib.Path("src/vulkan/registry/vk.xml")
HERE = pathlib.Path(__file__).resolve().parent
MODE = os.environ.get("A6XX_EXT_MODE", "hw").strip().lower()
PRESET = os.environ.get("A6XX_EXT_PRESET", "none").strip().lower()
EXTRA = [x.strip() for x in os.environ.get("A6XX_EXT_EXTRA", "").split(",") if x.strip()]
STRICT = os.environ.get("A6XX_EXT_STRICT", "0").strip().lower() in ("1", "true", "yes", "on")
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


def load_preset():
    if PRESET in ("", "none"):
        return []
    if PRESET != "target170":
        die(f"unknown A6XX_EXT_PRESET '{PRESET}' (use none | target170)", 2)
    f = HERE / "ext_target170.txt"
    if not f.exists():
        die(f"preset file {f} not found next to the script", 2)
    out = []
    for line in f.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line.replace("VK_", "", 1) if line.startswith("VK_") else line)
    return out


if MODE not in ("hw", "off"):
    die(f"unknown A6XX_EXT_MODE '{MODE}' (use hw | off)", 2)
wanted = []
for n in load_preset() + EXTRA:
    if n not in wanted:
        wanted.append(n)
if MODE == "off" and not wanted:
    print("Nothing to do (mode off, no preset, no extras).")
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
edits, flipped, kept_other, already_true = [], [], [], set()
strict_off = []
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
    if STRICT and wanted and name != "table" and not clean.startswith("{") and clean != "" \
            and name not in wanted and not name.startswith("ANDROID_"):
        if clean != "false" and "#" not in expr:
            edits.append((init_open + start, init_open + i, name, clean, "false"))
            strict_off.append((name, clean))
        continue
    if clean == "true":
        already_true.add(name)
        continue
    if clean == "" or name == "table" or clean.startswith("{"):
        continue
    if MODE != "hw":
        continue
    if name in NEVER:
        kept_other.append((name, clean))
        continue
    if PLATFORM_RE.search(clean) or not HW_RE.search(clean) or "#" in expr:
        kept_other.append((name, clean))
        continue
    edits.append((init_open + start, init_open + i, name, clean, "true"))
    flipped.append((name, clean))

flipped_names = {n for n, _ in flipped}

# --- validate the wanted names against vk.xml ---------------------------------
known = None
if XML.exists():
    known = set(re.findall(r'<extension\b[^>]*\bname="VK_([A-Za-z0-9_]+)"', XML.read_text(errors="ignore")))
added, unknown, skipped_on = [], [], []
for n in wanted:
    if not re.fullmatch(r"[A-Z][A-Za-z0-9]*_[A-Za-z0-9_]+", n):
        unknown.append(n)
    elif known is not None and n not in known:
        unknown.append(n)
    elif n in already_true or n in flipped_names:
        skipped_on.append(n)
    else:
        added.append(n)

# --- apply --------------------------------------------------------------------
new = text
for s, e, name, clean, repl in sorted(edits, reverse=True):
    new = new[:s] + repl + new[e:]
shift = sum(len(repl) - (e - s) for s, e, _, _, repl in edits)
block = "\n   " + MARK + "\n" + "".join(f"   ext->{n} = true;\n" for n in added)
ins = stmt_end + 1 + shift
new = new[:ins] + block + new[ins:]
PATH.write_text(new)

with open("ext_report.txt", "w") as f:
    f.write(f"mode={MODE} preset={PRESET} extra={EXTRA}\n")
    f.write(f"validated against vk.xml: {'yes' if known is not None else 'NO (file not found)'}\n\n")
    f.write(f"HW-gated entries flipped to true ({len(flipped)}):\n")
    for n, c in flipped:
        f.write(f"  {n}  (was: {' '.join(c.split())})\n")
    f.write(f"\nADDED by preset/extra ({len(added)}):\n")
    for n in added:
        f.write(f"  {n}\n")
    f.write(f"\nALREADY on before patch ({len(skipped_on)}):\n")
    for n in skipped_on:
        f.write(f"  {n}\n")
    f.write(f"\nSKIPPED, unknown to this Mesa ({len(unknown)}):\n")
    for n in unknown:
        f.write(f"  {n}\n")
    f.write(f"\nSTRICT: switched OFF because not in the target list ({len(strict_off)}):\n")
    for n, c in strict_off:
        f.write(f"  {n}  (was: {' '.join(c.split())[:60]})\n")
    f.write(f"\nKEPT as is (platform / RT / not hw-gated) ({len(kept_other)}):\n")
    for n, c in kept_other:
        f.write(f"  {n}  ({' '.join(c.split())[:80]})\n")

total_on = len(already_true | flipped_names | set(added))
print(f"Patched tu_device.cc: {len(flipped)} HW-gated flipped, {len(added)} added, "
      f"{len(skipped_on)} already on, {len(unknown)} unknown/skipped, {len(strict_off)} switched off (strict)")
print(f"Extensions forced/known on in the table after patch: >= {total_on}")
print("Report: ext_report.txt")
