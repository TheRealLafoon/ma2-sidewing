"""Generate grandMA2 DMX profile XML curves (import with `Import "<file>" At <n>`
inside LiveSetup/DMX_Profiles 1).

Shapes (output always within 0..1, starts at 0 and ends at 100%):
  spring : damped bounce, y = 1 - exp(-k x) |cos(w x)|; peaks touch 100%, dips shrink.
  wobble : rising oscillation, y = x * (1 - depth * (1 - cos(2 pi n x)) / 2);
           peaks ride the linear ramp, dips go down to x * (1 - depth).

Usage:
    python make_dmx_profile.py out.xml --shape spring --bounces 4 --damping 4
    python make_dmx_profile.py out.xml --shape wobble --cycles 6 --depth 0.6
"""

import argparse
import math

HEADER = """<?xml version="1.0" encoding="utf-8"?>
<MA xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns="http://schemas.malighting.de/grandma2/xml/MA" xsi:schemaLocation="http://schemas.malighting.de/grandma2/xml/MA http://schemas.malighting.de/grandma2/xml/3.9.60/MA.xsd" major_vers="3" minor_vers="9" stream_vers="60">
\t<DMX_Profile index="0" name="{name}" display_spec_index="0">
"""
FOOTER = "\t</DMX_Profile>\n</MA>\n"


def spring(args):
    # zeros of cos(w x) at w x = pi/2 + n pi; the last one (n = bounces-1) lands on x = 1
    w = math.pi / 2 + (args.bounces - 1) * math.pi
    keys = {(math.pi / 2 + n * math.pi) / w for n in range(args.bounces)}  # 100% hits
    keys |= {n * math.pi / w for n in range(1, args.bounces)}             # dip bottoms
    return (lambda x: 1 - math.exp(-args.damping * x) * abs(math.cos(w * x))), keys


def wobble(args):
    n, d = args.cycles, args.depth
    keys = {i / (2 * n) for i in range(2 * n + 1)}  # peaks (on the ramp) and dips
    return (lambda x: x * (1 - d * (1 - math.cos(2 * math.pi * n * x)) / 2)), keys


SHAPES = {"spring": spring, "wobble": wobble}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--shape", choices=SHAPES, default="spring")
    ap.add_argument("--name")
    ap.add_argument("--points", type=int, default=60)
    ap.add_argument("--bounces", type=int, default=4, help="spring: times it touches 100%%")
    ap.add_argument("--damping", type=float, default=4.0, help="spring: how fast bounces die")
    ap.add_argument("--cycles", type=int, default=6, help="wobble: oscillations over the ramp")
    ap.add_argument("--depth", type=float, default=0.6, help="wobble: dip depth 0..1")
    args = ap.parse_args()

    f, keys = SHAPES[args.shape](args)
    xs = {i / args.points for i in range(args.points + 1)} | keys
    pts = []
    for x in sorted(xs):
        y = 1.0 if x >= 1 else max(0.0, min(1.0, f(x)))
        pts.append((round(x, 4), round(y, 4)))

    lines = [HEADER.format(name=args.name or args.shape)]
    for i, (x, y) in enumerate(pts):
        attrs = (f' x="{x:g}"' if x else "") + (f' y="{y:g}"' if y else "")
        lines.append(f'\t\t<DMX_Profile_Point index="{i}"{attrs} mode="linear" />\n')
    lines.append(FOOTER)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("".join(lines))
    print(f"{len(pts)} points -> {args.out}")
    for x, y in pts:
        print(f"{x:6.3f} {'#' * int(y * 50)}")


if __name__ == "__main__":
    main()
