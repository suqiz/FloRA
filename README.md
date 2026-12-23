# FloRA — Flow Reaction Architecture

## Introduction

**FloRA** (Flow Reaction Architecture) is a domain-specific language and compiler for describing flow chemistry setups and automatically generating their schematics.

Flow chemistry setups are commonly communicated through manually drawn schematics. Although effective, these drawings can be time-consuming to maintain and prone to inconsistencies, particularly as systems grow in complexity or undergo frequent modifications.

FloRA introduces a *Flow Chemistry as Code* approach, allowing researchers to describe experimental setups using a concise language that is both human- and machine-readable. Components such as pumps, mixers, reactors, separators, and analytical instruments are declared in a plain-text *.flora* file and linked through explicit material connections. From this description, FloRA lays out the equipment, routes the tubing, produces a vector schematic, and checks the process for a range of common errors.

From the same file, FloRA also generates a CSV equipment list, a JSON model, and a report of stream flow rates and reactor residence times. Keeping the file in version control alongside experimental records makes it easy to track changes to the process.

[Quick start](#quick-start) · [Examples](#examples) · [Command line](#command-line) · [Python API](#python-api) · [Language reference](#language-reference) · [Checks and limits](#checks-and-limits)


[View the source](examples/complex.flora) · [Open the full-size SVG](examples/complex.svg)

## Quick start

You need **Python 3.10 or later**. To render process diagrams, install [Graphviz](https://graphviz.org/download/) and check that `dot -V` works in your terminal. You can run checks and export reports, JSON, CSV and DOT without Graphviz.

From the repository root, install the CLI and render the diagram above.

```sh
python -m pip install .
flora examples/complex.flora --title -o process.svg
```

Open `process.svg` in a browser. To try FloRA from a checkout without installing it, replace `flora` with `python flora.py` in any command below.

### Write your first process

Save this as `mix.flora`. The two feeds share a flow setting, so changing `q` updates both.

```text
flora 0.3;
let q = 0.5 mL/min;

process "Two feeds, one coil" {
  syringe_feed A(label="Feed A", flow=q);
  syringe_feed B(label="Feed B", flow=q);
  mixer M(label="Mix");
  coil R(label="Reaction coil", volume=5 mL);
  collector Z(label="Product");

  A -> M;
  B -> M;
  M -> R -> Z;
}
```

```sh
flora mix.flora --check --strict
flora mix.flora --title -o mix.svg
flora mix.flora --format report -o mix.txt
```

In `mix.txt`, the two feeds combine to **1 mL/min**. The 5 mL coil has a calculated residence time of **5 min**. Change `q` to `1 mL/min` and rerun the report to see the residence time drop to **2.5 min**.

## Examples

Each example pairs an editable source file with its rendered diagram. The labels in the showcase also demonstrate Unicode support.

| Process | What to look for | Files |
| --- | --- | --- |
| Pressure feedback | A probe on the mixed stream sends a signal to a feed pump | [Source](examples/showcase/feedback.flora) · [SVG](examples/showcase/feedback.svg) |
| Parallel reactors | A 1:1 split feeds two coils in separate temperature zones | [Source](examples/showcase/parallel.flora) · [SVG](examples/showcase/parallel.svg) |
| Pumped recycle | Three feeds and a return line meet at a four-input mixer | [Source](examples/showcase/recycle.flora) · [SVG](examples/showcase/recycle.svg) |
| Photoreactor | A direct return and a feedback signal share one diagram | [Source](examples/showcase/photo.flora) · [SVG](examples/showcase/photo.svg) |

## Command line

```sh
flora examples/showcase/photo.flora --title -o photo.svg
flora examples/features.flora --style cards -o cards.svg
flora examples/complex.flora --format bom -o equipment.csv
flora examples/complex.flora --format json -o process.json
flora --gallery -o symbols.svg
```

Without `-o`, FloRA writes beside the input file using the extension for the selected format.

| `--format` | Extension | Contents |
| --- | --- | --- |
| `svg` (default) | `.svg` | Scalable process schematic |
| `dot` | `.dot` | Graphviz source for the card layout |
| `json` | `.json` | Resolved model, stream flows and residence times (`flora-ir/1`) |
| `bom` | `.csv` | Equipment and probes with labels, zones, parameters and notes |
| `report` | `.txt` | Stream endpoints, flows, reactor residence times and temperature zones |

The default `publication` style draws equipment symbols and orthogonal pipes. Blue lines carry material forward, teal lines show recycle paths and dashed purple lines show signals. Add `--title` for a heading and a key to the line types in use. Use `--style cards` for a compact view with labeled equipment cards.

## Python API

`compile_file` and `compile_text` return the output as a string and a list of warnings. Compilation errors raise `flora.CompileError`. Use `load_model` to inspect the resolved equipment and streams directly.

```python
import json
from flora import compile_file

output, warnings = compile_file("examples/complex.flora", format="json")
model = json.loads(output)

for item in model["equipment"]:
    minutes = item["residence_time_min"]
    if minutes is not None:
        print(item["name"], minutes, "min")
```

## Language reference

A file contains optional definitions and one `process` block. The `flora 0.3;` header is optional. Identifiers can contain Unicode characters. Use ASCII punctuation and double quotes for strings.

### Connections and controls

| Syntax | Meaning |
| --- | --- |
| `A -> P -> M;` | Connect equipment in sequence |
| `outlet: R -> B (label="Product");` | Name and label a single stream |
| `probe pressure PT on outlet;` | Attach a probe to a named stream |
| `PT ~> P (label="Interlock");` | Draw a control signal to equipment |
| `zone Bath(temp=40 °C) { coil R(volume=5 mL); }` | Group equipment at a common temperature |
| `align column A, B;` | Place equipment in the same column |
| `align row P, R;` | Align equipment horizontally in publication style |

- **Ports.** Single ports can be omitted. FloRA reserves explicit ports first, then assigns remaining mixer inputs and splitter outputs in declaration order. Name separator and switch valve outlets explicitly, as in `S.top` or `V.out2`.
- **Streams.** A single connection accepts `label`, `flow` and `recycle`. Mark the return edge of a loop with `(recycle=true)` and set its flow on the edge or the pump feeding it.
- **Probes.** Choose `pressure`, `temperature`, `flow`, `ir`, `uv` or `ph`. A probe can also refer to an equipment outlet if it identifies one stream unambiguously.
- **Captions.** Equipment displays its `label` or its type. Hover over a symbol for its identifier. SVG captions omit unit defaults and calculated residence times. Probes display an extra caption only when given a `label`.

### Reusable units

An included `.flora` file can define constants and reusable `unit` blocks. FloRA resolves paths relative to the file containing the `include`. Save this example in the repository root to use the bundled [feed unit](examples/lib/feeds.flora).

```text
include "examples/lib/feeds.flora";

process "Metered feed" {
  use Feed A(reagent="Solvent", rate=1 mL/min);
  collector Z;
  A -> Z;
}
```

The unit exports its pump outlet as `out`. You can connect the whole instance as `A` and refer to the pump inside it as `A.P`. See [the two-feed example](examples/nitration.flora) for a signal targeting a pump inside a unit.

### Equipment

All 23 equipment types accept `label` and `note`. Mixers, splitters and switch valves support two to five ports on their configurable side.

| Type | Default ports | Additional attributes |
| --- | --- | --- |
| `source` | — → out | reagent, conc |
| `gas_source` | — → out | gas, flow, pressure |
| `syringe_feed` | — → out | reagent, conc, flow, volume |
| `pump`, `mfc` | in → out | flow |
| `mixer` | in1, in2 → out | inputs, volume |
| `splitter` | in → out1, out2 | outputs, ratio |
| `switch_valve` | in → out1, out2 | outputs, position |
| `separator` | in → top, bottom | temp |
| `reactor`, `coil` | in → out | volume, length, id, material, temp |
| `packed_bed` | in → out | volume, length, id, material, temp, catalyst |
| `photoreactor` | in → out | volume, length, id, material, temp, wavelength, power |
| `heater`, `cooler` | in → out | temp |
| `filter` | in → out | pore |
| `sensor`, `pressure_sensor`, `flowir` | in → out | — |
| `bpr` | in → out | pressure |
| `valve` | in → out | position |
| `collector` | in → — | volume |
| `waste` | in → — | — |

### Units

Units are case-sensitive. Write a number followed by a unit, such as `500 µL/min` or `4 bar`.

| Quantity | Supported units |
| --- | --- |
| Volume and liquid flow | L, mL, µL (uL), L/min, mL/min, µL/min (uL/min), L/h, mL/h |
| Gas flow | sccm, slpm |
| Temperature and pressure | °C, K, bar, psi, kPa, MPa, atm |
| Time, length and power | s, min, h, nm, µm, mm, cm, m, W |
| Concentration, mass and amount | M, mM, mol/L, mg, g, mmol, mol |

## Checks and limits

Run `--check` to validate a process without writing files or invoking Graphviz. Render the SVG to check layout and routing as well. Errors (`E…`) stop compilation. Warnings (`W…`) become fatal under `--strict`. Repeat `--allow CODE` to silence specific warnings.

| Code | Meaning |
| --- | --- |
| `W201` | Unknown attribute, ignored by the compiler |
| `W301–W304` | Unconnected port, missing feed, missing sink or disconnected equipment |
| `W305` | A heated zone reaches the boiling-point threshold without a downstream back-pressure regulator |
| `W306` | A declared flow disagrees with a calculated flow |
| `W307` | Gas–liquid flow prevents a residence-time estimate |
| `W308` | The recycle flow is unknown |
| `W401–W403` | A zone encloses unrelated equipment, a signal could not be routed, or the cards style ignored row alignment |

**Calculation assumptions.** FloRA divides reactor volume by known positive liquid flow to estimate residence time. It assumes steady state and additive volumes, ignoring thermal expansion and volume changes from reactions. A sum across parallel reactors does not describe the travel time along either branch.

- A pump can set the flow back to a feed along an unbranched inlet line. Inference stops at a branch, recycle edge or explicit flow setting.
- A splitter uses `ratio="3:1"` to send three quarters of its inlet flow to `out1` and one quarter to `out2`. A switch valve with `position="out2"` sends all known flow to `out2`. An omitted or unrecognized position leaves outlet flows unknown. Explicit stream flows take precedence.
- The default threshold for `W305` is 60 °C. Set `solvent_bp` on the process to change it. FloRA checks the diagram and cannot establish whether a process is safe to run.
- Layout is left to right. Vertical layouts and manual pipe waypoints are unsupported. Conflicting alignment constraints can cause `E401`.

## Development

Install the test dependencies from the repository root with Graphviz on your `PATH`.

```sh
python -m pip install -e ".[test]"
python -m pytest
```

The [compiler](flora/compiler.py) parses the source, [resolves the model](flora/model.py), [checks the process](flora/checks.py) and sends the result to a [renderer](flora/render) or [exporter](flora/export.py). To add equipment, start with the [device registry](flora/registry.py) and [symbol library](flora/symbols.py).

## License

FloRA is distributed under the [MIT License](LICENSE).
