#!/usr/bin/env python3
"""
EXPERIMENTAL: force Vulkan *feature bits* on in Turnip (A6xx build).

Run from the root of a Mesa checkout:   python3 fix_a619_features.py

Why: announcing an extension name is not enough. vkd3d-proton / games decide
what D3D12 features exist from the *feature bits* (rayQuery, 64-bit atomics,
fragment shading rate, ...). This script flips those bits in tu_get_features().

Env  A6XX_FEATURES  (separators: , or +), default none:
  hw           every feature initializer gated on GPU generation
               (device->info->a7xx..., chip >= 7) -> true
               (sparse* and protectedMemory are never touched)
  int64atomics shaderBufferInt64Atomics, shaderSharedInt64Atomics,
               shaderImageInt64Atomics
  rt           rayQuery, accelerationStructure, rayTracingMaintenance1
  vrs          pipeline/primitive/attachmentFragmentShadingRate

WARNING: if the GPU / the ir3 compiler cannot really do what the bit promises,
shaders fail to compile or give wrong results. Test builds only.
"""
import os
import pathlib
import re
import sys

PATH = pathlib.Path("src/freedreno/vulkan/tu_device.cc")
RAW = os.environ.get("A6XX_FEATURES", "none").lower()
FEATURES = [x.strip() for x in re.split(r"[,+]", RAW) if x.strip()]
MARK = "/* A6XX_FEATURE_PATCH */"

GROUPS = {
    "int64atomics": ["shaderBufferInt64Atomics", "shaderSharedInt64Atomics", "shaderImageInt64Atomics"],
    "rt": ["rayQuery", "accelerationStructure", "rayTracingMaintenance1"],
    "vrs": ["pipelineFragmentShadingRate", "primitiveFragmentShadingRate", "attachmentFragmentShadingRate"],
}
HW_RE = re.compile(r"(->\s*info\b|\binfo->|\ba[678]xx\b|\bchip\b)")
PLATFORM_RE = re.compile(r"(ANDROID|VK_USE_PLATFORM|DETECT_OS|TU_USE_WSI|HAVE_|__ANDROID__)")
HW_DENY = re.compile(r"^(sparse|protectedMemory)")


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    try:
        lines = PATH.read_text().splitlines()
        hits = [(i + 1, l) for i, l in enumerate(lines) if re.search(r"Int64Atomics|vk_features|rayQuery", l)]
        print("--- relevant lines:", file=sys.stderr)
        for n, l in hits[:30]:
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


def read_expr(text, start):
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in "({[":
            depth += 1
        elif c in ")}]":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            break
        i += 1
    return i


if not FEATURES or FEATURES == ["none"]:
    print("A6XX_FEATURES=none, nothing to do.")
    sys.exit(0)
bad = [f for f in FEATURES if f != "hw" and f not in GROUPS]
if bad:
    die(f"unknown A6XX_FEATURES entries: {bad} (known: hw, {', '.join(GROUPS)})", 2)
if not PATH.exists():
    die(f"{PATH} not found (run from the Mesa root)")

text = PATH.read_text()
if MARK in text:
    print("Already patched, nothing to do.")
    sys.exit(0)

report = []
init_re = re.compile(r"\*\s*features\s*=\s*\(struct\s+vk_features\)\s*\{")

# ---- 1. hw: flip generation-gated initializers ---------------------------------
if "hw" in FEATURES:
    im = init_re.search(text)
    if not im:
        die("`*features = (struct vk_features) {` initializer not found (needed for 'hw')")
    open_i = im.end() - 1
    close_i = match_brace(text, open_i)
    if close_i < 0:
        die("could not find the end of the features initializer")
    region = text[open_i:close_i + 1]
    edits = []
    pos = 0
    entry_re = re.compile(r"\.([A-Za-z][A-Za-z0-9_]*)\s*=\s*")
    while True:
        m = entry_re.search(region, pos)
        if not m:
            break
        name, start = m.group(1), m.end()
        end = read_expr(region, start)
        pos = end
        expr = region[start:end]
        clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", expr, flags=re.S).strip()
        if clean in ("true", "false", "") or clean.startswith("{") or HW_DENY.match(name):
            continue
        if PLATFORM_RE.search(clean) or not HW_RE.search(clean) or "#" in expr:
            continue
        edits.append((open_i + start, open_i + end, name, " ".join(clean.split())))
    for s, e, name, clean in sorted(edits, reverse=True):
        text = text[:s] + "true" + text[e:]
    for _, _, name, clean in sorted(edits):
        report.append(f"[hw] {name}: was `{clean}` -> true")
    report.append(f"[hw] total flipped: {len(edits)}")

# ---- 2. named groups -------------------------------------------------------------
fields = []
for f in FEATURES:
    if f in GROUPS:
        fields += [x for x in GROUPS[f] if x not in fields]
missing, edits = [], []
for name in fields:
    m = re.search(r"\." + name + r"\s*=\s*", text)
    if not m:
        missing.append(name)
        continue
    start = m.end()
    end = read_expr(text, start)
    expr = re.sub(r"/\*.*?\*/|//[^\n]*", "", text[start:end], flags=re.S).strip()
    if expr == "true":
        report.append(f"{name}: already true")
    else:
        edits.append((start, end, name, " ".join(expr.split())))
for s, e, name, expr in sorted(edits, key=lambda x: x[0], reverse=True):
    text = text[:s] + "true" + text[e:]
for _, _, name, expr in sorted(edits):
    report.append(f"{name}: was `{expr}` -> true")

if missing:
    im = init_re.search(text)
    if not im:
        die("fields " + ", ".join(missing) + " not found and the initializer was not found either")
    close_i = match_brace(text, im.end() - 1)
    stmt_end = text.find(";", close_i)
    if close_i < 0 or stmt_end < 0:
        die("could not find the end of the features initializer")
    block = "\n" + "".join(f"   features->{n} = true;\n" for n in missing)
    text = text[:stmt_end + 1] + block + text[stmt_end + 1:]
    for n in missing:
        report.append(f"{n}: not in initializer -> added `features->{n} = true;`")

text = text.replace("static void\ntu_get_features", MARK + "\nstatic void\ntu_get_features", 1) \
    if "tu_get_features" in text else text + "\n" + MARK + "\n"
PATH.write_text(text)

with open("feature_report.txt", "w") as f:
    f.write("features forced: " + ", ".join(FEATURES) + "\n\n" + "\n".join(report) + "\n")
print("Patched tu_device.cc features (%d report lines):" % len(report))
for r in report[:40]:
    print("  " + r)
if len(report) > 40:
    print("  ... see feature_report.txt")
