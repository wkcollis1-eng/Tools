# pcb-eval

Review tools for KiCad 10 boards. Each tool exists here once and is used for every board.

They were moved here on 2026-10-08 from three places:

- the local review kits in `C:\Users\wkcol\pcb-eval\<board>\tools\` (Top Off Charger, Battery Bank Monitor, UPS Monitor);
- `DIY-LiFePO4-UPS/Top-Off-Charger/pcb/gnd_drop.py`.

The kits keep their boards, results and one-off scripts. Commands in their READMEs that predate the move still say `tools/`.

## Run

```text
python run.py --list               every tool, with the first line of its docstring
python run.py <tool> [args...]     e.g. python run.py dump board.kicad_pcb dump.json
```

`run.py` picks the interpreter from the tool's folder:

| folder | needs | runs under | tools |
|---|---|---|---|
| `kicad/` | `pcbnew` | KiCad's Python: `KICAD_PYTHON`, default `C:/Program Files/KiCad/10.0/bin/python.exe` (it has no scipy) | dump, connsilk, fabcheck, inplace, islands, narrow, offcentre, outlines, padconn, variant, viafill, viamove |
| `solve/` | numpy, scipy | the Python that runs `run.py` | gnd_drop, netdrop, pdn, tracknet, viapath |
| `report/` | standard library | the Python that runs `run.py` | drcset, dumpdiff, gerbgeom |

`run.py` returns the tool's exit code. It exits 2 itself, without running anything, in four cases:

- the tool name is unknown;
- no arguments were given;
- KiCad's Python is missing;
- a tool name appears in two folders. There is one copy of each tool.

Each tool's docstring gives its own arguments.

`common/` holds standard-library modules that tools in more than one folder import, so each rule is written once. It holds no tools. `copper.py` reads the copper thickness from a board's stackup and the board's thickness, and from those and the profile's plating gives each via barrel's resistance. `rules.py` reads the design rules from a board that a `kicad/` tool has loaded; it is handed the board, so it imports nothing from KiCad. `boardprofile.py` reads and checks a board's profile. `groundnet.py` names the ground net and checks that the board has it.

## Profiles

Which pads a net runs between, and which pads a ground pour runs from and to, cannot be read from the board. They are in a profile: `<board stem>.pcb-eval.json` beside the board, or the file given with `--profile FILE` (`dump.py`: `profile=FILE`).

```json
{
  "about": "which board, and where these pads came from",
  "paths": {"NET": [[["REF", "PAD"], ["REF", "PAD"]], [["REF", null]]]},
  "total": {"name": "label of the sum line", "nets": ["NET"]},
  "gnd": {"source": ["REF", null], "sink": ["REF", "PAD"], "shared": ["REF", "PAD"]},
  "pdn": {"NET": {"source": ["REF", "PAD"], "loads": [[["REF", "PAD"], 1.5], [["REF", null], 0.2]], "budget_mv": 25}},
  "fab": {"plating_um": 25.4, "source": "where the plating figure comes from"}
}
```

- `paths`: each net's two ends. An end is a list of pads solved as one node; `null` means every pad of that reference on the net. Read by `tracknet.py` and `netdrop.py`. `viapath.py` reads the keys of `paths` and `pdn`, less the ground net, as the board's power nets.
- `total` (optional): the nets `tracknet.py` adds up, and the label of that line.
- `gnd`: the GND pour's source and sink. `shared` (optional) is a pad whose drop from the source `gnd_drop.py` prints as `R_shared`. When it matches no GND pad or more than one, gnd_drop prints `R_shared   not solved` with the count. Until 2026-10-08 it left the line out without saying so; on the rev 0.8 Top Off Charger, U2.2 is not a GND pad.
- `pdn` (2026-11-25): each rail's source pad, its loads with their currents in amps, and the most drop it may have, in mV. Read by `pdn.py`, which holds the source at 0 V, draws every load's current at once, and prints each load's drop and margin, the copper loss, the peak current density per layer and each via's current. `--converge` re-solves at 0.7h and 0.5h and judges against the mesh error. Exit 0 within budget, 1 over, 2 refused or undecided. What it leaves out and why the peak density is a locator, not a value: its docstring. Give a load its worst-case current, not a typical one.
- `fab` (optional, 2026-12-01): the via barrels' copper plating in µm, and where that figure comes from. Both are required: a plating with no source is refused. `netdrop.py`, `pdn.py` and `gnd_drop.py` give each via a barrel of R = ρL / (π(d + t)t), with L the board thickness from `(general (thickness))`, d the drill and t the plating, and print the line `vias: barrels from geometry, ...` with a 0.3 mm drill's value. They read the drill as the finished hole [I]; the line also prints the value if it is the drilled hole. With no `fab` every via is 0 Ω, and they say so: `vias: IDEAL - the profile has no "fab" ...`. `--ideal-vias` asks for that on purpose. A board file with no thickness is refused unless `--ideal-vias` is given. OSH Park 2-layer: 25.4 µm (1 mil) [S, docs.oshpark.com/services/two-layer, Copper Specifications]. On 1.6 mm board that makes a 0.3 mm via 1.062 mΩ, or 1.259 mΩ if 0.3 mm is the drilled size [D].

`dump.py`, `netdrop.py`, `gnd_drop.py`, `pdn.py` and `viapath.py` print the profile they used and whether it was given or found beside the board. `dump.py` copies the profile into the dump with its file name; `tracknet.py` reads it from there and prints that name for each dump.

A tool refuses:

- a board with no profile. There is no default. Until 2026-10-08 every board got the Top Off Charger's pads; on the UPS Monitor THT board `gnd_drop.py` printed a drop table from TB2 to TB1 without saying whose pads those were.
- a key it does not know, a pad the board does not have, or a profile without the section it needs;
- in `tracknet.py`, a dump with no profile, or two dumps whose profiles name different nets or sums.

`tests/fixtures/toc_1100.pcb-eval.json` is the Top Off Charger's: the old `PATHS` table and gnd_drop pad set, verbatim. Start another board's profile from it, with that board's pads.

## Board-specific values

These tools were copied as they were. What was tied to one board is now read from the board or from its profile:

- **Read from the board's profile (2026-10-08):** `solve/tracknet.py`'s `PATHS` table, which `netdrop.py` imported, and `solve/gnd_drop.py`'s pad set (design doc §7.3). Both were the Top Off Charger's, for every board.
- **Read from the board (2026-10-08):**
  - `kicad/viamove.py`'s clearance, hole-to-hole and copper-to-edge come from the board's design settings, and it prints them on its first line. It refuses a board that has a netclass with another clearance or a `.kicad_dru`, because it applies one clearance to every net and no custom rules. Until then they were the Top Off Charger's `0.2, 0.25, 0.5`, hard-coded.
  - `kicad/inplace.py`'s clearance and copper-to-edge come from the same reading (`common/rules.py`), printed on its second line. It refuses the same boards unless given `clearance_mm`. Until then they defaulted to the Top Off Charger's `0.2` and `0.5`.
  - The copper thickness in `solve/gnd_drop.py`, `solve/netdrop.py` and `kicad/inplace.py` comes from the board's stackup (`common/copper.py`), and each prints it on its first line. They refuse a board whose F.Cu and B.Cu differ, and say "35 um assumed" for a board with no stackup. `--t-um` (inplace: `t_um=`) overrides it. Until then gnd_drop used 35 µm unless given, and the other two always did.
  - `kicad/dump.py` records the stackup's copper as `copper_um`, and `solve/tracknet.py` uses each dump's, printing it per board. tracknet refuses a dump without `copper_um` (written before 2026-10-08: re-run `dump.py`) and one whose F.Cu and B.Cu differ. `report/dumpdiff.py` reports a copper change. Until then tracknet used 35 µm.
- **Given, else `GND`, and checked against the board (2026-10-08):** the ground net in `kicad/islands.py`, `kicad/padconn.py` and `solve/gnd_drop.py`. Give it with `gnd=NAME` (gnd_drop: `--gnd NAME`). Each prints `ground net NAME (default|given)`: first in islands and padconn, after the profile line in gnd_drop. A board with no net of that name is refused, and the refusal lists the board's nets (`common/groundnet.py`). The name is not in the profile, because islands and padconn need no profile. Until then `GND` was assumed. On a board whose ground has another name, islands printed `F.Cu islands 0` and padconn printed the zones and no pads, both with exit 0. gnd_drop stopped with a traceback.
- **All boards, as an assumption:**
  - `tracknet.py` treats vias as ideal links, because its track keys ignore the layer. Add each via barrel's resistance by hand.
  - Until 2026-12-01, `netdrop.py` and `pdn.py` joined a via's two layers in one node, at 0 Ω, and `gnd_drop.py` did the same unless given `--barrel-mohm`. On a track that changes layer through two vias, each ideal via disc also shorts its own diameter of track, so on the Top Off Charger the hop read 4.814 mΩ, below the 4.956 mΩ of the clean track. With barrels it reads 6.938 mΩ [D]. The barrels are now on by default (see `fab` above). THT pads are still one node over both layers: a pin and its solder fill them.

On another board, check these values against its `.kicad_pro` and stackup before reading a figure from these tools.

## Comparing Gerbers (2026-12-01)

`report/gerbgeom.py A.gbr B.gbr` says whether two RS-274X files plot the same image: exit 0 SAME, 1 DIFF, 2 refused. Use it to ask whether a fab set is still current: export the board again with `kicad-cli pcb export gerbers` and compare each layer with the file that was sent.

A text diff cannot answer that. KiCad does not keep its object order or its aperture numbers fixed between versions. One board's copper, exported by KiCad 10.0.6 and by 10.0.8, differed as text on both copper layers with no primitive changed.

gerbgeom compares the multiset of primitives (flashes, lines, arcs, regions). Each carries its aperture's definition, a macro's body included, and the layer polarity; order and D numbers are dropped. It refuses, rather than skips, what it does not read: step and repeat, single-quadrant arcs, an arc inside a region, files whose units or format differ, and Excellon drill files, which it says to compare as text. An empty layer, such as paste on a THT board, is a valid image.

`--self-test` checks three things: each normalisation gives SAME (renumbered apertures, reordered objects, reversed lines and arcs, rotated and reversed contours, changed macro comments); each kind of change gives DIFF; each unsupported input is refused. Proven on 2026-12-01:

- eight copies of the tool, each with one normalisation or refusal broken, all failed the self-test;
- every layer of the three fixtures' exports, 39 files, compared SAME with itself.

## Tests

```text
python tests/run_tests.py            compare every case with tests/expected/; exit 1 on any difference
python tests/run_tests.py --record   rewrite tests/expected/ (read the git diff before committing it)
python tests/run_tests.py islands    run only the cases whose name contains "islands"
```

The suite runs every tool through `run.py` on public boards (`tests/fixtures/SOURCES.md`). For each case it compares the exit code, the output and any output files with the recorded run. It needs KiCad 10 (`KICAD_PYTHON`, and `KICAD_CLI` for the DRC cases) and a Python with numpy and scipy.

- A change that should leave a tool's output alone must pass unchanged.
- A change that should alter it is re-recorded with `--record`. The diff of `tests/expected/` then shows exactly what moved.

**Fault cases.** `tests/make_fault.py` writes a copy of a clean board with one fault:

- a 0.20 mm via drill;
- a ground island with its vias deleted;
- a module moved past the board edge;
- other design rules, a netclass with another clearance, and a `.kicad_dru` (viamove, inplace);
- 70 µm copper, F.Cu and B.Cu of different thickness, and no stackup (gnd_drop, netdrop, inplace, and dump with dumpdiff and tracknet), and a dump written before `copper_um` existed (dumpdiff, tracknet);
- the ground net renamed `GNDX`, run once without a name and once with `GNDX` given (islands, padconn, gnd_drop). Given the name, each prints the clean board's figures.
- `viahop NET` (2026-12-01): the middle third of NET's longest track moved to the other layer, with a 0.6/0.3 mm via at each end and no refill. `viapath.py` must FAIL it, naming both vias. `netdrop.py` must read V_Fused 6.938 mΩ with barrels and 4.814 mΩ with `--ideal-vias`. The difference is 2.124 mΩ, twice the 1.062 mΩ barrel, because every amp crosses both vias [D]. Exported to Gerbers, `gerbgeom.py` must list the two 0.6 mm via flashes and the F.Cu track split around them. Its clean case compares two exports of the same board, which must be SAME, and another case gives it a drill file, which it must refuse.

Profile faults need no board copy. The case writes the bad profile itself (a key the tools do not know, a pad the board lacks, one net fewer than the other dump's), or runs a board that has none (dump, tracknet, netdrop, gnd_drop, pdn). `pdn.py`'s cases write their own rails, so the fixture profile, which `dump.py` copies into the dump cases, is unchanged. They cover a load at a current that puts the rail over budget (exit 1), a budget inside the mesh error (UNDECIDED, exit 2), a load pad that is not on the net, a load of 0 A, and a profile with no `pdn`. `pdn.py --self-test` also checks that one via with a barrel adds R_b to a load's drop, and two in parallel add R_b/2. The clean case checks that VIN+ at 1 A reads netdrop's VIN+ resistance, 6.813 mV for 6.813 mohm, as the shared `network()` requires.

The barrel cases (2026-12-01) check four things:

- `gnd_drop.py` reads the same pour from the profile's plating and from `--barrel-mohm` at the same value: 2.0364 mΩ, up from 1.9645 mΩ with ideal vias [D].
- A `fab` without a source is refused.
- A board file with its thickness removed is refused.
- Every case with no `fab` prints the IDEAL line.

WRITE steps write UTF-8: the board file has `±` in it, and Windows' default cp1252 broke the read.

Each fault case names a pattern its output must contain. The clean case beside it must not contain that pattern. `--record` will not write a case whose patterns fail.

Proven on 2026-10-08:

- Two runs in a row passed.
- In a copy of this folder, each of these failed the suite with exit 1: a looser drill limit in `fabcheck.py`, a changed copper thickness in `netdrop.py`, and a deleted expected file.

## Tried on a board with a known fault (2026-10-08)

`kicad/outlines.py` and `kicad/islands.py` had never been run on a board with a known fault (UPS Monitor review, 2026-10-07). The fault cases above did that:

- **`islands.py`** found pads by testing whether the pad's centre lay in the fill. A thermal-relief pad's centre sits in a cutout, so the test missed it. On the clean rev 0.8 Top Off Charger, four connected slivers printed `GND vias 0  GND pads []`, each touching a U4 GND pad. Fixed the same day:
  - a via or pad now counts when its copper on that layer overlaps the island;
  - an island with neither is tagged `<- no GND via or pad`;
  - the fault case must show the tag, and both clean boards must not.

  Tracks are not checked, so a tagged island may still reach GND through a track. On the UPS Monitor THT board every island touches a GND pad, so there is no fault case for that board.
- **`outlines.py`** printed each footprint's extents but not the board edge, so U1 moved past the edge was not flagged. Fixed the same day:
  - it prints the board edge's bounding box;
  - it tags each extent beyond the edge `PAST EDGE <mm>`;
  - the fault case must show the tag on U1's F.Fab, and the clean board must not.

  The tag is information, not a FAIL: modules may overhang by design. On the clean rev 0.8 board it marks only silkscreen extents (U2, U4, TB1, U3). It is a bounding-box test, so on a non-rectangular outline it misses an overhang into a notch.

## How the move was proven

The Tools pre-commit hooks (`ruff --fix`, `ruff-format`) reformatted every moved file except `gnd_drop.py`, so a byte comparison of source files proves nothing. Some code also changed to satisfy the linter:

- variables named `l` became `ly`;
- one-line `lambda`s became `def`s;
- unused imports were removed.

Instead, each old and new copy was run with the same arguments in an empty directory, and exit code, stdout, stderr and output files were compared byte for byte. There were 29 cases, run against the three kits' boards:

- **28 were identical.**
- **1 differed, as expected.** Comparing the 2026-10-06 17:09 and 2026-10-08 11:00 Top Off Charger dumps, the old Battery Bank Monitor `dumpdiff.py` silently dropped `pad D6 ADDED`, and this copy reports it.

Two copies of tools had drifted between kits. Each was merged into the version that does more:

- `dumpdiff.py` is the UPS kit's: it reports added and removed pads, where the others raised KeyError on a removed pad.
- `variant.py` is the Top Off Charger kit's: it adds the `relief=` and `pad=` operations.

## Adding a tool

1. Put the tool in the folder for the runtime it needs. Its name must not already exist in another folder.
2. Make the first line of its docstring the summary that `--list` prints, and say there what the tool assumes about the board.
3. Before trusting the tool, prove it on a board with a known fault and on a clean board. It must report the fault and stay silent on the clean board.
4. Add its cases to `tests/run_tests.py`: a clean case, and a fault case built by `tests/make_fault.py` with the pattern that shows the fault. Record them with `--record`, and run the suite before committing.
