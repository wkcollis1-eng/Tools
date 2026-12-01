"""DC IR drop of each power rail: its source pad feeding every load at its current, each against a budget.

What a commercial DC-IR (PDN) analysis reports, on the copper netdrop.py rasterises (its network(), one
copy, R10). For each rail in the profile's "pdn" (common/boardprofile.py) the source pad is held at 0 V and
each load pad draws its current at once, so a trunk shared by two loads carries both. It prints:
  per load    its drop, its margin to the rail's budget, and WITHIN, OVER or UNDECIDED
  copper loss  sum of I x drop over the loads, the copper's I^2 R
  max J        the largest current density on each layer, in A/mm2, and where it is
  interlayer   the current each via, and each THT pad that is not a terminal, carries between the layers
  vias         (third line) each via's barrel resistance, or IDEAL; see netdrop.py and common/copper.py
netdrop.py gives one path's resistance at 1 A; this gives every load's drop at its own current, together.
On one load at 1 A the two print the same number (tests: VIN+ of toc_1100). Written 2026-11-25.

Mesh. The drops are not converged at a practical h: on the UPS Monitor, h 0.1 -> 0.05 moved a GND path by
4% [D, 2026-11-25], though the difference between two revisions moved by 0.002 mohm. --converge solves at
h, 0.7h and 0.5h, prints each drop's spread over the three, flags it UNSETTLED when that spread is more
than --tol of the drop, and judges on the finest mesh. A load whose margin is inside the error estimate is
UNDECIDED. The estimate is the larger of the spread and the last shift times h_fine / (h_mid - h_fine)
(2.5 for these steps, O(h) convergence) [I]: pad edges snap to the grid, so the drops need not move
monotonically (toc_1100 VIN+: 6.813 / 6.760 / 6.762 mV, where the last shift alone said 0.005 mV). It is
falsified if a finer mesh moves a drop by more than it said, and the UPS study's growing steps say it can
do so. Without --converge every verdict is on one mesh, and the last line says so.

Max J is a hotspot locator, not a value. Current density is singular at re-entrant corners (a track's
inside bend, a pad's corner), so its maximum grows as h shrinks. It is averaged over each cell's faces and
reported only in plain copper, never inside a pad or via (an ideal node there). There is no J limit:
choose one from the board's own thermal rule.

Leaves out what netdrop.py leaves out: solder joints, pins, sockets and connectors; temperature (RHO is at
20 C); inner layers (F.Cu and B.Cu only); arc tracks (refused). A load is a fixed current, its worst case:
give that, not a typical draw. Via barrels are in (2026-12-01; until then every via was one ideal node over
both layers): from the profile's "fab" plating, IDEAL without it or with --ideal-vias.

Exit 0 every rail WITHIN, 1 a rail OVER, 2 refused or UNDECIDED (that wins over 1).

usage:
  python pdn.py <board> [--h 0.05] [--contact pad|drill] [--net NET ...] [--t-um N] [--profile FILE]
                [--converge] [--tol 0.01] [--ideal-vias]
  python pdn.py --self-test
"""

import argparse
import os
import sys

import numpy as np
import scipy.sparse.linalg as spla
from scipy.sparse.csgraph import connected_components

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gnd_drop import RHO, kid, kids, netname, pad_ids, parse  # noqa: E402
from netdrop import (  # noqa: E402
    NotConnected,
    members,
    network,
    pad_name,
    pads_of,
    solve,
)

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "common"),
)
import boardprofile  # noqa: E402  (one copy of what a board's profile holds)
import copper  # noqa: E402  (one copy of how a board's copper thickness is read)
from boardprofile import label  # noqa: E402


