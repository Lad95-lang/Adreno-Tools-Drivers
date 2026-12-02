#!/usr/bin/env python3
"""
EXPERIMENTAL: force Vulkan *feature bits* on in Turnip (A6xx build).

Run from the root of a Mesa checkout:   python3 fix_a619_features.py

Why: announcing an extension name is not enough. vkd3d-proton only reports
D3D12 64-bit atomics (needed by UE5 / Nanite) when the *feature bits*
shaderBufferInt64Atomics / shaderSharedInt64Atomics / shaderImageInt64Atomics
are true. This script flips exactly those fields in tu_get_features().

WARNING: if the GPU / the ir3 compiler cannot really do 64-bit atomics, shaders
that use them will fail to compile or give wrong results. Use only for testing.

Env:
  A6XX_FEATURES = int64atomics (default: none)
"""
import os
import pathlib
import re
import sys

PATH = pathlib.Path("src/freedreno/vulkan/tu_device.cc")
FEATURES = [x.strip() for x in os.environ.get("A6XX_FEATURES", "none").lower().split(",") if x.strip()]
MARK = "/* A6XX_FEATURE_PATCH */"

GROUPS = {
    "int64atomics": ["shaderBufferInt64Atomics", "shaderSharedInt64Atomics", "shaderImageInt64Atomics"],
}


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    try:
        lines = PATH.read_text().splitlines()
        hits = [(i + 1, l) for i, l in enumerate(lines) if re.search(r"Int64Atomics|vk_features", l)]
        print("--- lines mentioning Int64Atomics / vk_features:", file=sys.stderr)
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


if not FEATURES or FEATURES == ["none"]:
    print("A6XX_FEATURES=none, nothing to do.")
    sys.exit(0)
fields = []
for f in FEATURES:
    if f not in GROUPS:
        die(f"unknown A6XX_FEATURES entry '{f}' (known: {', '.join(GROUPS)})", 2)
    fields += [x for x in GROUPS[f] if x not in fields]
if not PATH.exists():
    die(f"{PATH} not found (run from the Mesa root)")

text = PATH.read_text()
if MARK in text:
    print("Already patched, nothing to do.")
    sys.exit(0)

report = []
missing = []
edits = []
for name in fields:
    m = re.search(r"\." + name + r"\s*=\s*", text)
    if not m:
        missing.append(name)
        continue
    start = m.end()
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
    expr = re.sub(r"/\*.*?\*/|//[^\n]*", "", text[start:i], flags=re.S).strip()
    if expr == "true":
        report.append(f"{name}: already true")
    else:
        edits.append((start, i, name, " ".join(expr.split())))

for s, e, name, expr in sorted(edits, key=lambda x: x[0], reverse=True):
    text = text[:s] + "true" + text[e:]
    report.append(f"{name}: was `{expr}` -> true")

if missing:
    # not part of the designated initializer: assign after the `*features = (...) {...};` statement
    im = re.search(r"\*\s*features\s*=\s*\(struct\s+vk_features\)\s*\{", text)
    if not im:
        die("fields " + ", ".join(missing) + " not found and `*features = (struct vk_features) {` initializer not found")
    init_open = im.end() - 1
    init_close = match_brace(text, init_open)
    stmt_end = text.find(";", init_close)
    if init_close < 0 or stmt_end < 0:
        die("could not find the end of the features initializer")
    block = "\n" + "".join(f"   features->{n} = true;\n" for n in missing)
    text = text[:stmt_end + 1] + block + text[stmt_end + 1:]
    for n in missing:
        report.append(f"{n}: not in initializer -> added `features->{n} = true;`")

# marker (harmless comment right before the first changed field's function end is not needed)
text = text.replace("static void\ntu_get_features", MARK + "\nstatic void\ntu_get_features", 1) if "tu_get_features" in text else text + "\n" + MARK + "\n"
PATH.write_text(text)

with open("feature_report.txt", "w") as f:
    f.write("features forced: " + ", ".join(FEATURES) + "\n\n" + "\n".join(report) + "\n")
print("Patched tu_device.cc features:")
for r in report:
    print("  " + r)
