# netlist_viewer

RC netlist analysis for layout and process sensitivity work, with a
self-contained 3D HTML viewer (works offline: three.js and plotly.js are
embedded in the page).

For one netlist (SPICE + .pos or DSPF) and an optional structure file:

* **Elmore delay** of every driver -> sink arc, exact on RC meshes, with the
  **contribution of every resistor and every capacitor** (heat map in 3D)
* **Effective resistance** driver -> sink with the contribution of every
  resistor; for power nets port -> every device pin and an IR map
* **Capacitance by layer**: own layer / other layer / ground matrix, in fF
  and weighted by delay (which capacitance actually costs delay), aggressor
  nets ranked by delay cost
* **Sensitivities**: dT/dR of every resistor, dT/dC of every capacitor,
  per-layer elasticities and a **process ranking** (delay change at
  +sigma of each layer's R and C, R also recomputed exactly)
* **Neck / single-via detection**: wires with a high resistance per length
  for their layer, vias with a high resistance or carrying the whole sink
  current, ranked by their share of the delay
* **Complexity / coupling metrics** of every net (portfolio chart)
* **Version diff** of two netlists: the delay difference split exactly by
  resistor class, by capacitance (ground layer / aggressor net) and by
  region
* **Compare** 2 to 5 netlists against a base (versions of one layout:
  other extraction settings, values or tools; or one design in other
  processes): index tables (rows = indices, columns = base, other,
  difference, relative difference), a waterfall of why the delay
  changed (by cap group / layer pair and by resistor layer), every net
  and sink side by side; each netlist with its own settings
* **3D view** of the net (wires and vias) and of the structure shapes
  (metal, via, poly ... boxes and polygons), coloured by any of the above,
  with layer toggles, clip box, z scale and picking; **own colours** per
  layer and per net
* **Merged layers** (a1 + a2 + a3 = a) and **cap groups** (cf = the
  capacitance between a_poly|b_poly and nsd|psd), set in the settings or
  in the page, used by the What-if, the Sensitivity, the net report and
  the coupling page; pie charts of the capacitance by layer and by group
* **What-if** in % per layer, merged layer and cap group, written back as
  a netlist (`scale`) and verified; a **Sensitivity** tab with bar charts
  per layer / group for the Elmore delay, Reff and Ctot
* A **Help** tab (also `docs/elmore.txt`) that explains every number and
  the settings behind it
* Every run writes **`run.toml`** (absolute paths, options and every
  changed setting, merged layers and cap groups included):
  `netlist_viewer run OUT/run.toml` does it again
* The **.pos** and **.cap** (structure) files next to a netlist are found
  on their own
* **Simulations** (`analyze --sim`): the netlist simulated with the R of
  every layer and the C of every layer pair scaled (locally or with
  bsub: time limit, retries, cache), the measured changes next to the
  Elmore ones, a Delay model switch (Elmore / simulation vs Elmore /
  simulation only), merged layers and cap groups made in the page
  evaluated from the simulated parts; a device-only job (R 0.001 ohm, no
  C) lets the page leave the device delay out ("minus device delay")

## Install

```
pip install numpy scipy pyyaml          # required (python 3.8+)
pip install scikit-sparse               # optional: CHOLMOD, faster on big nets
```

Unpack anywhere and run the launcher directly; no PYTHONPATH and no
`python -m` needed, from any directory and any shell (also through a
symbolic link, e.g. in ~/bin):

```
/path/to/netlist_viewer/bin/netlist_viewer analyze design.sp -s design.struct -o out
```

The launcher uses `NETLIST_VIEWER_PYTHON` when it is set; otherwise the
`python3` it is started with when that is 3.8+ with numpy, scipy and
pyyaml; otherwise the first such `python3.x` on the PATH.
`python -m netlist_viewer ...` from the unpacked directory works too.

## Quick start

```
bin/netlist_viewer synth -o demo
bin/netlist_viewer synth --kind bus -o demo2      # dense coupling between many nets
bin/netlist_viewer synth --kind demo -o demo3     # layer / structure cases, see demo3/README.txt
bin/netlist_viewer synth --kind groups -o demo4   # merged layers, cap groups, colours, see demo4/README.txt
bin/netlist_viewer synth --kind compare -o demo5  # sets for compare, see demo5/README.txt
bin/netlist_viewer analyze demo/cell_a.spf -s demo/cell_a.struct -o demo_out
bin/netlist_viewer diff demo/cell_a.spf demo/cell_b.sp -s demo/cell_a.struct -o demo_diff
bin/netlist_viewer compare demo5/version/compare_version.toml -o demo_cmp
bin/netlist_viewer compare a.spf b.spf c.spf --name A,B,C --base B -o cmp_out
bin/netlist_viewer stack demo/cell_a.struct --netlist demo/cell_a.spf -o layer_map.toml
bin/netlist_viewer config            # settings in effect and the files read
```

Open `demo_out/index.html` in a browser.  Each run also writes
`summary.txt`, CSV tables (see Outputs) and `run.toml` (see Run files).

Options of `analyze` and `diff`:

| option | meaning |
|---|---|
| `-s FILE` | structure file (3D shapes and the layer z stack); default: the .cap file next to the netlist (see Files next to the netlist); `-s none`: no structure |
| `-c FILE` | another settings file, read after `config/config.toml` (TOML; YAML for `.yaml` / `.yml`) |
| `--net REGEX` | analyze only these nets |
| `--view-net REGEX` | nets embedded in the 3D view (default: the `view_nets` slowest) |
| `--bbox x1,y1,x2,y2` | 3D view region in um |
| `--layers M1,M2,VIA1` | layers shown in 3D |
| `--min-share 0.001` | 3D: drop resistors whose largest delay share is below this |
| `--pos FILE` | .pos file of a SPICE netlist; default: the .pos file next to the netlist; `--pos none`: no .pos file |
| `--vdd REGEX`, `--vss REGEX` | nets that are VDD / VSS rails (signal paths; default: found from the devices) |
| `--signal REGEX` | nets that are signals even if `power_nets` matches them |
| `--path IN:OUT` | signal path to embed (repeatable; default: every input to every net it reaches) |
| `--z-map FILE` | z of netlist layers missing from the stack: `REGEX TARGET` per line (see Input formats) |

The analysis always uses whole nets: the region, layer and share filters
only decide what is drawn (cutting a net before solving would change its
delay).

### Files next to the netlist

Netlist, .pos and structure file are usually kept in one folder.  When
`--pos` or `-s` is not given, analyze, diff, compare and scale look in the
netlist's folder:

* `.pos` (SPICE netlists only) and `.cap` (structure file): the file with
  the netlist's name (`cell.sp` -> `cell.pos`, `cell.cap`) if there is
  one, else the only file with that extension in the folder;
* two or more files with that extension and none with the netlist's
  name: none is taken (the log says so; give `--pos` / `-s`);
* `none` (`--pos none`, `-s none`, `pos = "none"` in a TOML file): no
  file and no search.

The log names every file it took and why.  diff uses one structure for
both netlists (`-s`, else the one next to A, else the one next to B);
compare one per netlist.

### Run files (run.toml)

Every analyze, diff, compare and scale run writes `OUT/run.toml`: the
command, the absolute paths of every input file (netlists, pos, structure,
z map; `"none"` where there was none), the options and every setting
that differs from the built-in defaults, `layer_merge`, `cap_groups`,
`layer_map`, colours ... included, wherever they came from
(config/config.toml, `-c`, a comparison file).  Do the same run again:

```
bin/netlist_viewer run demo_out/run.toml               # into the same folder
bin/netlist_viewer run demo_out/run.toml -o demo_out2  # into another one
```

The file is self-contained (`read_program_config = false`: the program's
config/config.toml is not read, its values are in the file), so a later
change of config/config.toml does not change the rerun.  Edit it to
change a path, an option or a setting:

```
command = "compare"          # analyze, diff, compare or scale
out = "/abs/cmp_out"
read_program_config = false
base = "v1"
mode = "version"

[options]                    # the command line options
net = ""
path = ["I:ZN"]

[settings]                   # settings of every netlist
struct_xy_scale = 0.001

[settings.layer_merge]
a = ['a\d+']

[settings.cap_groups]
cf = ['a_poly|b_poly <-> nsd|psd']

[[dataset]]
name = "v1"
netlist = "/abs/v1.sp"
format = "spice"
pos = "/abs/v1.pos"
structure = "/abs/cell.cap"
z_map = "none"

[[dataset]]
name = "v3"
netlist = "/abs/v3.spf"
format = "spice"
pos = "none"
structure = "none"
z_map = "none"

[dataset.settings]           # settings of this netlist only
miller_factor = 1.0
```

A run file is also a comparison file: `compare OUT/run.toml` reads it.

## Settings: config/config.toml

Every command reads `config/config.toml` of the program automatically, so
the settings are kept in one place instead of a file per run.  The file
lists every setting with its explanation, an example and its default;
change a value and run the program.  The log shows which files were read
and which settings differ from the default:

```
settings /path/netlist_viewer/config/config.toml: 2 changed (miller_factor, ground_layers)
```

Order, later wins:

1. built-in defaults
2. `config/config.toml` (environment variable `NETLIST_VIEWER_CONFIG=PATH`
   reads another file instead; `NETLIST_VIEWER_CONFIG=none` no file)
3. `-c FILE` (TOML; YAML for `.yaml` / `.yml`, as in older versions)
4. command line options (`--vdd`, `--vss`, `--signal`, `--path`, `--z-map` ...)

A setting that is deleted or commented out takes its default, so the file
may also keep only the values you change.  TOML in short:

```
miller_factor = 2.0                       # number
view_merge = false                        # true / false, lower case
spice_delimiter = ":"                     # text in quotes
ground_layers = '^(NSUB|PSUB|\w*WELL)$'   # regex: single quotes keep \ as typed
ground_nodes = ["0", "gnd!"]              # list (may span lines)
layer_z_map = [
    '^M1_dr$     M1',
    '^VIA_X\w*$  M1 M2',
]

[layer_map]                               # a table: every line below it
M1 = ["metal1", "M1_dr"]                  # belongs to it, so the tables
VIA1 = ["via1"]                           # (layer_map, layer_merge, cap_groups,
                                          # layer_colors, net_colors,
                                          # process_sigma) come last
```

Mistakes are reported with the line: a regex in `"..."` with `\w`
(`invalid escape`, use `'...'`), `auto` without quotes, a misspelt name
(`did you mean ...`), a setting written below `[layer_map]`.

```
bin/netlist_viewer config                                   # values in effect, files read, changes marked
bin/netlist_viewer config --write my.toml                   # complete file with the values in effect
bin/netlist_viewer config --write config/config.toml --defaults   # reset to the defaults
bin/netlist_viewer config --template my.toml --defaults     # every setting commented out (# key = default)
                                                            # and the [sim] table with every key
```

The `-c` file may also hold the simulations: a `[sim]` table at its end
(see Simulations); `analyze -c FILE` runs them.

`--write` keeps an existing file as `FILE.bak`.  Upgrading: unpacking a
new version over the old directory replaces `config/config.toml`; keep a
copy first (or unpack to a new directory), put it back, then run
`bin/netlist_viewer config --write config/config.toml` to add the
settings of the new version with your values kept (comments you wrote
yourself are not kept; the `.bak` file has them).

## Merged layers, cap groups and colours

Four tables of the settings (also editable in the Groups tab of the page,
which applies a change to every page at once and saves the four tables as
TOML to paste into `config/config.toml`):

```
[layer_merge]                 # merged layer = [patterns of its layers]
a = ['a\d+']                  # a1, a2, a3
poly = ['(a|b)_poly']

[cap_groups]                  # group = ['SIDE <-> SIDE', ...]
cf = ['a_poly|b_poly <-> nsd|psd']
gate_gnd = ['poly <-> GND']   # GND: the ground capacitors
up = ['a <-> a']              # coupling between a1, a2, a3

[layer_colors]                # layer, merged layer or cap group = colour
a = '#6a4ce2'
cf = '#ec4647'

[net_colors]                  # net name pattern = colour
ZN = '#00b894'
'Z\d' = '#f2a600'
```

* Every pattern is a regular expression for the whole name, not case
  sensitive (`a\d+` matches A1 but not A1X).  Single quotes keep the `\`.
* A layer belongs to the **first** merged layer that matches it; a layer
  with the name of a merged layer belongs to it.  A merged layer named
  like a layer of another merged layer is refused (ambiguous knobs).
* A side of a cap group matches a layer by its own or its merged name;
  `GND` is the ground side, `?` a capacitor end without layer.  The order
  of the two sides does not matter.  A layer pair that matches several
  groups belongs to the **first** one; the Groups tab and
  `layers_debug.txt` list such pairs and patterns that match nothing.
* Statistics by layer: ground and same-layer capacitors go to their
  layer, a capacitor between two (merged) layers half to each.  By layer
  pair or group: every capacitor to its pair; a pair in no group stays a
  layer pair.  The 3D view and the z keep the single layers.
* Colours: an exact name first, then the patterns in order; the other
  layers and groups take the palette colours that are still free.
  `process_sigma` also takes merged layers and cap groups
  (`cf = { c = 0.1 }`).
* Grouping is by name and per dataset, so the same settings apply to
  every netlist of a run (also both sides of `diff`); `compare` gives
  every netlist its own settings (see Comparing netlists).

## Comparing netlists

```
bin/netlist_viewer compare compare.toml -o cmp_out
bin/netlist_viewer compare a.spf b.spf c.spf --name A,B,C --base A -s cell.struct -o cmp_out
```

Two to five netlists, one of them the **base**; the others are compared
with it.  Every netlist is analyzed on its own, with its own settings, so
another extraction tool or another process can have other layer names,
merged layers, cap groups and ground layers.  The comparison file (TOML)
holds the datasets and their settings; paths are relative to the file:

```
title = "one layout, three extractions"
mode = "version"            # or "process" (labels only)
base = "v1"                 # any dataset; --base overrides it
config = "common.toml"      # settings of every netlist (optional)

[[dataset]]
name = "v1"
netlist = "v1.spf"          # pos = "v1.pos", format = "spice" for SPICE
structure = "cell.struct"   # optional: 3D shapes, layer z, ground plane

[[dataset]]
name = "v3"
netlist = "v3.spf"
config = "v3.toml"          # its own settings, read after common.toml
settings = { miller_factor = 1.0 }        # inline settings, read last
net_map = ['(.*)_n2  \1']   # REGEX REPLACEMENT: net names onto the base's
pin_map = ['X(\w+)  \1']   # the same for instance:pin of the sinks
```

* **Matching**: nets by name after `net_map`, sinks by instance:pin
  after `pin_map`.  Nets that are not in every netlist are listed in the
  page and in `summary.txt`.
* **Rows meet by name**: the rows of the tables are merged layer and cap
  group names.  Give the layers of another process the names of the base
  with `layer_merge` (`a = ['m[123]']`) or `layer_map`, and define the
  same cap group names in every netlist's settings.
* **Same arc**: the arc and the sink of the base's slowest sink are used
  in every netlist ("Elmore delay, own slowest sink" is each one's own).
* **Input nets** (arc "in", port to the gates): the Sink box of one net
  picks any gate instead of the slowest; every gate has its own T, Reff
  and delay split (`input_sinks` per net, default 64).
* **Power nets** (VDD, VSS ...) are not victims: their capacitance is the
  coupling of the signal nets to them, which is in the signal nets'
  Ctotal and Ccoupling (the row "Ccoupling to power nets").  "power nets
  as nets" lists them in the net box (own Ctotal / Cground / coupling, no
  delay).
* **Ccoupling: chosen nets to chosen nets** (Scope): victim and aggressor
  nets as regular expressions (empty: all), the coupling of every victim
  to every aggressor summed, by coupling group, by aggressor and by
  victim, for every netlist.  A capacitor between two nets that are both
  victims and aggressors counts half from each side (once in all);
  "power nets as aggressors" off leaves the coupling to power nets out.
  Capacitance without the Miller factor.
* **Structure file**: optional per netlist (`structure =`, or the .cap
  file next to the netlist); each netlist is drawn in 3D with its own
  structure (a file used by several netlists is embedded once).  Without
  one there is no 3D structure and no ground plane from the stack for
  that netlist (set `ground_layers` or `ground_z`; the comparison warns
  when the ground layers differ).  `--no-3d` leaves the 3D data out
  (smaller page).
* **Two 3D views side by side** (3D view, Focus: "two 3D views side by
  side"): two netlists next to each other, each with its own structure,
  camera, zoom and panel; "same camera" turns and zooms both together;
  "same net, colouring and scale" passes the net, arc, sink and colouring
  of one view to the other, and both colour with the larger range of the
  two (the same colour is the same value in both).
* **Difference to another netlist** (3D view, Colour: "Difference to",
  pages with two or more datasets): every wire of the net is coloured by
  the change of the "Resistors by" value (R, R per length, Reff
  contribution, cumulative Reff, delay contribution, ...) against the
  matching wire of the same net in the other netlist, as a relative (%)
  or an absolute change: blue lower, grey unchanged, red higher, the
  range set by the wires with at least 1% of the largest value, so a
  small layer that changed by 30% stands out.  Wires are matched by layer
  and end points, else by the nearest wire of the same layer; unmatched
  wires are grey (the legend counts them).  Hover shows both values.
  With Structure "heat", a shape is coloured by the change of the sum
  over its wires (unchanged shapes light, so the changed ones stand out;
  a higher Structure opacity shows them more).  Net colours (Colour:
  "net colours") draw a net in one colour instead of the values: switch
  them off to see the values themselves.
* **Capacitance terms**: Ctotal = the total capacitance of a net, split
  by layer (merged layers, the layer groups; a capacitor between two
  layers half to each) or by net.  Ccoupling = the capacitance between two
  different nets (signal or power; the other end is not ground), split by
  coupling group (the cap groups; a layer pair in no group stays a pair).
  Cground = Ctotal - Ccoupling (the capacitors to ground), split by own
  layer.  The page, the Details tables and the CSV files use these terms.
* **Compare tab, basic first**: a tile per netlist (T, Ctot, Reff), the
  capacitance share of every netlist as pies side by side (Ctotal by
  layer or net, Ccoupling by coupling group, or ground / coupling),
  compact tables of the capacitance (Ctotal by layer or net, Ccoupling by
  coupling group, by the other end), the resistance and the delay (a
  chart of the values, one bar per netlist, can be switched on), and the
  delay sensitivity: bars of the elasticity per knob (Ccoupling of a
  coupling group, Ctotal of a layer, Cground of a layer, R of a layer), one bar
  per netlist, with a What-if beside it (a % per knob for every netlist
  or one; T recomputed from the delay split, exact for C and for R on nets
  without loops).  With simulations (diff / compare with `--sim` or a
  `[sim]` table) "Delay of" picks a simulated measure (the default) or
  the Elmore delay of the nets: the elasticities and the What-if then
  come from the simulations of each netlist with its own decks (the
  measured value plus the simulated change of every layer / layer pair at
  its factor), and with the Delay model "simulation vs Elmore" each value
  shows the ratio simulated change / Elmore change of the measure's arcs.
  The rest is in Details, drawn when opened: why the
  delay changed, all tables, values, nets / sinks, matching and settings.
* **Tables** (Details "All indices", `compare_tables.csv`): delay;
  capacitance (total: Ctotal, Ccoupling to signal / power nets, Cground,
  coupling share; Ctotal by layer; Ccoupling by coupling group and by
  layer pair; Cground by layer); resistance (Reff, Reff / R sum / R per
  um / R per via / length / vias by layer); delay by layer (R by layer,
  Ctotal by layer, Ccoupling by coupling group, Cground by layer: delay
  cost in ps); sensitivity (the same split / T, the knobs of the
  What-if) and net size; for one net or all nets found
  in every netlist (C, R sums and sizes summed; delay, Reff and
  elasticities averaged); absolute, % of the netlist's own total, or
  capacitance per um of wire.
* **Why the delay changed** (waterfall, `compare_attribution.csv`): the
  change T_B - T_A split by Ccoupling of coupling group, Cground of layer
  and R of layer from the ratios C_B / C_A and Reff_B / Reff_A (formulas
  in the Help tab, section 13).  Exact for a uniform scaling of every
  term on trees and for any C change; the rest is what one ratio per term
  does not explain (values moved along the net, other segmentation, R on
  meshes).
* The page computes the tables from the embedded records, so a change of
  the merged layers or cap groups of a netlist on the Groups tab (own
  rules per netlist, or "same rules for every dataset") updates them.
* `compare_detail_nets` (default 400): the delay split (delay by layer,
  sensitivity, waterfall) is embedded for that many of the slowest nets.

## Input formats

SPICE netlist + .pos (as in netlist_cmp):

```
.SUBCKT block I ZN VSS VDD
Rp1 ZN&p1 ZN&p2 100 $lvl=M1        node "<net>&<suffix>"; $lvl optional
C1 ZN&p1 0 1e-17 $lvl1=M1
C2 ZN&p1 A&3 2e-17 $lvl1=M1 $lvl2=M2
XM1 d g s b nch L=...              instance; terminals = instance pins
.ENDS
N ZN&p1 0.02 0.03 M1               .pos: N <node> <x> <y> <layer>
```

DSPF:

```
*|DELIMITER #
*LAYER_MAP
*1 M1
*|NET ZN 9e-17
*|P (ZN X 0 0.1 0.2) // $lvl=1
*|I (XM0#d XM0 d X 0 0.03 0.04) // $lvl=19
*|S (ZN#1 0.2 0.5) // $lvl=5
RA1 ZN#1 ZN#2 15566 $lvl=14
C1 ZN#1 A#3 1e-17 $lvl1=5 $lvl2=7
XM0 XM0#d XM0#g XM0#s XM0#b nmos
```

Layer attributes: a resistor reads `$lvl` or `$layer`; a capacitor reads
`$lvl1/$lvl2` or `$layer1/$layer2` (a single `$lvl` applies to both ends).
Without them the layers of the nodes are used (.pos, *|S / *|I / *|P).
A resistor between two layers is named after the only via layer of the
structure stack between them (e.g. `VIA1`), otherwise `M1-M2`.  So a
SPICE + .pos netlist without any layer attribute gives the same resistor
classes as a DSPF with `$lvl`.

Layer names: the .pos layer names of the SPICE + .pos flow are the names
of the structure stack.  The DSPF `*LAYER_MAP` names / numbers are a
different set: map them to the stack names with `layer_map` in the
settings file (`[layer_map]` table, `stack_name = ["dspf names"]`).

Structure file:

```
; INTERCONNECT/VIA STACK (FROM THE TECHNOLOGY FILE)...
; z=10.22
;  M13
; z=7.3
; VIA12
; z=7.12
; VIA12, layerx
; z=6
; M12, M12a, M12b
; z=5
...
; z=0 --- groundplane ----          text after the number is a comment;
; NSUB...                            'groundplane' marks the ground plane
; z=-0.0001
; LAYERS (FROM THE TECHNOLOGY FILE)...
layer M1 ... ID=1 ...
conformalLayer n_gpoly_var:qwer ... ID=333 ...
layer a_dr ID=2 capLayer=1 plotLayer=1   drawn as ID 1 (see below)
layer M2 0.2 0.3 ID=3 ...               z bottom, z top right after the name
;*************** BODY ******************
(setLayer 41
100 20 110 30)                     rectangle x1 y1 x2 y2, z from the stack
(setLayer 2
200 40 220 50
200 60 220 70)                     one rectangle per line
(setLayer 55
poly 2.2 3.2
(123 20
125 21
123 21))                           polygon, z from 2.2 to 3.2
(setLayer 33
200 40 1 220 44 3)                 box x1 y1 z1 x2 y2 z2
```

A header line before a block tags the shapes of the blocks that follow,
up to the next header:

```
simpleFloat                        floating metal (no signal)
(setLayer 21 ...)
complexFloat                       floating metal (no signal)
(setLayer 31 ...)
net VDD                            shapes of net VDD
(setLayer 21 ...)
node 1 1&p1 ...                    shapes of node 1&p1 of net 1 (read as
(setLayer 21 ...)                  node <net> <node> ...)
dielectricLayer metal0_xx ; 3.9    background dielectric: the block that
(x1 y1 z1 x2 y2 z2 ...)            follows is skipped
deviceRegion ; device111           device channel, named by the text
(setLayer 11 ...)                  after ';'
RCchecksum xxxxxxxx xxxxx          end of the body, nothing after it is read
```

Text after `;` on a body line is a comment.  Unknown header words, lines
with a number count other than 4 or 6 and coordinates outside a setLayer
block are skipped with a warning (Summary page / data check) instead of
stopping the run.

How the tags are used:

* **floating** shapes and **device regions** each have a switch in the
  3D view (Show: `floating`, `device regions`); floating shapes are drawn
  lighter and more transparent; hovering shows the tag (simpleFloat /
  complexFloat, device name, net, node).
* device regions have their own section (Device regions): one colour
  (picker, default amber), a colour per device or grey by layer; their
  own opacity; solid, outline or both; in front of the other shapes
  (not hidden inside diffusion / poly); device names as labels; a device
  name filter (regex).
* resistors and coupling capacitors are placed only on shapes of their
  own net (net / node tags) when the structure net names match the
  netlist; untagged shapes are used next, device regions last, floating
  shapes never.  The data check reports how many structure nets were
  found in the netlist.
* Structure: Shapes `only shapes of the shown nets` keeps the shapes with
  the net tag of a shown net or with one of its resistors on them.

Layer lines with `plotLayer=<ID>` / `capLayer=<ID>`: the shapes of that
layer are drawn with the name and the stack z of another layer id, in the
order plotLayer > capLayer > own ID (the first whose name has a z in the
stack, followed through further plotLayer / capLayer entries).  In the
example `a_dr` (ID 2) is drawn as `a` (ID 1), so its shapes belong to
layer `a` in the 3D view and in the placement of resistors; the hover
says "structure layer a_dr, drawn as a by its plotLayer".  A layer with
shapes and no z on any of the three is listed with the reason in
`layers_debug.txt` (and the data check); its shapes without explicit z
are not drawn.

Layer lines with two numbers right after the name (`layer M2 0.2 0.3
ID=3`): z bottom and z top of the layer (file units, either order).  They
win over the `; z=` stack; both are kept and compared, and
`layers_debug.txt` lists every layer under STACK Z CHECK as `same`,
`MISMATCH` (with the difference of bottom and top), `layer line only` or
`; z= only` (no z on its line: the `; z=` value is used).  A mismatch is
also a warning in the log and on the summary page.  A single number after
the name is ignored with a CHECK line.  The plotLayer > capLayer > ID
order above still decides which layer draws the shapes, with each
layer's z taken from its line first.

z of a layer with plotLayer / capLayer that has a z of its own (e.g.
`layer M1_dr 0.21 0.29 ID=91 plotLayer=21`): by default its shapes are at
the z of the layer that draws them (M1); with the setting
`struct_layer_z = "own"` they are at their own z (0.21 .. 0.29), still
named, coloured and switched as M1.  A layer without a z of its own keeps
the plotLayer z.  `layers_debug.txt` shows which z is used ("own z ... not
used" / "own z"), the hover says "at its own z".

A layer listed in several slabs of the stack spans all of them (VIA12
above: 6 .. 7.3).  x/y are scaled by `struct_xy_scale` (`auto` matches the
structure extent to the netlist extent by a power of ten), z by
`struct_z_scale`.  Netlist layer names are matched to stack names
directly (case-insensitive) or through `layer_map`; `stack --netlist`
lists the matches and writes a template.

Heights that are not in the stack:

* Rules first (`--z-map FILE` or the setting `layer_z_map`): one rule per
  line, the first regex that matches the netlist layer name wins, only
  for layers missing from the stack:

  ```
  # netlist layer   z from
  ^M2_.*            M2          # the z of stack layer M2
  ^LOCALINT$        M1 M2       # between M1 and M2 (a via layer fills the gap)
  ^TOPX$            1.2 1.4     # z bottom, z top in um
  ```

  Use it when the guess below is wrong, e.g. a chain of missing layers
  that reaches a stack layer only on one side (then the side, above or
  below, comes from the name order and can be wrong).
* Otherwise a netlist layer missing from the stack goes between the stack layers
  it connects to through resistors (the nodes before and after it): from
  the lowest to the highest of them, a via layer filling the gap between
  them, a wire layer with the usual layer thickness in the middle of the
  gap.  Layers with stack layers on both sides are placed first, so a
  chain of missing layers (`VIA1`, `M2` both missing) is placed step by
  step; a layer connected to one stack layer only goes right above or
  below it (as the name order says); a layer connected to none falls back
  to the name order above the stack.  The data check, the summary page
  (Layers) and the hover say where each z came from.  Missing layers have
  no shapes.
* A node without a layer: the layer of its wires; with vias only, the
  middle between the lowest and the highest z of the nodes it connects
  to (repeated through chains of such nodes).

`layers_debug.txt` (written next to summary.txt) lists every netlist
layer with its z and where it came from, the z map rules and the layers
they matched, the layers whose z was guessed from one side or the name
order (CHECK), the ground layers, the structure stack and every
structure layer id with its plotLayer / capLayer and the layer that
draws it (WARNING for layers without z).  `stack --netlist` prints the
same.

Ground layers: a capacitor whose other end is on a node at or below the
ground plane (`ground_z`, default `auto`: the stack z line marked
`groundplane`, else 0; tolerance `ground_z_tol` 0.001 um) or on a layer
matching `ground_layers` (regex, e.g. `^(NSUB|PSUB|NWELL)$`) is a
capacitor to ground, not coupling: it is not drawn as a coupling stick,
not listed as an aggressor and not multiplied by the Miller factor.
`ground_z = "off"` turns the z rule off.  The data check counts these
capacitors; the summary page marks ground layers.

Nodes at the same point (same net, x, y and layer) are kept as they are
(they are different netlist nodes) and drawn on top of each other; the
data check counts them, the hover of one lists the others ("same point",
"shorted" when they are merged by a short).  A node given twice in the
.pos file with different positions keeps the last line (data check
note).

## The 3D view

The side panel has collapsible sections, all closed when the page opens
("open all" / "close all" above them); each header shows its current
state.

**Without a GPU** (a server: WebGL runs on the CPU, e.g. SwiftShader or
llvmpipe) the 3D view is slow, the rest of the page is not.  Rendering
speed (side panel):

* quality `auto` (default: `full` with a GPU, `low` without), `full`
  (screen resolution, antialiasing), `fast` (1 pixel per CSS pixel, no
  antialiasing), `low` (half), `lowest` (a quarter: 16 times fewer pixels
  than full on a 2x screen);
* "lower resolution while turning or zooming" (on without a GPU): a
  quarter while the mouse moves the view, back after 250 ms;
* hover `on`, `when the mouse stops` (250 ms) or `off` (click still
  works).

The choice is kept in the browser (localStorage) and passed to the two
views side by side; `#q=low&qm=1&qh=still` in the URL sets it too.  The
page draws only on a change (no continuous loop).

**Legend** (top left): `-` / `+` size, fold (header only), `x` hides it
(the button "legend" brings it back), drag the header to move it, double
click resets.  The View section has the same switches and the size; the
two views side by side have their own setting ("legends" in their bar,
smaller by default).

| section | what it does |
|---|---|
| Focus | dataset (each with its own structure file), the net coloured by the analysis, its arc and sink; with two or more datasets: two 3D views side by side |
| Show | switches: R network, C coupling (sticks from the victim node to the aggressor node), C to ground (dots on the wires), nodes, drivers / sinks, structure, floating shapes and device regions (when the structure file tags them) |
| Nets | every net embedded in the page: show several at once (check box), pick the focus (radio), filter by name, `+ aggressors` adds the aggressor nets of the focus net; **coupling between two nets**: pick net A and net B and show only them, only the capacitors between them (lines and faces) and a summary (total C, share of each net's coupling, delay cost on each net, C by layer pair); also from a clicked capacitor ("only this pair of nets") |
| Layers | one row per layer, ordered by height, with switches for R, C and S (structure); click a layer name to see only that layer (again: back), a column head to switch the whole column |
| Region | x / y / z range with two-handle sliders or numbers; `shown nets`, `all`, or a box of radius r around the last clicked point |
| Colour | difference to another netlist (relative or absolute change of the value of "Resistors by" against the matching wire, see above); resistors by delay contribution, cumulative delay (Elmore at the wire), delta delay across the wire, Reff contribution, cumulative Reff (driver -> wire, 1 A into the sink), delta Reff, current share, R, R per length, capacitance, neck; capacitors by delay cost or value; nodes by cumulative delay / Reff / capacitance; other nets grey or by their own slowest arc; thresholds hide small resistors / capacitors; "only the current path" keeps the resistors that carry at least the given share of the sink current |
| Nodes and labels | node size; labels with the layer name, the node name or both, for all shown nodes, the focus net, the drivers and sinks, or only the nodes you click; name filter (regex); overlapping labels hidden; at most N labels drawn in the visible part of the view |
| Signal path | input net, output net and transition; show / off; colour the path by current density, current, charge or share of the net charge; VDD and transition time; only the main current path; table of the nets (role, charge, current, peak density) and devices (see Signal path) |
| Device regions | (with deviceRegion tags) colour: one colour / per device / by layer, opacity, solid / outline / both, in front of the other shapes, device names, name filter |
| Structure | heat of the shown nets on the shapes, or grey by layer; opacity; all shapes or only the shapes of the shown nets; coupling on faces (own / aggressor / both, faces making up X % of the total); edges: thin lines along the shape edges with their opacity (off by default, setting `view_edges`) |
| View | resistors drawn as lines (default; width in pixels, readable at any zoom) or as boxes (metal width and layer thickness); capacitor line width; x / y / z scale (1 when the page opens, settings `view_x_scale` ...); click selection on / off, its colour and edge width; 3D / top / front / side |

Two 3D views side by side (Focus, pages with two or more datasets): the
page opens two copies of its 3D view next to each other, left the base,
right the dataset shown (both can be changed in the bar above them).
Each has its own camera, zoom, region and panel (closed at first; the
button at the left edge opens it).  "same camera" passes every turn and
zoom of one view to the other; "same net, colouring and scale" passes
the net, arc, sink, the colouring choices and the colour scale of the
view you change to the other one, and both use the larger value range
of the two (with "Difference to", the larger change); net colours and
the Structure colour follow too; close or Esc goes back.  Each view is a
full copy of the page in the browser, so a very large page needs twice
the memory.

Click selection (View, on by default, setting `view_select`): a click on
a structure shape, a wire, a capacitor, a pin, a face or a node colours it
and draws its edges thick (a node gets a ring); the info panel opens as
before.  Shift or Ctrl + click adds or removes, a click on empty space
clears, a drag only turns the view.  The selection stays while the view
turns and the scales change.

Coupling on faces (Show: C on faces): every coupling capacitor between a
victim node and an aggressor node is drawn along the ray from one to the
other; its capacitance (and delay cost) is added to the face where the
ray leaves the victim's shape and to the face where it enters the
aggressor's shape.  Side-by-side wires light up their facing side walls,
wires above each other their top / bottom faces.  To keep it readable
only the largest faces that make up a chosen share of the total are drawn
(default 80 %), optionally only the own or only the aggressor faces; the
legend says how much of the coupling could be mapped to shapes.

Heat colours go from blue (low) to red (high) in the 3D view and in all
heat maps (the ramp is interpolated in OKLCH and keeps at least 3.6:1
contrast on the light and the dark background); differences (version
diff) use blue (faster) - grey (no change) - red (slower).

Nodes: every netlist node of the shown nets with coordinates is drawn
(`view_all_nodes`, at most `max_view_nodes` per net), and the aggressor
end of each shown coupling capacitor whose net is not shown.  A node
shows when its layer has R or C on in the layer table.  Values of a node
(capacitance, cumulative delay / Reff) are those of its electrical node
after shorts are merged.

Hovering shows the values of wires, vias, nodes, capacitors, faces,
structure shapes, drivers and sinks.  Clicking keeps them in a panel with
buttons to focus that net, to cut the region around it, or to see only
its layer.  Dots (nodes, capacitors to ground, drivers / sinks) are picked
by their distance to the mouse on the screen (the nearest within a few
pixels, the front one on a tie), so the pick does not depend on the zoom
or the z scale; then wires, capacitors and devices; structure shapes only
when nothing else is under the mouse.

## Signal path

Where the signal goes through a cell, e.g. an inverter: from the input
port net `I` through the gate of the devices it drives, across their
channel to the output `ZN`, with the current that charges `ZN` coming
from VDD (`ZN` rise) or going to VSS (`ZN` fall).  No device model is
needed; the model is static CMOS switching:

* Net roles: VDD rail, VSS rail or signal.  `--vdd`, `--vss`,
  `--signal` (settings `vdd_nets`, `vss_nets`, `signal_nets`) decide when
  given; otherwise a `power_nets` net fed mostly by P devices is VDD,
  mostly by N devices VSS (or by its name: vss, gnd, ...).  The page
  lists the rails it used.
* Inputs: port nets that drive gate pins and touch no channel.  Outputs:
  the nets the input reaches through the devices, up to
  `path_max_stages` stages (`I -> ZN -> Z0` is two stages).  Other
  pairs: `--path IN:OUT` or `signal_paths`.
* A stage X -> Y: an output rise is the pull-up (P devices) between Y and
  a VDD rail, a fall the pull-down (N devices) to a VSS rail.  Channel
  paths may pass internal nets (series stacks: no port, no gate pin).  A
  channel path conducts when one of its devices is gated by X; its other
  devices are taken as on, parallel paths without X as off.  Stages
  invert (rise, fall, rise ...).
* Charge: the capacitor charging current of the Elmore model on the
  mesh (G v = c with the drivers at 0, i = (v_a - v_b) / R per
  resistor), with c the net capacitance plus `path_pin_cap` (0.1 fF) at
  every gate pin and `path_port_load` (1 fF) at the output port.  The
  input net is charged from its port, a stage output from the drain /
  source pins of its conducting devices.
* Supply: the same charge enters at the rail port and leaves at the rail
  side pins of the conducting devices (split equally between parallel
  channel paths); through an internal net it flows from the output side
  device to the rail side device.  Charge is conserved: the output, the
  internal nets and the rail carry the same total.
* Page numbers: Q = charge per volt x VDD (fC), I = Q / transition time
  (an average, uA), current density = I / drawn wire width (mA/um;
  vias show their current in the hover).  VDD and the transition time are
  set in the page (defaults `path_vdd`, `path_slew`).

The 3D view colours the nets of the path (heat), draws the devices as
amber lines (gate -> channel middle, source -> drain) and shows their
device regions (when the structure file has them) in amber;
"only the main current path" keeps the resistors on the largest current
walk from the source to the sinks.  Hover a wire for its current and
density, a device line for its stage, share and charge.

## Report, coupling and portfolio pages

* Net report: delay / Reff by resistor class, capacitance matrices,
  aggressors, process sensitivity, top resistors, **cumulative delay and
  cumulative resistance along the main current path** (from the sink,
  follow the resistor that carries most of the current back to the
  driver; vias marked), necks, sinks.
* Coupling: a matrix of the coupling with selectable rows and columns
  (victim net, victim layer, aggressor net, aggressor layer, aggressor
  type), value (delay cost or capacitance), and normalisation (% of the
  row, of the column, of the total, or absolute), ground optional, with
  the largest couplings as a table; victim and aggressor nets can be
  filtered by name.  "power nets as aggressors" (on) counts the
  capacitors to VDD / VSS ..., which are part of every signal net's
  Ctotal and Ccoupling; "power nets as victims" adds their rows (no delay
  cost).  The text above the matrix says what is counted.
* Net report and coupling: pie charts (or two rings: merged layers /
  groups inside, their layers / pairs outside) of the total capacitance
  by layer and of the capacitance by layer pair or cap group; the
  coupling matrix also has the dimension "layer pair / cap group".
* What-if: a change in % per layer or merged layer for R, Ctotal and
  Cground, per coupling group (cap group, else layer pair) for
  Ccoupling, plus all R / all C / all Ccoupling / all Cground (the knobs
  of the Compare tab's sensitivity); the page recomputes at once the
  Elmore delay, Reff and Ctot of every embedded net and sink, with the
  change per net as a chart and a sortable table.  Rows: the slowest
  sink of every net, or every sink of the input nets, or every embedded
  sink.  The el. column and the tooltips give each knob's elasticity.
* Sensitivity: the elasticity (or the change at +/- sigma) of the Elmore
  delay, Reff or Ctot to the R and C of every layer, merged layer and cap
  group, as bars, for one sink of a net or over all nets (median and
  largest, at the slowest sink of each net; or "input nets: every sink on
  its own", since the gates of an input net belong to different cells).
  Click a bar for the What-if of that knob.
* Groups: the editors of the four tables above, the result (members,
  pairs of every group with their capacitance, pairs in no group) and the
  check messages.
* Help: how every number is computed (Elmore, Reff, D2M, Ctot, Miller
  factor, contributions, sensitivity, What-if, groups, built-in
  assumptions) and the settings of the run; the same text is
  `docs/elmore.txt`.
* Portfolio: all nets as a scatter plot and a sortable table.
* Summary: the data check, the layer table, the estimated sheet
  resistance and summary.txt.

### From what-if to a netlist (verification)

The What-if page saves its multipliers (and the merged layers and cap
groups of the page) as `whatif_scaling.yaml` and shows the command that
turns them into a real netlist:

```
bin/netlist_viewer scale design.sp -w whatif_scaling.yaml -s design.struct -o scaled --verify
bin/netlist_viewer scale design.sp --r M2=0.7 --r VIA1=1.5 --c M2=1.3 --g cf=1.2 -o scaled
bin/netlist_viewer scale design.sp --cg poly=0.8 --cc cf=1.4 --cc "M1 <-> M2=1.2" -o scaled
```

The file keys (and options): `r` (`--r`) R per layer or merged layer,
`c` (`--c`) Ctotal per layer, `cg` (`--cg`) Cground per layer (its
capacitors to ground), `cc` (`--cc`) Ccoupling per coupling group (a cap
group name, else the pair `A <-> B` of merged layer names), `g` (`--g`)
every capacitor of a cap group, and `all_r`, `all_c`, `all_cc`, `all_cg`.
They multiply: `c: {M1: 1.1}` and `cg: {M1: 1.1}` make the ground
capacitors of M1 1.21 x.  A key that matches nothing is reported.

`scale` writes `scaled/design_scaled.sp` (and the .pos) in the same format
as the input: only the values of the R and C lines change (DSPF: also the
`*|NET` totals), every other line stays, and two comment lines at the
top say what was scaled.  The copy can replace the original in a
simulation deck.  With `--verify` it also analyzes the copy, compares the
recomputed Elmore delay and Reff of every sink with the page's prediction
(`verify.csv`: predicted, recomputed, change and error), and writes the
diff page (original A against scaled B, `index.html`).

### What-if: how it is computed

For every embedded sink the Elmore delay is split exactly into a matrix
over (resistor class, layer pair of the capacitor):

```
T_k = sum_{r, p} M[r, p],   M[r, p] = sum_{e in class r} R_e i_e(k) i_e(C_p)
```

where `i_e(C_p)` is the charging current of the capacitors of layer pair
p alone (own layer, other layer or ground).  The factors:

```
sR[r] = r[class] x r[merged layer of the class] x all_r
sC[p] = c[own layer]                          (other end ground or no layer)
      = (c[own layer] + c[other layer]) / 2   (two layers)
        x g[cap group of the pair]
        x cg[own layer] x all_cg              (capacitor to ground)
        x cc[coupling group of p] x all_cc    (else)
        x all_c,                     c[layer] = c[name] x c[merged name]
T' = T + sum (sR[r] sC[p] - 1) M[r, p]
Reff' = Reff + sum (sR[r] - 1) Reff[r]     Ctot' = Ctot + sum (sC[p] - 1) Ctot[p]
```

This is exact for capacitance changes and for nets without loops (also R
and C together); on nets with loops (via arrays, straps) the resistance
part is first order (on the synthetic cells, every layer's R changed at
random: +/-10 % within 0.06 % of the exact delay, +/-30 % within 0.3 %,
x0.5 .. x2 within 1.7 %).
`scale --verify` recomputes the scaled netlist and reports the error.

## Simulations: measured sensitivities (analyze --sim)

The Elmore delay is the wire part of the delay.  To see what a change of
R or C does to the measured delay (driver, receiver and waveform
included), `analyze --sim SIM.toml` simulates the netlist with scaled
values and collects the measures of the simulator (`.mt0`):

```
bin/netlist_viewer synth --kind sim -o simdemo       # a demo with a stand-in simulator
cd simdemo
../bin/netlist_viewer analyze cell.sp -c cell.toml --sim sim.toml -o out
cd ab                                                # two netlists, one settings file with [sim]
../../bin/netlist_viewer analyze A/invd1.sp -c invd1.toml -o outA
../../bin/netlist_viewer analyze B/invd1.sp -c invd1.toml -o outB
```

Put the netlist, its .pos, the structure (.cap) and the decks in one
folder; the simulation file says how to run them.  It can be a file of
its own (`--sim SIM.toml`, the keys below at the top level) or the
`[sim]` table of the settings file: one file for both,

```
bin/netlist_viewer analyze A/invd1.spf -c invd1.toml -o out_A     # [sim] in invd1.toml: simulated
bin/netlist_viewer analyze A/invd1.spf -c invd1.toml --sim none   # Elmore only
```

with `[sim]`, `[[sim.deck]]`, `[[sim.measure]]`, `[[sim.pair]]` after
the settings and their tables (`config --template FILE` writes one with
every key; `docs/sim_two_netlists.toml` is a complete example: two
netlists, rise / fall decks, csh, `hspice invd1.sp`).  The keys:

```toml
runner = "lsf"                 # or "local"
queue = "short"                # bsub -q
time_limit = 10                # minutes per job (bsub -W; local: killed)
retries = 2                    # a failed job is run again this often
max_running = 200              # LSF jobs in the queue at once
jobs = 4                       # local: jobs at once
bsub_options = ""              # more bsub options, e.g. "-R rusage[mem=2000]"
work = "nlv_sim"               # job folders (a sub folder per netlist)
factors = [0.9, 1.1]           # every knob is simulated at these
knobs = ["r_layers", "c_pairs", "groups", "all"]
nets = []                      # per net R and C knobs (regex), optional
c_min_share = 0.0              # skip layer pairs with a smaller C share
verify = ["whatif.yaml"]       # What-if files simulated as a whole
keep_netlists = false          # keep the scaled netlist copies
device = true                  # one more job per deck: the devices alone
device_r = 0.001               # ... with every R this value (ohm), no C

shell = "/bin/sh"              # runs the commands; "/bin/csh" for source x.csh

[[deck]]                       # one per simulation file (rise, fall, ...)
name = "rise"                  # optional: job folder name (default: file name)
file = "tb_rise.sp"            # has .include of the netlist
commands = '''
module load hspice
hspice -i tb_rise.sp -o tb_rise
'''
mt0 = "tb_rise.mt0"            # default: <deck file name>.mt0
measures = ["tpd_rise", "tslew_rise"]   # several per deck are fine

[[measure]]                    # optional: the Elmore arcs of a measure
name = "tpd_rise"
arcs = ["ZN:rise:XMN3:g"]      # NET:ARC[:SINK]; ARC rise, fall, in, slowest
unit = "ps"                    # the page's unit (the .mt0 is in seconds)
```

In the `[sim]` table of a settings file the same keys are `[sim]`,
`[[sim.deck]]`, `[[sim.measure]]`.

* **Arcs**: `NET:ARC[:SINK]`, ARC `rise` (P pull-up), `fall` (N
  pull-down), `in` (an input net: port to gates), `slowest`; SINK a pin
  (`XMN3:g`), a port (`port:ZN`), or `pmos` / `nmos` = the slowest gate
  pin of a P / N transistor (no instance names: the same measure fits
  several netlists).  Several arcs are added up: from the input port to
  the output port of an inverter, ZN rise = `["I:in:pmos",
  "ZN:rise:port:ZN"]`, ZN fall = `["I:in:nmos", "ZN:fall:port:ZN"]`.
* **Several netlists, one file**: a deck is for the netlist it includes
  (`.include` of that file; `@NETLIST@` = any netlist), so the file can
  list the decks of A and of B and `analyze A` runs the decks of A.  Two
  decks of the same file name (`A/rise/invd1.sp`, `A/fall/invd1.sp`) get
  their folder in the name (`rise_invd1`) or the `name =` given.  A
  measure of the same name in two decks is `<deck name>:<measure>`
  (`rise:tpd`, `fall:tpd`), also in `[[measure]] name`.  The labels are
  made per netlist from its own decks: with one deck per netlist the
  measure keeps its plain name (`delayr`), and a `[[measure]]` named
  `<deck name>:delayr` is taken as `delayr` of that deck.  The plain name
  is simpler and is what matches the measures of two netlists side by
  side.  A `name =` names the job folders: letters, digits, `_ . + -`
  only (`A_M0_m30`, not `A_M0_-30%`).
  Netlists of the
  same file name in other folders get their own work folder
  (`nlv_sim/invd1/`, `nlv_sim/invd1_<hash>/`).
* **diff and compare simulate too**: `analyze` stays one netlist per
  run; `diff A B` and `compare A B ...` simulate every netlist with the
  decks that include it (the jobs of all netlists run together, jobs
  already run by an earlier `analyze` come from the cache; a netlist
  without a deck is left out with a log line).  The simulation file is
  `--sim`, else the `[sim]` table of the comparison file, else that of
  the settings file (`-c` / `config =`); `--sim none`: Elmore only.  The
  Simulation tab gets a Netlist selector (at first the base) and the card
  *Netlists side by side*: the measured value of every netlist and its
  difference to the base, all R / all C +10 %, grouped bars and a table
  of the knobs of the view per netlist (measures matched by name, knobs
  by label; "% of the measured value" uses each netlist's own value).
  The What-if card uses the simulation of the dataset picked there.
  The Compare tab's delay sensitivity and What-if use the simulated
  measure too (see Compare tab).
  Output: `<name>_sim_*.csv` per netlist and `sim_compare.csv`.
* **Commands** run in the job folder with `shell` (`/bin/sh`; set
  `"/bin/csh"` for `source hspice.csh`): a relative path there is
  relative to the job folder, so write `{sim_dir}/hspice.csh` (the folder
  of the file with `[sim]`) or `{orig_dir}/...` (the deck's folder).
  `hspice invd1.sp` without `-o` writes `invd1.mt0` there: the default
  `mt0` of the deck `invd1.sp`.

* **Jobs**: one per (knob, factor, deck), plus the base.  Every job has
  its own folder under `work/<netlist>/`: the deck with its `.include`
  of the netlist pointed at the scaled copy (other relative `.inc` /
  `.lib` paths made absolute; or write `@NETLIST@` where the netlist
  goes), `run.sh` = the commands (placeholders `{deck}`, `{stem}`,
  `{dir}`, `{netlist}`, `{orig_dir}`, `{sim_dir}`), `wrap.sh` = run.sh
  plus a status file, `sim.log`, the `.mt0` and `result.json`.  The
  commands run in the job folder.
* **Runners**: `local` runs `jobs` at once and kills a job past
  `time_limit`; `lsf` submits `bsub -q queue -W time_limit -J nlv_...
  -o -e ... /bin/sh wrap.sh`, keeps at most `max_running` in the queue,
  polls `bjobs`; a job that exits (also by the run limit) or leaves no
  .mt0 is submitted again up to `retries` times.
* **Cache**: a job whose folder holds a result of the same inputs
  (netlist, deck, commands, factors) is not run again: run the same
  command again after a change and only the changed jobs run.
  `--sim-run submit` submits and writes the page with the results there
  (the next run collects the finished jobs and waits for the queued
  ones instead of submitting them again); `--sim-run none` uses only the
  results there; `--sim-run plan` writes the job folders and runs
  nothing.
* **Knobs**: `r_layers` = the R of one resistor class (layer or via
  layer), `c_pairs` = the C of one layer pair (unordered; GND, ?) - the
  **atomic** knobs; `groups` = the R and C of every merged layer and the
  C of every cap group of the settings (the What-if rules); `all` = all
  R, all C; `nets` = the R of one net and the C touching it.

**Slope** of a knob: the least squares line through the base of
(factor - 1, value), i.e. the derivative at factor 1; the page shows the
change for +10 % (0.1 x slope).  The Elmore side is the same derivative
of the Elmore delay of the measure's arcs (exact: T = sum sR sC M).

The page gets a **Delay model** switch in the header:

* **Elmore (no simulation)**: the page as without `--sim`
* **simulation vs Elmore**: the Simulation tab with the measured change
  next to the Elmore change for R by layer, Ctotal by layer, Ccoupling
  by coupling group, Cground by layer, C by layer pair, C by cap group
  (ground pairs too), every atomic
  knob, and the groups simulated as a whole (with the sum of their
  parts: how additive the knobs are); a scatter simulated vs Elmore;
  the What-if files simulated as a whole; the jobs.  The What-if tab
  shows the measures under its % inputs next to the Elmore prediction.
* **simulation only**: the Sensitivity tab and the Elmore parts of the
  What-if are hidden; sensitivities and predictions come from the
  simulations only.

**Device delay** (`device = true`, the default): one more job per deck
runs the netlist with every R set to `device_r` ohm (0.001) and every C
commented out, so the measured value is the delay of the devices alone
(the driver into the gate capacitance of the receivers, as in the device
models).  The header switch **minus device delay** makes the page use
*measured - device only*, the delay the parasitics add: in the
Simulation tab (values and "% of" the value, the measures table also
shows both), *Netlists side by side*, the What-if tab and the Compare
tab (elasticity = change for +10 % / 10 / that value, What-if).  The
changes (ps for +10 %, What-if changes) stay the same: subtracting a
constant does not change a difference, only what it is a share of.  So
a change of 0.05 % of the whole delay may be 0.3 % of the delay the
parasitics add.  What it is not: a pure RC number.  The parasitic part
still has the driver in it (driver resistance x wire C, the slope at the
receivers), so it is larger than the Elmore delay of the wire (compare
with `driver_res` set), and a stronger or weaker driver changes it; the
split is also not exact where the device delay itself depends on the
load (it is not one constant added to the wire delay).  `device =
false` leaves the job out.

**Groups made later in the page.** Every merged layer and cap group is a
union of atomic knobs, so its sensitivity is the weighted sum of theirs
(a pair between two layers counts half for each layer, the What-if
rule) and the page evaluates new groups at once, without a new
simulation.  This is first order: the interaction of the parts is left
out (the `groups` knobs simulate the groups of the settings as a whole
and show the difference).  A What-if is predicted from the simulated
points of every atomic knob at its factor (linear in the factor between
the points, straight on past them) added up.  New simulations are needed
for knobs finer than a layer or a layer pair (one net on one layer, a
region), for large changes where the parts interact or the delay is not
linear (simulate the What-if file as a whole: `verify = [...]`), and for
another netlist.

### Net pairs: on which net does the coupling act?

A `[[pair]]` makes knobs for the capacitors between two nets (or two
sets of nets), optionally only between two layers:

```toml
[[pair]]
name = "I-ZN gate"               # optional
nets = ["I", "ZN"]               # A and B: regex, full match, any case
layers = ["poly", "nsd|psd"]     # optional: the layer on A, on B
sides = true                     # default: also the two side knobs

[[measure]]                      # one end to end measure is enough
name = "tpd_i_zn"
arcs = ["I:in:XMP0:g", "ZN:rise:XMN3:g"]   # the stages of the path
```

Three knobs per pair:

* **pair**: the capacitors between A and B scaled (both nets see the
  change; with the Miller effect of the switching nets);
* **only A**: the same change of C as a capacitor to ground on the
  A node of every capacitor of the pair (`Cnlv<idx>_<n> node 0 dC`
  lines after the capacitor in the scaled netlist; SPF `*|NET` totals
  follow), B unchanged;
* **only B**: the same on B.

The side knobs only add C (a capacitor to ground has to be positive):
they run at 1 + |f - 1| for every factor f, the slope is the same.  With
one measure from the input port to the output port (no stages), "only
A" and "only B" say which net the change acts on, and **pair - (only A
+ only B)** is what the coupling does beyond a capacitor to ground on
each side (the Miller effect when the two nets switch against each
other; about 0 when one is quiet).  The Elmore side splits the change of
the measure by arc (stage): a pair capacitor counts on the arc of its
net with the Miller weight of the settings (`miller_factor`), a side
only on its own net without it.  `sides = false` gives only the pair
knob (needed when A and B share nets).  Jobs: 3 knobs x factors x decks
per pair.  The page shows the **Net pairs** card in the Simulation tab
and `sim_pairs.csv`; `synth --kind sim` writes `sim_pair.toml` and
`tb_path.sp` as an example (`--sim sim_pair.toml`).

`netlist_viewer fakesim DECK` is the stand-in simulator of the demo and
the tests: `.meas tran NAME fakesim net=ZN arc=rise [sink=XMN3:g]
[rdrv=300] [t0=8p] [mf=1]` gives t0 + the 50 % time of the step
response of the net's RC network driven through rdrv;
`path=I:in:XMP0:g,ZN:rise:XMN3:g` instead of net / arc / sink adds up
the stages (one t0); `mf=2` counts the coupling to other signal nets
twice (a Miller stand-in).  `.option fakesim_fail_once` and `.option
fakesim_sleep=N` are for the retry and time limit.  It is not a circuit
simulator.

## Data check

Every run checks the inputs and reports OK / CHECK / FAIL in the Summary
page, in summary.txt and on the terminal: nodes with coordinates and a
layer, resistors without a layer class or between two layers without a
via layer, resistors joining two nets, non-positive values, capacitors
without a layer, coupling capacitors whose other end has no position,
nets without driver / sink, open sinks, power nets without port, netlist
layers missing in the stack, structure size against the netlist (a wrong
x/y unit is reported with the struct_xy_scale that would match), netlist
nodes inside the structure, nodes at the same point, structure shape
tags and structure nets
found in the netlist, wire length (per layer) and vias on a structure
shape, and coupling mapped to faces.  The page embeds the
`view_nets` slowest nets (or `--view-net`) plus `view_aggressors`
aggressor nets of each; `max_view_caps` limits the coupling capacitors
per net.

## Drivers and sinks (same rules as netlist_cmp rc)

| net | arcs | drivers | sinks |
|---|---|---|---|
| with P/N diffusion pins | `rise` / `fall` | P / N drain+source pins (held together) | gate pins, other device pins, ports |
| input (port, gates only) | `in` | the port | gate pins, other device pins |
| power (`power_nets`) | `power` | port | every device pin (Reff, IR map) |

## The math

With the drivers at 0, G the conductance matrix of the other nodes and c
their capacitances (coupling to signal nets times `miller_factor`):

```
G v = c          v_k = Elmore delay at sink k
G u = e_k        u_j = R_kj, transfer resistance between sink k and node j
i_e(k) = (u_a - u_b) / R_e     current in resistor e for 1 A into sink k
i_e(C) = (v_a - v_b) / R_e     capacitor charging current in e

T_k  = sum_e R_e i_e(k) i_e(C)     delay contribution of each resistor
     = sum_j c_j R_kj              delay contribution of each capacitor
dT_k/dR_e = i_e(k) i_e(C)          dT_k/dc_j = R_kj
Reff_k = u_k = sum_e R_e i_e(k)^2  dReff_k/dR_e = i_e(k)^2
D2M_k = ln2 * m1^2 / sqrt(m2),  G m2 = c * v
```

Both splits are exact on meshes (loops of via arrays and parallel straps)
and reduce to `sum R_i * C_downstream` on trees.  Each sink costs one
sparse solve.  In a mesh a few resistors can have a small negative
contribution (circulating current); they are shown grey.

Process ranking: the elasticity of the delay to all resistors of a class is
`E_R = sum_class R_e i_e(k) i_e(C) / T`, to the capacitors of a layer
`E_C = sum c_j R_kj / T` (a capacitor between two layers half to each, a
merged layer as one layer, a cap group with its capacitors whole); the
delay change at +sigma is `E * sigma` (linear, first order).  The R
elasticities of all layers add up to 1, the C elasticities too; a cap
group overlaps the layers, so do not add groups and layers.  For
resistance the change is also recomputed exactly (`process_exact`, the
12 largest R knobs).  Sigmas: `process_sigma_r`, `process_sigma_c`, per
layer, merged layer or cap group in `process_sigma`.

The Help tab (and `docs/elmore.txt`) adds a worked example and the
built-in assumptions: ideal drivers tied together, shorts merged, open
sinks left out, the Miller factor in the delay only (not in Ctot and the
capacitance charts), capacitors inside the net left out, ground layers,
per-element data only for the slowest `max_sinks` sinks.

Necks: resistance per length of each wire against the median of its layer
over the signal nets (`neck_factor`), via resistance against the median of
its class, and vias carrying `single_via_share` of the sink current; only
reported when the element holds `neck_min_share` of the delay or Reff.
With a structure file the drawn width of each wire and an estimated sheet
resistance per layer (R * W / L) are reported too.

Version diff: B - A of every matched arc (net, transition, sink) is split
by resistor class, by capacitance category and by region tile; every split
adds up to the difference.  It is an accounting of where the delay sits in
A and in B, not a causal attribution.

## Reading the results

* **Where the delay builds up** (resistor classes): a dominant metal class
  -> widen / strap / move to a thicker layer; a dominant via class -> more
  cuts.  Click the 3D elements to see dT/dR of each one.
* **Which capacitance costs delay**: capacitance far from the driver costs
  much more than capacitance near it.  Aggressor nets with a large delay
  cost are spacing or shielding targets (signal coupling counts up to
  twice with opposite switching: see Miller swing in the portfolio).
* **Neck / single-via candidates**: narrow wire pieces and single cuts on
  the main current path.
* **Process sensitivity**: which layer's resistance or capacitance
  variation moves this delay most.
* **Portfolio**: all nets by delay, coupling delay share, effective number
  of layers / aggressors, loops, vias on the main path.

## Outputs

| file | content |
|---|---|
| `index.html` | 3D view, net report, portfolio, version diff, compare, summary |
| `summary.txt` | the main tables as text |
| `run.toml` | the run: input files (absolute paths), options, changed settings; `netlist_viewer run OUT/run.toml` repeats it |
| `layers_debug.txt` | netlist layers with their z source, z map rules, ground layers, structure layer ids (plotLayer / capLayer) and warnings |
| `arcs.csv` | every sink: Elmore, D2M, Reff, load term, Ctot |
| `delay_by_class.csv` | delay and Reff split by resistor class (worst sink) |
| `cap_matrix.csv` | capacitance and its delay cost by own / other layer |
| `aggressors.csv` | coupling per neighbour net and its delay cost |
| `top_elements.csv` | the 50 largest resistor contributions per arc |
| `necks.csv` | neck / single-via candidates |
| `process.csv` | per layer, merged layer and cap group: elasticities and delay change at +sigma |
| `complexity.csv` | complexity and coupling metrics per net |
| `power_pins.csv` | power nets: Reff and IR drop per device pin |
| `diff_*.csv` | version diff: arcs, splits, net capacitances |
| `compare_tables.csv` | compare: every index, base / other / difference / relative difference (all nets) |
| `compare_nets.csv` | compare: every net, delay, Reff, C and length per netlist and relative to the base |
| `compare_attribution.csv` | compare: per net and netlist, the delay change by Ccoupling of coupling group, Cground of layer and R of layer (column `what`) |
| `<name>_*.csv` | compare: the tables above for every netlist |
| `sim_measures.csv` | --sim: per measure the measured value, device only, measured - device and the Elmore delay of the arcs |
| `sim_knobs.csv` | --sim: per measure and knob the simulated and Elmore slope, the change for +10 %, their ratio and the measured values |
| `sim_pairs.csv` | --sim: net pairs: per measure the change for +10 % of the pair, only A, only B, their sum and pair - sum (simulated, Elmore, Elmore by arc) |
| `sim_verify.csv` | --sim: the What-if files simulated as a whole: measured change, sum of the simulated parts, Elmore |
| `sim_jobs.csv` | --sim: jobs per state and the failed ones with their error |
| `<name>_sim_*.csv` | diff / compare with simulations: the tables above for every simulated netlist |
| `sim_compare.csv` | diff / compare with simulations: per measure and knob the change for +10 % of every netlist (simulated, Elmore; the `(measured)` rows: the measured value and the Elmore delay of the arcs; `(device only)` and `(measured - device)`) and the difference to the base |

Units: R ohm, C fF, delay ps, coordinates um.

## Performance

Measured on the synthetic generator (`synth --loads 1500 --seg 0.05`):
479k nodes, 479k R, 1.0M C, 1506 nets, one net with 3000 sinks: parse 10
s, analysis 20 s, total 40 s, HTML 9 MB.  The 3D view merges straight
series chains into one segment (`view_merge`), keeps branch points and
pins as nodes and embeds at most `max_view_elems` segments per net; use
`--view-net`, `--bbox`, `--layers` and `--min-share` to look at a part of
a big design.

## Tests

```
python -m unittest discover -s tests
```

The tests set `NETLIST_VIEWER_CONFIG=none`: they use the built-in
defaults, whatever `config/config.toml` holds.  `tests/test_calc.py`
checks the numbers: hand-computed nets (the Help example, a mesh, the
Miller factor, power / self / ground-layer capacitors, shorts, the load
term), the rules of merged layers and cap groups against an independent
version, the What-if prediction against a full recomputation, the
elasticities against finite differences, and that `docs/elmore.txt`
matches the Help tab (after a change of the Help tab:
`python -m netlist_viewer.helpdoc`).  `tests/test_compare.py` checks the
comparison: identical netlists give no difference, a uniformly scaled copy
gives an exact attribution with the scale factors as ratios, the synthetic
version and process sets (renamed nodes, layer_map, merged layers, net_map)
and the comparison file errors.  `tests/test_runfile.py` checks the run
files (written, read back, rerun with the same results), the .pos / .cap
files found next to a netlist and a comparison with a structure file per
netlist.  `tests/test_sim.py` checks the simulations with fakesim: the
simulation file, .mt0 files, deck rewriting, the local runner (retry,
time limit, cache), an LSF runner against a stand-in bsub / bjobs / bkill
(submit, collect, adopt queued jobs, run limit), Elmore of all R = all C
= T, groups = the sum of their parts, and the Simulation tab and the
What-if card in a browser (skipped without node and playwright).
`tests/test_page.py` (also skipped without node and playwright) checks
the page in a browser: the What-if factor of every layer pair against
`groups.py` (the scale command), the Compare scope "chosen nets to chosen
nets" and the power nets switches against the records, the input nets
sink by sink, and the 3D panel, legend and rendering speed.

## Licenses of embedded libraries

three.js (MIT) and plotly.js (MIT), see `netlist_viewer/assets/LICENSE.*`.
The JavaScript files of the page are stored as `.txt`
(`netlist_viewer/assets/*_js.txt`) so that the package can be sent by
mail: Gmail refuses `.js` files, also inside `.tar.gz` archives.