def rail(T, net, source, loads, h=0.05, contact="pad", t_cu=35e-6, barrel=None):
    """Solve one rail: `source` (ref, pad or None) at 0 V, each of `loads` [(pad spec, amps)] drawing its amps.

    Returns {"drops": [volts per load], "loss": watts, "loss_edges": watts summed over the conductances (the
    same number, a check), "jmax": {layer: (A/mm2, x, y) or None}, "inter": [(node name, amps F.Cu -> B.Cu)]}.
    Raises ValueError for a pad the net lacks or one named by two terminals, NotConnected for a load the
    source's copper does not reach. barrel is network()'s: None for ideal vias, else drill mm -> ohms.
    """
    pads = pads_of(T, net)
    terms = [("source", source)] + [("load", spec) for spec, _ in loads]
    owner = {}
    for k, (role, spec) in enumerate(terms):
        m = members(pads, [spec])
        if not m:
            raise ValueError(f"{net}: no pad for {role} {label(spec)} on this net")
        for p in m:
            if p in owner:
                raise ValueError(
                    f"{net}: pad {pad_name(p)} is in two terminals ({owner[p][1]} and {role} {label(spec)})"
                )
            owner[p] = ("SRC" if k == 0 else f"LOAD{k - 1}", f"{role} {label(spec)}")
    first = ("SRC",) + tuple(f"LOAD{k}" for k in range(len(loads)))
    nw = network(
        T,
        net,
        h,
        t_cu,
        lambda p: owner[p][0] if p in owner else pad_name(p),
        contact,
        first,
        pads,
        barrel,
    )
    A, node = nw["A"], nw["node"]
    rows = [node[n] for n in first]
    for (role, spec), r in zip(terms, rows):
        if r < 0:
            raise NotConnected(f"{net}: {role} {label(spec)} has no copper neighbour")
    _, comp = connected_components(A, directed=False)
    s = rows[0]
    for (role, spec), r in zip(terms[1:], rows[1:]):
        if comp[r] != comp[s]:
            raise NotConnected(
                f"{net}: {role} {label(spec)} is not joined to source {label(source)} by copper"
            )
    keep = np.flatnonzero(comp == comp[s])
    red = keep[keep != s]
    pos = np.full(A.shape[0], -1, np.int64)
    pos[red] = np.arange(red.size)
    b = np.zeros(red.size)
    for (_, amps), r in zip(loads, rows[1:]):
        b[pos[r]] -= amps
    # the source at 0 V; copper the source does not reach carries nothing
    V = np.zeros(A.shape[0])
    V[red] = np.atleast_1d(spla.spsolve(A[red][:, red].tocsc(), b))
    drops = [-V[r] for r in rows[1:]]
    g, u, w = nw["g"], nw["u"], nw["w"]
    # amps along each conductance, u -> w: +x on axis 0, +y on axis 1
    cur = g * (V[u] - V[w])
    M = A.shape[0]
    # current density: each plain cell's mean face current along x and along y, over its own faces
    lay, ax = nw["layer"], nw["axis"]
    S, C = np.zeros((2, M)), np.zeros((2, M))
    cell = np.full((3, M), -1, np.int64)  # layer, j, i of each row that is a plain cell
    for plain, row, jj, ii in (
        (nw["pu"], u, nw["j"], nw["i"]),
        (nw["pw"], w, nw["j"] + ax, nw["i"] + 1 - ax),
    ):
        for a in (0, 1):
            m = plain & (ax == a)
            S[a] += np.bincount(row[m], cur[m], M)
            C[a] += np.bincount(row[m], minlength=M)
        cell[:, row[plain]] = np.vstack((lay[plain], jj[plain], ii[plain]))
    J = np.hypot(S[0] / np.maximum(C[0], 1), S[1] / np.maximum(C[1], 1)) / (
        h * t_cu * 1e3
    )
    jmax = {}
    for L in (0, 1):
        m = np.flatnonzero(cell[0] == L)
        if m.size == 0:
            jmax[L] = None
            continue
        r = m[np.argmax(J[m])]
        jmax[L] = (
            J[r],
            nw["X0"] + (cell[2, r] + 0.5) * h,
            nw["Y0"] + (cell[1, r] + 0.5) * h,
        )
    # interlayer: what F.Cu copper delivers into each via / non-terminal pad node goes on to B.Cu; with
    # barrels a via's F.Cu node ("via@x,y") is the one F.Cu copper feeds, and its "/B" node is left out
    f = lay == 0
    into = np.bincount(w[f], cur[f], M) - np.bincount(u[f], cur[f], M)
    inter = sorted(
        (
            (n, into[r])
            for n, r in node.items()
            if r >= 0 and n not in first and not n.endswith("/B")
        ),
        key=lambda t: -abs(t[1]),
    )
    return {
        "drops": drops,
        "loss": sum(a * d for (_, a), d in zip(loads, drops)),
        "loss_edges": float(np.sum(g * (V[u] - V[w]) ** 2)),
        "jmax": jmax,
        "inter": inter,
    }


