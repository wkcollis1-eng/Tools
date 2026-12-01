"""Series vias on power paths: FAIL any via on a net the board's profile names as a power path (2026-12-01).

A via is a plated tube: on 1.6 mm board with a 0.3 mm drill and 1 mil plating it is about 1 mohm
(common/copper.barrels), several times a short track, in series with every amp that changes layer through it,
and the place the heat of that amp goes. On these 2-layer power boards each power net changes layer at a THT
pad (a pin and solder fill it) or not at all [M, 2026-12-01: Boost Rev 1 and UPS Monitor 4.1-MODEM have no
via on any power net]. A via on a power net is then a mistake, or a choice that wants to be made on purpose:
this check names each one so it is either removed or sized (netdrop.py and pdn.py give its cost, with the
barrels on).

Power nets: the keys of the profile's "paths" and "pdn" (common/boardprofile.py), less the ground net
(common/groundnet.py: GND unless --gnd). The ground net's vias are counted and not judged: they stitch a pour
and share its current, and pdn.py's interlayer line gives what each carries.

Prints the ground net's via count, then each power net with its vias (position, pad, drill and, when the
profile has "fab", its barrel), then the verdict. Exit 0 PASS (no via on a power net), 1 FAIL, 2 REFUSED
(the profile names no power net, or names a net the board does not have).

usage:
  python viapath.py <board> [--profile FILE] [--gnd NAME]
"""

import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gnd_drop import kid, kids, net_names, netname, parse  # noqa: E402

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"),
)
import boardprofile  # noqa: E402  (one copy of what a board's profile holds)
import copper  # noqa: E402  (one copy of how a via barrel is reckoned)
import groundnet  # noqa: E402  (one copy of how the ground net is named)


def power_nets(prof, gnd):
    """The nets the profile names as power paths, in its order: paths keys, then pdn keys, less `gnd`."""
    out = []
    for n in list(prof.get("paths", {})) + list(prof.get("pdn", {})):
        if n != gnd and n not in out:
            out.append(n)
    return out


def vias_on(T, net):
    """[(x, y, pad mm, drill mm)] of every via on `net`, sorted by position (x, then y).

    Sorted, not file order. File order was my defect in this file's first commit (found 2026-12-01):
    the suite case "viapath fault via hop" failed 1 run in 3. make_fault viahop gives its two new vias
    fresh random UUIDs, and 4 runs of it saved them in either order: the via at (18.2333, 85.3833)
    first in runs 1-2, the via at (20.2667, 87.4167) first in runs 3-4, the lower UUID first in all 4.
    Position belongs to the board; file order belongs to the save.
    """
    return sorted(
        (
            float(kid(v, "at")[1]),
            float(kid(v, "at")[2]),
            float(kid(v, "size")[1]),
            float(kid(v, "drill")[1]),
        )
        for v in kids(T, "via")
        if netname(v) == net
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument(
        "--profile",
        default=None,
        help="the board's profile json (default: <board stem>.pcb-eval.json beside it)",
    )
    ap.add_argument(
        "--gnd",
        default=None,
        help="the ground net's name (default GND; refused when the board has no such net)",
    )
    a = ap.parse_args()
    with open(a.board, encoding="utf-8") as fh:
        text = fh.read()
    try:
        prof, ppath, how = boardprofile.load(a.board, a.profile)
    except ValueError as e:
        print(f"VIAPATH REFUSED: {e}")
        return 2
    print(f"profile {ppath} ({how})")
    T = parse(text)
    nets = net_names(T)
    try:
        gnd, gline = groundnet.pick(a.gnd, nets, "--gnd NAME")
    except ValueError as e:
        print(f"VIAPATH REFUSED: {e}")
        return 2
    print(gline)
    power = power_nets(prof, gnd)
    if not power:
        print(
            f'VIAPATH REFUSED: profile {ppath} names no power net (no "paths" or "pdn" key other than {gnd}), '
            "so there is nothing to check"
        )
        return 2
    lost = [n for n in power if n not in nets]
    if lost:
        print(f"VIAPATH REFUSED: the profile's power nets {lost} are not on this board")
        return 2
    fab, L = prof.get("fab"), copper.board_mm(text)
    rb = (
        (
            lambda d: (
                f"  barrel {copper.barrel_ohm(d, L, fab['plating_um']) * 1e3:.3f} mohm"
            )
        )
        if fab and L
        else (lambda d: "")
    )
    g = vias_on(T, gnd)
    sizes = Counter((s, d) for _, _, s, d in g)
    print(
        f"{gnd}: {len(g)} vias, not judged ("
        + (
            ", ".join(f"{n} x {s:g}/{d:g}" for (s, d), n in sorted(sizes.items()))
            or "none"
        )
        + ")"
    )
    bad = []
    for net in power:
        v = vias_on(T, net)
        print(f"{net}: {len(v)} via{'s' if len(v) != 1 else ''}")
        for x, y, s, d in v:
            print(f"  via at ({x:g}, {y:g})  pad {s:g}  drill {d:g}{rb(d)}")
        if v:
            bad.append(f"{net} {len(v)}")
    if bad:
        print(
            f"VIAPATH FAIL: vias on power nets: {', '.join(bad)}. Each is in series with what changes layer "
            "through it: move the layer change to a THT pad, or size it with netdrop.py / pdn.py (barrels on)"
        )
        return 1
    print(
        f"VIAPATH PASS: no via on {len(power)} power net{'s' if len(power) != 1 else ''} ({', '.join(power)})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