def mesh_error(d, hs):
    """Error estimate of d[-1], the drop on the finest of meshes `hs` (coarse first): the larger of the
    drops' spread and the last shift projected at O(h) [I] (module docstring)."""
    return max(max(d) - min(d), abs(d[-1] - d[-2]) * hs[-1] / (hs[-2] - hs[-1]))


def judge(drop, budget, err=None):
    """WITHIN or OVER `budget`, or UNDECIDED when the margin is no larger than the mesh error `err`."""
    if err is not None and abs(budget - drop) <= err:
        return "UNDECIDED"
    return "WITHIN" if drop <= budget else "OVER"


def check(T, net, source, loads, budget, hs, contact, t_cu, tol, barrel=None):
    """Print one rail, solved at each h of `hs` (judged on the last); return WITHIN, OVER or UNDECIDED."""
    res = [rail(T, net, source, loads, h, contact, t_cu, barrel) for h in hs]
    mesh = "/".join(f"{h:g}" for h in hs)
    print(
        f"{net}  source {label(source)}   budget {budget:.3f} mV   h={mesh} contact={contact}"
    )
    verdicts = []
    for k, (spec, amps) in enumerate(loads):
        d = [r["drops"][k] * 1e3 for r in res]
        line = f"  load {label(spec):10} {amps:7.3f} A   drop " + " / ".join(
            f"{x:.3f}" for x in d
        )
        err = None
        if len(hs) > 1:
            spread = max(d) - min(d)
            err = mesh_error(d, hs)
            line += f" mV   spread {spread:.3f} mV" + (
                f" UNSETTLED (> {tol:g} of the drop)"
                if spread > tol * abs(d[-1])
                else ""
            )
            line += f"   error ~{err:.3f} mV"
        else:
            line += " mV"
        v = judge(d[-1], budget, err)
        verdicts.append((v, spec, d[-1]))
        print(line + f"   margin {budget - d[-1]:+.3f} mV   {v}")
    fin = res[-1]
    tail = f" at h={hs[-1]:g}" if len(hs) > 1 else ""
    print(f"  copper loss {fin['loss'] * 1e3:.3f} mW{tail}")
    js = []
    for L, name in ((0, "F.Cu"), (1, "B.Cu")):
        x = [r["jmax"][L] for r in res]
        if x[-1] is None:
            js.append(f"{name} -")
            continue
        js.append(
            f"{name} "
            + " / ".join(f"{q[0]:.2f}" for q in x)
            + f" A/mm2 at ({x[-1][1]:.2f}, {x[-1][2]:.2f})"
        )
    print("  max J  " + "   ".join(js))
    total = sum(a for _, a in loads)
    carry = [(n, a) for n, a in fin["inter"] if abs(a) > 1e-6 * total]
    print(
        f"  interlayer {len(carry)} of {len(fin['inter'])} vias/pads carry current"
        + (
            "; largest " + ", ".join(f"{n} {abs(a):.3f} A" for n, a in carry[:5])
            if carry
            else ""
        )
    )
    worst = max(verdicts, key=lambda t: t[2])
    rv = (
        "OVER"
        if any(v == "OVER" for v, *_ in verdicts)
        else "UNDECIDED"
        if any(v == "UNDECIDED" for v, *_ in verdicts)
        else "WITHIN"
    )
    print(
        f"{net} {rv}{' BUDGET' if rv != 'UNDECIDED' else ''}: worst load {label(worst[1])}, "
        f"{worst[2]:.3f} of {budget:.3f} mV"
    )
    return rv


def synth(pads, segs, vias=(), w=2.0):
    """A test board on net N along y = 0: THT rect pads 1 mm x w at (ref, x), tracks (x0, x1, layer) of width
    w, and 0.6 mm vias at (x, y)."""
    fp = (
        '(footprint "t" (at {x} 0) (property "Reference" "{r}") (pad "1" thru_hole rect (at 0 0) '
        '(size 1 {w}) (drill 0.6) (layers "*.Cu") (net "N")))'
    )
    return parse(
        "(kicad_pcb "
        + "".join(fp.format(x=x, r=r, w=w) for r, x in pads)
        + "".join(
            f'(segment (start {a} 0) (end {b} 0) (width {w}) (layer "{L}") (net "N"))'
            for a, b, L in segs
        )
        + "".join(
            f'(via (at {x} {y}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "N"))'
            for x, y in vias
        )
        + ")"
    )


def self_test():
    ok = True
    t = 35e-6
    rs, w = RHO / t, 2.0

    def close(name, got, want, rel):
        nonlocal ok
        good = abs(got - want) <= rel * abs(want)
        ok &= good
        print(f"{name}: {got:.9g} vs {want:.9g} {'ok' if good else 'WRONG'}")

    # 1: a strip from source A (x 0) through load B (x 5) to load C (x 12). Each row of cells is alike, so
    # the grid's answer is exact: the source and load pads are ideal from their edge cells' centres, h/2
    # inside the pad, so a gap of length G between pad edges reads rs (G + h) / w (the continuum's is rs G / w).
    L1, L2, IB, IC = 5.0, 12.0, 1.5, 0.5
    T = synth([("A", 0), ("B", L1), ("C", L2)], [(0, L2, "F.Cu")])
    for h in (0.1, 0.05):
        r = rail(T, "N", ("A", None), [(("B", None), IB), (("C", None), IC)], h)
        dB = rs * (L1 - 1 + h) / w * (IB + IC)
        dC = dB + rs * (L2 - L1 - 1 + h) / w * IC
        close(f"strip h={h} drop B", r["drops"][0], dB, 1e-9)
        close(f"strip h={h} drop C", r["drops"][1], dC, 1e-9)
        close(f"strip h={h} loss = sum g dV^2", r["loss_edges"], r["loss"], 1e-9)
        j, x, _ = r["jmax"][0]
        close(
            f"strip h={h} max J (I_B + I_C) / (w t)", j, (IB + IC) / (w * t * 1e3), 1e-9
        )
        good = 0.5 < x < L1 - 0.5
        ok &= good
        print(
            f"strip h={h} max J at x {x:.3f}, in the A-B section: {'ok' if good else 'WRONG'}"
        )
        print(
            f"  (continuum drop C {(rs * (L1 - 1) / w * (IB + IC) + rs * (L2 - L1 - 1) / w * IC) * 1e3:.4f} mV,"
            f" grid {r['drops'][1] * 1e3:.4f} mV)"
        )
        # one load at 1 A reads netdrop's resistance: the same matrix, solved the other way round
        one = rail(T, "N", ("A", None), [(("C", None), 1.0)], h)["drops"][0]
        close(
            f"strip h={h} 1 A drop = netdrop ohms",
            one,
            solve(T, "N", [("A", None)], [("C", None)], h),
            1e-9,
        )
    # 2: F.Cu from A to x 5, B.Cu from x 5 to B: every amp crosses the via(s); two mirrored vias halve it
    for vias in (((5, 0),), ((5, 0.5), (5, -0.5))):
        T = synth([("A", 0), ("B", 10)], [(0, 5, "F.Cu"), (5, 10, "B.Cu")], vias)
        r = rail(T, "N", ("A", None), [(("B", None), 1.0)], 0.05)
        vi = [a for n, a in r["inter"] if n.startswith("via@")]
        for k, a in enumerate(vi):
            close(
                f"{len(vias)} via(s): via {k} F.Cu -> B.Cu amps",
                a,
                1.0 / len(vias),
                1e-6,
            )
        ok &= len(vi) == len(vias)
        # 2b (2026-12-01): with barrels each via is F.Cu and B.Cu nodes in series through R_b, so the drop
        # rises by exactly R_b x 1 A for one via and R_b / 2 for two mirrored ones (each carries 0.5 A, and
        # the copper either side sees the same currents as before), and each via still carries 1/n A
        rb = copper.barrel_ohm(0.3, 1.6, 25.4)
        rv = rail(T, "N", ("A", None), [(("B", None), 1.0)], 0.05, barrel=lambda d: rb)
        close(
            f"{len(vias)} via(s): drop with barrels - ideal = R_b / n",
            rv["drops"][0] - r["drops"][0],
            rb / len(vias),
            1e-6,
        )
        close(
            f"{len(vias)} via(s) with barrels: loss = sum g dV^2",
            rv["loss_edges"],
            rv["loss"],
            1e-9,
        )
        vb = [(n, a) for n, a in rv["inter"] if n.startswith("via@")]
        for n, a in vb:
            close(
                f"{len(vias)} via(s) with barrels: {n} amps", a, 1.0 / len(vias), 1e-6
            )
        good = len(vb) == len(vias) and not any(n.endswith("/B") for n, _ in vb)
        ok &= good
        print(
            f"{len(vias)} via(s) with barrels: {len(vb)} via nodes listed, no /B: {'ok' if good else 'WRONG'}"
        )
    # 3: refusals, each of which must fire
    T = synth([("A", 0), ("B", L1), ("C", L2)], [(0, L1, "F.Cu"), (8, L2, "F.Cu")])
    for name, src, loads, exc in (
        ("no pad D", ("A", None), [(("D", None), 1.0)], ValueError),
        (
            "cut track to C",
            ("A", None),
            [(("B", None), 1.0), (("C", None), 1.0)],
            NotConnected,
        ),
        ("A in two terminals", ("A", None), [(("A", None), 1.0)], ValueError),
    ):
        try:
            rail(T, "N", src, loads, 0.1)
            print(f"{name}: SOLVED - the check did not fire")
            ok = False
        except exc as e:
            print(f"{name}: refused ({e})")
    # 4: the mesh error: non-monotone drops (toc_1100 VIN+) take the spread; steadily falling ones (UPS GND
    # 2026-11-25) the O(h) projection of the last shift
    hs = (0.1, 0.07, 0.05)
    close(
        "mesh error, non-monotone", mesh_error([6.813, 6.760, 6.762], hs), 0.053, 1e-9
    )
    close(
        "mesh error, monotone",
        mesh_error([1.4188, 1.3956, 1.3637], hs),
        0.0319 * 2.5,
        1e-9,
    )
    # 5: the verdict, both ways and inside the mesh error
    for drop, budget, err, want in (
        (4.0, 5.0, None, "WITHIN"),
        (6.0, 5.0, None, "OVER"),
        (5.0, 5.0, None, "WITHIN"),
        (4.9, 5.0, 0.25, "UNDECIDED"),
        (5.2, 5.0, 0.25, "UNDECIDED"),
        (4.0, 5.0, 0.25, "WITHIN"),
        (6.0, 5.0, 0.25, "OVER"),
    ):
        got = judge(drop, budget, err)
        ok &= got == want
        print(
            f"judge drop {drop} budget {budget} error {err}: {got} {'ok' if got == want else 'WRONG'}"
        )
    print("SELF-TEST PASSED" if ok else "SELF-TEST FAILED")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board", nargs="?")
    ap.add_argument("--h", type=float, default=0.05)
    ap.add_argument("--contact", choices=("pad", "drill"), default="pad")
    ap.add_argument(
        "--net",
        nargs="*",
        default=None,
        help="rails to solve (default: every rail in the profile's pdn)",
    )
    ap.add_argument(
        "--t-um",
        type=float,
        default=None,
        help="copper thickness, um (default: the board's stackup)",
    )
    ap.add_argument(
        "--profile",
        default=None,
        help="the board's profile json (default: <board stem>.pcb-eval.json beside it)",
    )
    ap.add_argument(
        "--converge",
        action="store_true",
        help="solve at h, 0.7h and 0.5h, and judge on the finest against its mesh error",
    )
    ap.add_argument(
        "--tol",
        type=float,
        default=0.01,
        help="--converge: flag a drop UNSETTLED when its last shift is more than this fraction of it",
    )
    ap.add_argument(
        "--ideal-vias",
        action="store_true",
        help="every via one node over both layers (default: barrels from the profile's fab plating)",
    )
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.board is None:
        ap.error("the board file is required")
    with open(a.board, encoding="utf-8") as fh:
        text = fh.read()
    try:
        t_cu, line = copper.thickness(copper.layers(text), a.t_um)
    except ValueError as e:
        ap.error(f"copper: {e}; give --t-um")
    print(line)
    try:
        prof, ppath, how = boardprofile.load(a.board, a.profile)
        boardprofile.need(prof, "pdn", ppath, "pdn.py")
    except ValueError as e:
        ap.error(str(e))
    T = parse(text)
    bad = boardprofile.unknown(prof, pad_ids(T))
    if bad:
        ap.error(
            f"profile {ppath} names pads this board does not have: {', '.join(bad)}"
        )
    rails = boardprofile.pdn(prof)
    nets = list(rails) if a.net is None else a.net
    lost = [n for n in nets if n not in rails]
    if lost:
        ap.error(
            f"--net {' '.join(lost)}: not in the profile's pdn ({', '.join(rails)})"
        )
    print(f"profile {ppath} ({how})")
    drills = [float(kid(v, "drill")[1]) for v in kids(T, "via") if netname(v) in nets]
    try:
        barrel, vline = copper.barrels(
            prof.get("fab"), copper.board_mm(text), drills, a.ideal_vias
        )
    except ValueError as e:
        ap.error(str(e))
    print(vline)
    hs = (a.h, round(0.7 * a.h, 4), round(0.5 * a.h, 4)) if a.converge else (a.h,)
    out = []
    for net in nets:
        source, loads, budget = rails[net]
        try:
            out.append(
                (
                    net,
                    check(
                        T,
                        net,
                        source,
                        loads,
                        budget,
                        hs,
                        a.contact,
                        t_cu,
                        a.tol,
                        barrel,
                    ),
                )
            )
        except (NotConnected, ValueError) as e:
            print(f"{net} REFUSED: {e}")
            out.append((net, "REFUSED"))
    got = {v for _, v in out}
    verdict = (
        "REFUSED"
        if "REFUSED" in got
        else "UNDECIDED"
        if "UNDECIDED" in got
        else "OVER BUDGET"
        if "OVER" in got
        else "WITHIN BUDGET"
    )
    print(
        f"PDN {verdict}: "
        + ", ".join(f"{n} {v}" for n, v in out)
        + ("" if a.converge else f" (one mesh, h={a.h:g}: --converge for its error)")
    )
    return (
        2
        if verdict in ("REFUSED", "UNDECIDED")
        else 1
        if verdict == "OVER BUDGET"
        else 0
    )


if __name__ == "__main__":
    sys.exit(main())
