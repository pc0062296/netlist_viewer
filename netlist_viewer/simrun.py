"""Simulations of a netlist with scaled R and C: the change of measured
values (.mt0 of the simulator) next to the Elmore prediction.

The simulation file (TOML, paths relative to it):

    runner = "lsf"                 # or "local"
    queue = "short"                # bsub -q
    time_limit = 10                # minutes per job (bsub -W; local: kill)
    retries = 2                    # a failed job is run again this often
    max_running = 200              # LSF jobs in the queue at once
    jobs = 4                       # local: jobs at once
    bsub_options = ""              # more bsub options, e.g. "-R ..."
    shell = "/bin/sh"              # runs the commands of a deck
    work = "nlv_sim"               # job folders (one sub folder per netlist)
    factors = [0.9, 1.1]           # every knob is simulated at these
    knobs = ["r_layers", "c_pairs", "groups", "all"]
    nets = []                      # per net R and C knobs (regex)
    c_min_share = 0.0              # skip layer pairs with a smaller share
    verify = []                    # what-if files (YAML) simulated as is
    keep_netlists = false          # keep the scaled netlist copies

    [[deck]]
    file = "tb_rise.sp"            # includes the netlist (.include)
    commands = '''
    hspice -i tb_rise.sp -o tb_rise
    '''
    mt0 = "tb_rise.mt0"            # default: <deck name>.mt0
    measures = ["tpd_rise", "tr_out"]

    [[measure]]                    # optional: the Elmore arcs of a value
    name = "tpd_rise"
    arcs = ["ZN:rise"]             # NET:ARC[:SINK], ARC rise / fall / in /
    unit = "ps"                    # slowest; several are added up

    [[pair]]                       # optional: the coupling of two nets
    name = "ZN-I gate"             # (default: the net patterns)
    nets = ["I", "ZN"]             # net A, net B (regular expressions)
    layers = ["poly", "nsd|psd"]   # optional: layer on A's end, on B's
    sides = true                   # also each side alone (to ground)

Knobs (scaled one at a time, every one at every factor):

    r_layers   R of one resistor class (layer or via layer)
    c_pairs    C of one layer pair (unordered; GND: to ground, ?: unknown)
    groups     R and C of every merged layer, C of every cap group (the
               What-if rules), from the settings
    all        all R, all C
    nets       R of one net, C touching one net (the nets given in nets)

Net pairs ([[pair]], always simulated): the capacitors between the nets
of A and the nets of B (layers: the layer of the end on A, the layer of
the end on B; a layer matches by its name or its merged name):

    pair       those capacitors scaled (both nets see the change)
    pair A     only net A sees it: (f - 1) C to ground at the A end
    pair B     only net B sees it: (f - 1) C to ground at the B end

The sides add capacitance only (factors 1 + |f - 1|).  With one measure
over both nets (input port to output port), the sides tell which net's
part of the coupling the change comes from, and pair - (A + B) is what
the coupling does beyond two capacitors to ground (the Miller effect:
both ends move).  The Elmore side is split by the arcs of the measure.

r_layers and c_pairs are the atomic knobs: merged layers and cap groups
are unions of them, so the page adds their results for any grouping
(first order: the interaction of the parts is left out; the groups knob
set simulates the groups of the settings directly to check that).

Every job runs in its own folder: the deck copied with its .include of
the netlist pointed at the scaled copy (other relative .include / .lib
paths made absolute), run.sh = the commands, wrap.sh = run.sh plus a
status file.  A job whose folder holds the result of the same inputs is
not run again.
"""

import hashlib
import io
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from collections import OrderedDict

import numpy as np

from . import scale as scale_mod
from . import tomlmini
from .groups import GND, UNKNOWN, Grouping, name_rx


class SimError(Exception):
    pass


SPEC_KEYS = ("runner", "work", "jobs", "queue", "time_limit", "retries",
             "max_running", "poll", "bsub", "bjobs", "bkill",
             "bsub_options",
             "shell", "factors", "knobs", "nets", "c_min_share", "verify",
             "keep_netlists", "max_wait", "job_name", "deck", "measure",
             "pair", "device", "device_r")
DECK_KEYS = ("name", "file", "commands", "mt0", "measures")
MEASURE_KEYS = ("name", "arcs", "unit")
PAIR_KEYS = ("name", "nets", "layers", "sides")
PAIR_KINDS = ("pc", "pa", "pb")
KNOB_SETS = ("r_layers", "c_pairs", "groups", "all", "nets")
TIME_UNITS = {"ps": 1e12, "ns": 1e9, "fs": 1e15, "s": 1.0, "us": 1e6}
OTHER_UNITS = {"": 1.0, "ff": 1e15, "pf": 1e12, "ua": 1e6, "ma": 1e3,
               "uw": 1e6, "mw": 1e3, "mv": 1e3, "v": 1.0, "a": 1.0}
DEFAULTS = {
    "runner": "local", "work": "nlv_sim", "jobs": 4, "queue": "",
    "time_limit": 10, "retries": 2, "max_running": 200, "poll": 15,
    "bsub": "bsub", "bjobs": "bjobs", "bkill": "bkill", "bsub_options": "",
    "shell": "/bin/sh", "factors": [0.9, 1.1],
    "knobs": ["r_layers", "c_pairs", "groups", "all"], "nets": [],
    "c_min_share": 0.0, "verify": [], "keep_netlists": False,
    "max_wait": 24.0, "job_name": "nlv", "device": True, "device_r": 0.001,
}
# the [sim] table of a settings file: every key with its default
TEMPLATE = """\
# ======================================================================
# Simulations with scaled R / C.  analyze -c THIS_FILE runs them (--sim
# none: not; --sim-run plan: write the job folders only).  Every key =
# value line after [sim] belongs to it, so [sim] comes after the
# settings and tables.  Paths are relative to this file.
# ======================================================================
[sim]
# local: jobs on this machine; lsf: bsub
# runner = "local"
# local: jobs at once
# jobs = 4
# lsf: bsub -q (empty: the default queue)
# queue = ""
# minutes per job (lsf: bsub -W; local: the job is killed)
# time_limit = 10
# a failed job (exit, no .mt0, time limit) is run again this often
# retries = 2
# lsf: jobs in the queue at once
# max_running = 200
# lsf: seconds between two bjobs
# poll = 15
# hours to wait for all jobs
# max_wait = 24.0
# lsf: the commands (a full path if they are not on PATH)
# bsub = "bsub"
# bjobs = "bjobs"
# bkill = "bkill"
# lsf: more bsub options, e.g. "-R rusage[mem=2000]"
# bsub_options = ""
# lsf: job name prefix (bsub -J)
# job_name = "nlv"
# runs the commands of a deck (run.sh): "/bin/csh" for "source x.csh"
# shell = "/bin/sh"
# job folders: work/<netlist>/<knob>/<deck>/
# work = "nlv_sim"
# every knob is simulated at these factors (> 0, not 1)
# factors = [0.9, 1.1]
# r_layers: R of one layer; c_pairs: C of one layer pair; groups: the
# merged layers and cap groups of the settings; all: all R, all C; nets
# knobs = ["r_layers", "c_pairs", "groups", "all"]
# R and C of single nets (regular expressions; adds "nets" to knobs)
# nets = []
# c_pairs: skip layer pairs with a smaller share of the total C
# c_min_share = 0.0
# what-if files (exported by the page) simulated as a whole
# verify = []
# keep the scaled netlist copies after the jobs
# keep_netlists = false
# one more job per deck: every R set to device_r ohm and every C
# commented out, the delay of the devices alone; the page can show the
# measured values without it (the delay the parasitics add)
# device = true
# device_r = 0.001

# One [[sim.deck]] per simulation file (rise, fall ...).  The deck has a
# .include of the netlist (it is pointed at the scaled copy; other
# relative .include / .lib paths are made absolute), or @NETLIST@ where
# any netlist goes.  With several netlists the decks of a netlist are the
# ones that include it.  The commands run in the job folder with a copy
# of the deck of the same file name; {orig_dir}: the deck's own folder,
# {sim_dir}: the folder of this file, {deck}: the deck's file name,
# {stem}: without extension, {dir}: job folder, {netlist}: the scaled
# netlist.
# [[sim.deck]]
# name = ""                    # default: the file name w/o extension
# file = "tb_rise.sp"
# commands = '''
# hspice tb_rise.sp
# '''
# mt0 = ""                     # default: <file name w/o extension>.mt0
# measures = ["tpd_rise"]      # names in the .mt0 (any case)

# Optional, one per measure: the Elmore arcs it is compared with.
# NET:ARC[:SINK]; ARC: rise (P pull-up), fall (N pull-down), in (input
# net: port to gates), slowest; SINK: a pin (XMP0:g), port:NAME, pmos /
# nmos (the slowest P / N gate pin); several arcs are added up.  A
# measure in two decks is called <deck name>:<measure>.
# [[sim.measure]]
# name = "tpd_rise"
# arcs = []
# unit = "ps"                  # ps ns fs s us; ff pf ua ma uw mw mv v a

# Optional: the coupling between two nets (pair, only A, only B knobs).
# [[sim.pair]]
# name = ""                    # default: "A <-> B"
# nets = ["I", "ZN"]           # regular expressions
# layers = []                  # optional: [layer on A, layer on B]
# sides = true
"""

EXAMPLE_HEAD = """\
# netlist_viewer: the settings and the simulations in one file (example,
# docs/sim_two_netlists.toml; analyze -c THIS_FILE)
#
# Two netlists of the cell invd1, A and B, each with two decks:
#   rise: ZN rises (I falls): I port -> P gates, P drains -> ZN port
#   fall: ZN falls (I rises): I port -> N gates, N drains -> ZN port
# one measure per deck from the I port to the ZN port (no stages).  A
# deck runs with
#   source hspice.csh
#   hspice invd1.sp                 -> invd1.mt0
#
# Folders (paths in this file are relative to it):
#   invd1.toml            this file
#   hspice.csh
#   A/invd1.spf           netlist A (or invd1.sp + invd1.pos); the
#   A/invd1.cap           structure (optional) is found next to it
#   A/rise/invd1.sp       deck of A: .include '../invd1.spf'
#   A/fall/invd1.sp
#   B/invd1.spf   B/rise/invd1.sp   B/fall/invd1.sp
#
# Run, one analyze per netlist (each takes the decks that include it):
#   netlist_viewer analyze A/invd1.spf -c invd1.toml -o out_A
#   netlist_viewer analyze B/invd1.spf -c invd1.toml -o out_B
# the jobs only written, nothing run (look at a job folder first):
#   netlist_viewer analyze A/invd1.spf -c invd1.toml --sim-run plan -o out_A
# Elmore only (the [sim] table not run):
#   netlist_viewer analyze A/invd1.spf -c invd1.toml --sim none -o out_A
# A against B, each simulated with its own decks, side by side (the jobs
# of both run together; jobs of an earlier analyze come from the cache):
#   netlist_viewer compare A/invd1.spf B/invd1.spf -c invd1.toml --name A,B
#   netlist_viewer diff A/invd1.spf B/invd1.spf -c invd1.toml
#
# Every setting is at its built-in default and commented out (# key =
# default): remove the # to change one.  netlist_viewer config --template
# FILE writes such a file (with the [sim] keys, no decks).
"""
EXAMPLE_SIM = """\
# ======================================================================
# Simulations: analyze -c invd1.toml runs them.  Every key = value line
# after [sim] belongs to it, so [sim] comes after the settings and the
# tables.  Keys not given: commented out with their default.
# ======================================================================
[sim]
# lsf: bsub (local: jobs on this machine)
runner = "lsf"
# local: jobs at once
# jobs = 4
# lsf: bsub -q (empty: the default queue)
# queue = ""
# minutes per job (lsf: bsub -W; local: the job is killed)
# time_limit = 10
# a failed job (exit, no .mt0, time limit) is run again this often
# retries = 2
# lsf: jobs in the queue at once
# max_running = 200
# lsf: seconds between two bjobs
# poll = 15
# hours to wait for all jobs
# max_wait = 24.0
# lsf: the commands (a full path if they are not on PATH)
# bsub = "bsub"
# bjobs = "bjobs"
# bkill = "bkill"
# lsf: more bsub options, e.g. "-R rusage[mem=2000]"
# bsub_options = ""
# lsf: job name prefix (bsub -J)
# job_name = "nlv"
# the commands are csh (source hspice.csh): run them with csh
shell = "/bin/csh"
# job folders: nlv_sim/<netlist>/<knob>/<deck>/ (B: nlv_sim/invd1_<hash>/,
# the same netlist name in another folder)
# work = "nlv_sim"
# every knob is simulated at these factors (> 0, not 1): the slope at 1
# factors = [0.9, 1.1]
# r_layers: R of one layer; c_pairs: C of one layer pair (coupling and
# ground); groups: the merged layers and cap groups of the settings; all:
# all R, all C.  Jobs: (1 + knobs x factors) x 2 decks per netlist
# knobs = ["r_layers", "c_pairs", "groups", "all"]
# R and C of single nets (regular expressions), e.g. ["I", "ZN"]
# nets = []
# c_pairs: skip layer pairs with a smaller share of the total C (fewer
# jobs), e.g. 0.01
# c_min_share = 0.0
# what-if files (exported by the page) simulated as a whole
# verify = []
# keep the scaled netlist copies after the jobs
# keep_netlists = false
# the delay of the devices alone: one more job per deck with every R
# set to device_r ohm and every C commented out; the page can leave it
# out of the measured values (the delay the parasitics add)
# device = true
# device_r = 0.001

# The decks.  A deck is for the netlist it includes (.include
# '../invd1.spf' in A/rise/invd1.sp: netlist A), so analyze A runs the
# decks of A only.  The job folder gets a copy of the deck with the
# .include pointed at the scaled netlist; the commands run there with
# the shell above.  Relative paths in the commands are relative to the
# job folder: {sim_dir} is the folder of this file, {orig_dir} the
# deck's own folder.  Both decks are called invd1.sp: name = gives each
# its own job folder.  Both measure tpd: the measures are rise:tpd and
# fall:tpd (deck name:measure; other names in the two decks, e.g.
# tpd_rise and tpd_fall, keep their own names).
[[sim.deck]]
name = "rise"
file = "A/rise/invd1.sp"
commands = '''
source {sim_dir}/hspice.csh
hspice invd1.sp
'''
# mt0 = "invd1.mt0"            # default: <deck file name>.mt0
measures = ["tpd"]

[[sim.deck]]
name = "fall"
file = "A/fall/invd1.sp"
commands = '''
source {sim_dir}/hspice.csh
hspice invd1.sp
'''
measures = ["tpd"]

[[sim.deck]]
name = "rise"
file = "B/rise/invd1.sp"
commands = '''
source {sim_dir}/hspice.csh
hspice invd1.sp
'''
measures = ["tpd"]

[[sim.deck]]
name = "fall"
file = "B/fall/invd1.sp"
commands = '''
source {sim_dir}/hspice.csh
hspice invd1.sp
'''
measures = ["tpd"]

# The Elmore arcs of a measure (the page compares the change of the
# measure with the change of their Elmore delay): NET:ARC[:SINK], ARC
# rise (P pull-up), fall (N pull-down), in (input net: port to gates);
# SINK a pin (XMP0:g), port:NAME, pmos / nmos (the slowest P / N gate
# pin).  Several arcs are added up: here the I net and the ZN net.
[[sim.measure]]
name = "rise:tpd"
arcs = ["I:in:pmos", "ZN:rise:port:ZN"]
# ps ns fs s us (the .mt0 is in s); ff pf ua ma uw mw mv v a
# unit = "ps"

[[sim.measure]]
name = "fall:tpd"
arcs = ["I:in:nmos", "ZN:fall:port:ZN"]

# Optional: which net a coupling change acts on (pair, only I, only ZN;
# 3 knobs x factors x decks more jobs)
# [[sim.pair]]
# name = "I-ZN"                # default: "A <-> B"
# nets = ["I", "ZN"]           # regular expressions
# layers = []                  # e.g. ["poly", "nsd|psd"]: on I, on ZN
# sides = true
"""


def example_two_netlists():
    """docs/sim_two_netlists.toml: every setting commented out at its
    default, then [sim] for two netlists with rise / fall decks."""
    from . import config
    return (EXAMPLE_HEAD + "\n" + config.toml_text(
        commented=True, header=False).strip("\n") + "\n\n\n" +
        EXAMPLE_SIM)


LSF_ALIVE = ("PEND", "RUN", "PSUSP", "USUSP", "SSUSP", "WAIT", "PROV")
MARK = ".nlv_job"


def _log_default(msg):
    import sys
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


# ------------------------------------------------------------- the file
def read_spec(path, netlist=None, log=None):
    """The simulation file as a dict (absolute paths): its [sim] table
    when it has one (a settings file with the simulations in it), else
    the whole file.  netlist: the decks of that netlist only
    (select_decks)."""
    try:
        with io.open(path, "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
    except (IOError, OSError) as e:
        raise SimError("%s: %s" % (path, e))
    try:
        d = tomlmini.loads(text, source=path)
    except tomlmini.TomlError as e:
        raise SimError(str(e))
    if isinstance(d.get("sim"), dict):
        d = d["sim"]                     # the other keys are settings
    elif d and not any(k in SPEC_KEYS for k in d):
        raise SimError("%s: no [sim] table (and no simulation keys: "
                       "runner, [[deck]] ...)" % path)
    bad = [k for k in d if k not in SPEC_KEYS]
    if bad:
        raise SimError("%s: unknown key%s %s (known: %s)" % (
            path, "s" if len(bad) > 1 else "", ", ".join(bad),
            ", ".join(SPEC_KEYS)))
    base = os.path.dirname(os.path.abspath(path))

    def ap(p):
        p = os.path.expanduser(os.path.expandvars(str(p)))
        return p if os.path.isabs(p) else os.path.normpath(
            os.path.join(base, p))
    spec = dict(DEFAULTS)
    spec.update(d)
    spec["path"] = os.path.abspath(path)
    if spec["runner"] not in ("local", "lsf"):
        raise SimError("%s: runner is 'local' or 'lsf', got %r" % (
            path, spec["runner"]))
    try:
        for k in ("jobs", "retries", "max_running"):
            spec[k] = int(spec[k])
        for k in ("time_limit", "poll", "max_wait", "c_min_share",
                  "device_r"):
            spec[k] = float(spec[k])
        spec["factors"] = sorted(set(float(f) for f in spec["factors"]))
    except (TypeError, ValueError) as e:
        raise SimError("%s: %s" % (path, e))
    if not isinstance(spec["device"], bool):
        raise SimError("%s: device = true or false" % path)
    if not spec["device_r"] > 0:
        raise SimError("%s: device_r must be > 0 (ohm), e.g. 0.001" % path)
    if not spec["factors"] or any(f <= 0 or f == 1.0
                                  for f in spec["factors"]):
        raise SimError("%s: factors must be > 0 and not 1, e.g. [0.9, 1.1]"
                       % path)
    knobs = _as_list(spec["knobs"])
    for k in knobs:
        if k not in KNOB_SETS:
            raise SimError("%s: knobs: %r is not one of %s" % (
                path, k, ", ".join(KNOB_SETS)))
    spec["knobs"] = knobs
    spec["nets"] = _as_list(spec["nets"])
    if spec["nets"] and "nets" not in knobs:
        spec["knobs"].append("nets")
    for p in spec["nets"]:
        try:
            name_rx(p)
        except Exception as e:
            raise SimError("%s: nets: %s" % (path, e))
    spec["work"] = ap(spec["work"])
    spec["verify"] = [ap(p) for p in _as_list(spec["verify"])]
    for p in spec["verify"]:
        if not os.path.isfile(p):
            raise SimError("%s: verify: no such file %s" % (path, p))
    spec["bsub_options"] = str(spec["bsub_options"] or "")
    decks = spec.get("deck") or []
    if not isinstance(decks, list) or not decks:
        raise SimError("%s: no [[deck]] (simulation file, commands, "
                       "measures)" % path)
    out = []
    for i, dk in enumerate(decks):
        where = "%s: deck %d" % (path, i + 1)
        if not isinstance(dk, dict):
            raise SimError(where + ": a [[deck]] table")
        badk = [k for k in dk if k not in DECK_KEYS]
        if badk:
            raise SimError("%s: unknown key %s (known: %s)" % (
                where, ", ".join(badk), ", ".join(DECK_KEYS)))
        if not dk.get("file"):
            raise SimError(where + ": file = the simulation file")
        f = ap(dk["file"])
        if not os.path.isfile(f):
            raise SimError("%s: no such file %s" % (where, f))
        cmds = dk.get("commands")
        if isinstance(cmds, list):
            cmds = "\n".join(str(c) for c in cmds)
        if not cmds or not str(cmds).strip():
            raise SimError(where + ": commands = the simulation commands")
        ms = _as_list(dk.get("measures"))
        if not ms:
            raise SimError(where + ": measures = [names in the .mt0 file]")
        low = [m.lower() for m in ms]
        if len(set(low)) != len(low):
            raise SimError(where + ": a measure is listed twice")
        nm = str(dk.get("name") or "").strip()
        if nm and _SAFE.sub("_", nm) != nm:
            raise SimError("%s: name %r: letters, digits, _ . + - only (it "
                           "names the job folders)" % (where, nm))
        out.append({"file": f, "name": nm, "commands": str(cmds),
                    "mt0": str(dk.get("mt0") or ""), "measures": ms})
    spec["deck_all"] = out
    tabs = []
    for i, me in enumerate(spec.get("measure") or []):
        where = "%s: measure %d" % (path, i + 1)
        if not isinstance(me, dict) or not me.get("name"):
            raise SimError(where + ": name = a measure of a deck")
        badk = [k for k in me if k not in MEASURE_KEYS]
        if badk:
            raise SimError("%s: unknown key %s (known: %s)" % (
                where, ", ".join(badk), ", ".join(MEASURE_KEYS)))
        u = None
        if me.get("unit") is not None:
            u = str(me["unit"]).lower()
            if u not in TIME_UNITS and u not in OTHER_UNITS:
                raise SimError("%s: unit %r (known: %s)" % (
                    where, me["unit"], ", ".join(
                        sorted(TIME_UNITS) + sorted(OTHER_UNITS))))
        arcs = _as_list(me.get("arcs"))
        for a in arcs:
            try:
                parse_arc(a)
            except SimError as e:
                raise SimError("%s: %s" % (where, e))
        tabs.append({"name": str(me["name"]), "arcs": arcs, "unit": u,
                     "where": where})
    spec["measure_tables"] = tabs
    spec["pairs"] = _read_pairs(spec.get("pair") or [], path)
    spec.pop("deck", None)
    spec.pop("measure", None)
    spec.pop("pair", None)
    select_decks(spec, netlist, log)
    return spec


def top_keys(path):
    """The top level keys of a TOML file (empty when it is not TOML)."""
    try:
        with io.open(path, "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
        return set(tomlmini.loads(text, source=path))
    except (IOError, OSError, tomlmini.TomlError):
        return set()


def deck_includes(path, netlist):
    """The deck includes the netlist (.include of it, or @NETLIST@)."""
    with io.open(path, "r", errors="replace") as fh:
        text = fh.read()
    return rewrite_deck(text, os.path.dirname(path), netlist,
                        "@NETLIST@")[1]


def select_decks(spec, netlist=None, log=None):
    """spec["decks"] and spec["measures"] for one netlist: the decks that
    include it (.include, or @NETLIST@), all of them without a netlist.
    A deck is named by name =, else its file name without the extension,
    else (two of the same file name) <folder>_<file name>.  A measure in
    two decks is <deck name>:<measure>."""
    path = spec["path"]
    alld = spec["deck_all"]
    use = list(alld)
    if netlist is not None:
        use = [dk for dk in alld if deck_includes(dk["file"], netlist)]
        if not use:
            raise SimError(
                "%s: no deck includes the netlist %s (a .include of it, or "
                "@NETLIST@ where any netlist goes): %s" % (
                    path, netlist, ", ".join(dk["file"] for dk in alld)))
        skip = len(alld) - len(use)
        if skip and log:
            log("sim: %d of %d decks are for other netlists (they include "
                "another): %s" % (skip, len(alld), ", ".join(
                    dk["file"] for dk in alld if dk not in use)))
    stems = [os.path.splitext(os.path.basename(dk["file"]))[0]
             for dk in use]
    decks = []
    for dk, st in zip(use, stems):
        nm = dk["name"]
        if not nm:
            nm = st
            if stems.count(st) > 1:
                nm = "%s_%s" % (os.path.basename(os.path.dirname(
                    dk["file"])), st)
            nm = _SAFE.sub("_", nm)
        decks.append({"file": dk["file"], "name": nm, "stem": st,
                      "base": os.path.basename(dk["file"]),
                      "commands": dk["commands"],
                      "mt0": dk["mt0"] or st + ".mt0",
                      "measures": list(dk["measures"])})
    low = [d["name"].lower() for d in decks]
    for d in decks:
        if low.count(d["name"].lower()) > 1:
            raise SimError("%s: two decks named %s: give each [[deck]] its "
                           "own name = (it names the job folders)" % (
                               path, d["name"]))
    where = {}
    for d in decks:
        for m in d["measures"]:
            where.setdefault(m.lower(), []).append(d["name"])
    meas = OrderedDict()
    for d in decks:
        d["labels"] = []
        for m in d["measures"]:
            lab = m if len(where[m.lower()]) == 1 else "%s:%s" % (
                d["name"], m)
            d["labels"].append(lab)
            meas[lab.lower()] = {"name": lab, "deck": d["name"], "arcs": [],
                                 "unit": "ps"}
    plain = set(m.lower() for dk in alld for m in dk["measures"])
    for me in spec["measure_tables"]:
        k = me["name"].lower()
        if k not in meas and ":" in k:
            # <deck>:<measure> of a deck of this netlist whose measure is
            # in no other deck here: the plain name
            dn, mn = k.split(":", 1)
            for d in decks:
                if d["name"].lower() == dn:
                    for m, lab in zip(d["measures"], d["labels"]):
                        if m.lower() == mn:
                            k = lab.lower()
        if k not in meas:
            if len(where.get(k, ())) > 1:
                raise SimError("%s: %s is a measure of the decks %s: name "
                               "= \"%s:%s\"" % (
                                   me["where"], me["name"], ", ".join(
                                       where[k]), where[k][0], me["name"]))
            if netlist is not None and (k in plain or k.split(
                    ":", 1)[-1] in plain):
                continue                 # a measure of another netlist
            raise SimError("%s: %s is in no deck's measures" % (
                me["where"], me["name"]))
        meas[k]["arcs"] = list(me["arcs"])
        if me["unit"] is not None:
            meas[k]["unit"] = me["unit"]
    spec["decks"] = decks
    spec["measures"] = list(meas.values())
    return spec


def _read_pairs(items, path):
    """[[pair]] tables: {name, nets: [A, B], layers: [A, B] or None,
    sides}."""
    out = []
    names = set()
    if not isinstance(items, list):
        raise SimError("%s: pair: use [[pair]] tables" % path)
    for i, pr in enumerate(items):
        where = "%s: pair %d" % (path, i + 1)
        if not isinstance(pr, dict):
            raise SimError(where + ": a [[pair]] table")
        badk = [k for k in pr if k not in PAIR_KEYS]
        if badk:
            raise SimError("%s: unknown key %s (known: %s)" % (
                where, ", ".join(badk), ", ".join(PAIR_KEYS)))
        nets = _as_list(pr.get("nets"))
        if len(nets) != 2:
            raise SimError(where + ': nets = ["NET A", "NET B"] (regular '
                           'expressions)')
        lay = _as_list(pr.get("layers"))
        if lay and len(lay) != 2:
            raise SimError(where + ': layers = ["LAYER A", "LAYER B"] (the '
                           'end on net A, the end on net B)')
        for x in nets + lay:
            try:
                name_rx(x)
            except Exception as e:
                raise SimError("%s: %s" % (where, e))
        nm = str(pr.get("name") or (
            "%s <-> %s" % tuple(nets) + (
                " (%s <-> %s)" % tuple(lay) if lay else "")))
        if nm.lower() in names:
            raise SimError("%s: a second pair named %s" % (where, nm))
        names.add(nm.lower())
        sides = pr.get("sides", True)
        if not isinstance(sides, bool):
            raise SimError(where + ": sides = true or false")
        out.append({"name": nm, "nets": nets, "layers": lay or None,
                    "sides": sides})
    return out


def _as_list(v):
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [str(v)]


def unit_scale(u):
    return TIME_UNITS.get(u, OTHER_UNITS.get(u, 1.0))


# ------------------------------------------------------------- .mt0
def _num(t):
    try:
        v = float(t)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parse_mt0(path):
    """(names, rows) of an HSPICE measure file (.mt0 / .ms0 / .ma0):
    names lower case, rows = [{name: value or None (failed)}]."""
    with io.open(path, "r", errors="replace") as fh:
        lines = fh.read().splitlines()
    toks = []
    for ln in lines:
        s = ln.strip()
        if not s or s.startswith("$") or s.startswith("*") or \
                s.upper().startswith(".TITLE"):
            continue
        toks.extend(s.split())
    names = []
    i = 0
    while i < len(toks) and _num(toks[i]) is None and \
            toks[i].lower() != "failed":
        names.append(toks[i].lower())
        i += 1
    vals = toks[i:]
    rows = []
    n = len(names)
    if n:
        for r in range(0, len(vals) - n + 1, n):
            rows.append(dict((names[j], _num(vals[r + j]))
                             for j in range(n)))
    return names, rows


# ------------------------------------------------------------- knobs
class Ctx(object):
    """What the knobs need of a netlist."""

    def __init__(self, nl, rc, layers, cfg, fmt):
        self.nl, self.rc, self.layers, self.cfg, self.fmt = \
            nl, rc, layers, cfg, fmt
        self.L = len(layers.names)
        self.grouping = Grouping.from_cfg(layers.names, cfg)
        own, oth = scale_mod.cap_ends(nl, rc, layers)
        self.c_own, self.c_oth = own, oth
        self.canon = canon_codes(own, oth, self.L)
        nn = nl.node_net
        self.r_net = nn[nl.r_a] if len(nl.r_a) else np.zeros(0, np.int64)
        self.c_net_a = nn[nl.c_a] if len(nl.c_a) else np.zeros(0, np.int64)
        hb = nl.c_b >= 0 if len(nl.c_b) else np.zeros(0, bool)
        self.c_net_b = np.where(hb, nn[np.where(hb, nl.c_b, 0)], -1) \
            if len(nl.c_b) else np.zeros(0, np.int64)
        self.nr = len(nl.r_a)
        self.nc = len(nl.c_val)

    def pair_name(self, code):
        o, t = divmod(int(code), self.L + 2)
        a = self.layers.names[o] if o < self.L else UNKNOWN
        b = self.layers.names[t] if t < self.L else (
            GND if t == self.L + 1 else UNKNOWN)
        return a, b


def canon_codes(own, oth, L):
    """Unordered layer pair code per capacitor from (own, other) layer
    indices (-1 unknown, -2 ground): o * (L + 2) + t, o <= t for two
    layers, a known layer first, GND (L + 1) and ? (L) last."""
    own = np.asarray(own, dtype=np.int64)
    oth = np.asarray(oth, dtype=np.int64)
    o = np.where(own >= 0, own, L)
    t = np.where(oth >= 0, oth, np.where(oth == -2, L + 1, L))
    sw = ((o < L) & (t < L) & (t < o)) | ((o == L) & (t < L))
    o2 = np.where(sw, t, o)
    t2 = np.where(sw, o, t)
    return o2 * (L + 2) + t2


def canon_code(code, L):
    o, t = divmod(int(code), L + 2)
    own = o if o < L else -1
    oth = t if t < L else (-2 if t == L + 1 else -1)
    return int(canon_codes([own], [oth], L)[0])


class Knob(object):
    def __init__(self, kid, kind, name, label, atomic=False, **kw):
        self.id, self.kind, self.name, self.label = kid, kind, name, label
        self.atomic = atomic
        self.cls = kw.get("cls")
        self.code = kw.get("code")
        self.net = kw.get("net")
        self.sc_key = kw.get("sc_key")
        self.pair = kw.get("pair")          # net pairs: the PairSel

    def factor_list(self, factors):
        """The factors of this knob: a side of a net pair adds
        capacitance only (1 + |f - 1|)."""
        if self.kind in ("pa", "pb"):
            return sorted(set(round(1.0 + abs(f - 1.0), 12)
                              for f in factors))
        return list(factors)

    def extra(self, s, ctx):
        """Capacitors to add for factor s: [[capacitor index, node,
        farad]] (the sides of a net pair), else []."""
        if self.kind not in ("pa", "pb") or s == 1.0:
            return []
        p = self.pair
        nodes = p.node_a if self.kind == "pa" else p.node_b
        return [[int(k), int(nodes[j]), float((s - 1.0) * ctx.nl.c_val[k])]
                for j, k in enumerate(p.caps)]

    def factors(self, s, ctx):
        fr = np.ones(ctx.nr)
        fc = np.ones(ctx.nc)
        k = self.kind
        if k == "r":
            fr[ctx.rc.cls == self.cls] = s
        elif k == "c":
            fc[ctx.canon == self.code] = s
        elif k == "all_r":
            fr[:] = s
        elif k == "all_c":
            fc[:] = s
        elif k == "rn":
            fr[ctx.r_net == self.net] = s
        elif k == "cn":
            fc[(ctx.c_net_a == self.net) | (ctx.c_net_b == self.net)] = s
        elif k == "pc":
            fc[self.pair.caps] = s
        elif k in ("pa", "pb"):
            pass                           # capacitors added: extra()
        else:                              # rm, cm, g: the What-if rules
            sc = scale_mod.empty_scaling()
            sc[{"rm": "r", "cm": "c", "g": "g"}[k]][self.sc_key] = s
            fr, fc, _ = scale_mod.factors(ctx.nl, ctx.rc, ctx.layers, sc,
                                          ctx.grouping)
        return fr, fc

    def as_dict(self):
        d = {"id": self.id, "kind": self.kind, "name": self.name,
             "label": self.label, "atomic": self.atomic}
        if self.cls is not None:
            d["cls"] = int(self.cls)
        if self.code is not None:
            d["code"] = int(self.code)
        if self.pair is not None:
            d["pair"] = self.pair.index
        return d


class PairSel(object):
    """The capacitors of a [[pair]] in the netlist: caps (indices), the
    node of the end on net A / B; in_a, in_b (per net, plus a False for
    -1), ok_a, ok_b (per layer, plus the unknown layer last)."""

    def __init__(self, index, pr, ctx):
        nl, g = ctx.nl, ctx.grouping
        self.index, self.name = index, pr["name"]
        self.nets, self.layers = pr["nets"], pr["layers"]
        self.sides = pr["sides"]
        ra, rb = name_rx(pr["nets"][0]), name_rx(pr["nets"][1])
        self.in_a = np.array([ra.fullmatch(n) is not None
                              for n in nl.nets] + [False])
        self.in_b = np.array([rb.fullmatch(n) is not None
                              for n in nl.nets] + [False])
        self.names_a = [n for i, n in enumerate(nl.nets) if self.in_a[i]]
        self.names_b = [n for i, n in enumerate(nl.nets) if self.in_b[i]]
        where = "pair %s" % self.name
        if not self.names_a or not self.names_b:
            raise SimError("%s: net %s matches no net" % (
                where, pr["nets"][0] if not self.names_a else
                pr["nets"][1]))
        if self.sides and (self.in_a & self.in_b).any():
            raise SimError("%s: nets %s are in A and in B; sides need two "
                           "separate sets of nets (or sides = false)" % (
                               where, ", ".join(
                                   n for i, n in enumerate(nl.nets)
                                   if self.in_a[i] and self.in_b[i])))
        L = ctx.L

        def ok(pat):
            if pat is None:
                return np.ones(L + 1, dtype=bool)
            rx = name_rx(pat)
            return np.array([rx.fullmatch(nm) is not None or
                             rx.fullmatch(g.disp_name(i)) is not None
                             for i, nm in enumerate(ctx.layers.names)] +
                            [False])
        lay = pr["layers"] or [None, None]
        self.ok_a, self.ok_b = ok(lay[0]), ok(lay[1])
        na = np.asarray(ctx.c_net_a, dtype=np.int64)
        nb = np.asarray(ctx.c_net_b, dtype=np.int64)
        own = np.asarray(ctx.c_own, dtype=np.int64)
        oth = np.asarray(ctx.c_oth, dtype=np.int64)
        two = (nb >= 0) & (oth != -2) & (na != nb)
        fwd = two & self.in_a[na] & self.in_b[nb] & self.ok_a[own] & \
            self.ok_b[np.where(oth >= 0, oth, -1)]
        rev = two & self.in_b[na] & self.in_a[nb] & self.ok_b[own] & \
            self.ok_a[np.where(oth >= 0, oth, -1)]
        m = fwd | rev
        if not m.any():
            between = two & ((self.in_a[na] & self.in_b[nb]) |
                             (self.in_b[na] & self.in_a[nb]))
            found = sorted(set(
                "%s <-> %s" % (ctx.layers.names[a] if a >= 0 else UNKNOWN,
                               ctx.layers.names[b] if b >= 0 else UNKNOWN)
                for a, b in zip(own[between], oth[between])))
            raise SimError("%s: no capacitor between the nets%s (layer "
                           "pairs between them: %s)" % (
                               where, " on these layers (the end on %s, "
                               "the end on %s)" % (
                                   pr["nets"][0], pr["nets"][1])
                               if pr["layers"] else "",
                               ", ".join(found) or "none"))
        self.caps = np.flatnonzero(m)
        f = fwd[self.caps]
        ca, cb = nl.c_a[self.caps], nl.c_b[self.caps]
        self.node_a = np.where(f, ca, cb)
        self.node_b = np.where(f, cb, ca)
        self.c = float(nl.c_val[self.caps].sum())

    def arc_masks(self, a):
        """Capacitors of an arc's net graph in the pair: (on the A end,
        on the B end)."""
        kind = a["kind"]
        cpl = (kind == 1) | (kind == 2)
        n = a["net_id"]
        ag = np.where(a["aggr"] >= 0, a["aggr"], -1)
        lo = np.where(a["lown"] >= 0, a["lown"], -1)
        lt = np.where(a["loth"] >= 0, a["loth"], -1)
        ma = cpl & bool(self.in_a[n]) & self.in_b[ag] & self.ok_a[lo] & \
            self.ok_b[lt]
        mb = cpl & bool(self.in_b[n]) & self.in_a[ag] & self.ok_b[lo] & \
            self.ok_a[lt]
        return ma, mb

    def as_dict(self, ctx):
        return {"index": self.index, "name": self.name, "nets": self.nets,
                "layers": self.layers, "sides": self.sides,
                "a": self.names_a[:50], "b": self.names_b[:50],
                "n": int(len(self.caps)), "c": self.c * 1e15}


def make_knobs(spec, ctx, log=_log_default):
    nl, rc = ctx.nl, ctx.rc
    out = []
    sets = spec["knobs"]
    if "r_layers" in sets:
        cnt = np.bincount(rc.cls, minlength=len(rc.names)) \
            if len(rc.cls) else np.zeros(len(rc.names))
        for i, nm in enumerate(rc.names):
            if cnt[i]:
                out.append(Knob("r:" + nm, "r", nm, "R " + nm, True, cls=i))
    if "c_pairs" in sets and ctx.nc:
        tot = float(nl.c_val.sum()) or 1.0
        codes, inv = np.unique(ctx.canon, return_inverse=True)
        sums = np.bincount(inv, weights=nl.c_val)
        skipped = 0
        for code, v in zip(codes, sums):
            if v <= 0 or v / tot < spec["c_min_share"]:
                skipped += 1
                continue
            a, b = ctx.pair_name(code)
            nm = "%s <-> %s" % (a, b)
            out.append(Knob("c:%s|%s" % (a, b), "c", nm, "C " + nm, True,
                            code=int(code)))
        if skipped:
            log("sim: %d layer pairs below c_min_share left out" % skipped)
    if "groups" in sets:
        g = ctx.grouping
        rdisp = set(g.disp_of(n) for n in rc.names)
        for m in g.members:
            if m in rdisp:
                out.append(Knob("rm:" + m, "rm", m, "R " + m + " (merged)",
                                sc_key=m.lower()))
            out.append(Knob("cm:" + m, "cm", m, "C " + m + " (merged)",
                            sc_key=m.lower()))
        used = set()
        for code in np.unique(ctx.canon) if ctx.nc else []:
            o, t = divmod(int(code), ctx.L + 2)
            own = o if o < ctx.L else -1
            oth = t if t < ctx.L else (-2 if t == ctx.L + 1 else -1)
            for gn in g.pair_groups(own, oth)[:1]:
                used.add(gn)
        for gn, _ in g.groups:
            if gn in used:
                out.append(Knob("g:" + gn, "g", gn, "C group " + gn,
                                sc_key=gn.lower()))
    if "all" in sets:
        out.append(Knob("all_r", "all_r", "all R", "all R"))
        out.append(Knob("all_c", "all_c", "all C", "all C"))
    if "nets" in sets and spec["nets"]:
        rxs = [name_rx(p) for p in spec["nets"]]
        hit = [i for i, n in enumerate(nl.nets)
               if any(rx.fullmatch(n) for rx in rxs)]
        if not hit:
            log("sim: nets %s match no net" % ", ".join(spec["nets"]))
        if len(hit) > 100:
            raise SimError("nets: %d nets match (at most 100)" % len(hit))
        for i in hit:
            n = nl.nets[i]
            if (ctx.r_net == i).any():
                out.append(Knob("rn:" + n, "rn", n, "R of net " + n, net=i))
            out.append(Knob("cn:" + n, "cn", n, "C of net " + n, net=i))
    for pi, pr in enumerate(spec.get("pairs") or []):
        sel = PairSel(pi, pr, ctx)
        nm = sel.name
        out.append(Knob("pair:" + nm, "pc", nm, "C of pair " + nm,
                        pair=sel))
        if sel.sides:
            out.append(Knob("pair:%s:a" % nm, "pa", nm, "C of pair %s, "
                            "only %s (to ground)" % (nm, pr["nets"][0]),
                            pair=sel))
            out.append(Knob("pair:%s:b" % nm, "pb", nm, "C of pair %s, "
                            "only %s (to ground)" % (nm, pr["nets"][1]),
                            pair=sel))
        log("sim: pair %s: %d capacitors, %.4g fF (%s <-> %s)" % (
            nm, len(sel.caps), sel.c * 1e15, ", ".join(sel.names_a[:4]),
            ", ".join(sel.names_b[:4])))
    return out


# ------------------------------------------------------------- jobs
_INC = re.compile(r"^(\s*\.(?:inc|include|lib)\s+)(['\"]?)([^'\"\s]+)\2(.*)$",
                  re.I)
_SAFE = re.compile(r"[^A-Za-z0-9_.+-]+")


def _same(a, b):
    try:
        return os.path.normcase(os.path.realpath(a)) == \
            os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def rewrite_deck(text, deck_dir, netlist, new_netlist):
    """The deck with its .include of netlist pointed at new_netlist (also
    @NETLIST@) and other relative .include / .lib paths made absolute.
    Returns (text, found)."""
    out = []
    found = False
    for line in text.splitlines():
        if "@NETLIST@" in line:
            line = line.replace("@NETLIST@", new_netlist)
            found = True
        m = _INC.match(line)
        if m:
            p = m.group(3)
            pe = os.path.expanduser(os.path.expandvars(p))
            full = pe if os.path.isabs(pe) else os.path.normpath(
                os.path.join(deck_dir, pe))
            q = m.group(2) or "'"
            if _same(full, netlist):
                line = m.group(1) + q + new_netlist + q + m.group(4)
                found = True
            elif not os.path.isabs(pe) and "$" not in p:
                line = m.group(1) + q + full + q + m.group(4)
        out.append(line)
    return "\n".join(out) + "\n", found


class Point(object):
    """One netlist: the original (base), a knob at a factor, or a
    what-if file."""

    def __init__(self, pid, label, kind, knob=None, s=1.0, sc=None,
                 path=None):
        self.id, self.label, self.kind = pid, label, kind
        self.knob, self.s, self.sc, self.path = knob, s, sc, path
        self.fr = self.fc = None
        self.extra = []                  # capacitors added [[k, node, F]]
        self.dir = None
        self.netlist = None
        self.values = {}


class Job(object):
    def __init__(self, point, deck, d, key):
        self.point, self.deck, self.dir, self.key = point, deck, d, key
        self.state = "new"
        self.attempts = 0
        self.lsf_id = None
        self.gone = 0
        self.error = ""
        self.values = {}

    @property
    def name(self):
        return "%s / %s" % (self.point.label, self.deck["name"])


def _digest(*parts):
    h = hashlib.sha1()
    for p in parts:
        if isinstance(p, np.ndarray):
            idx = np.flatnonzero(p != 1.0)
            h.update(idx.astype(np.int64).tobytes())
            h.update(np.ascontiguousarray(p[idx]).tobytes())
        else:
            h.update(json.dumps(p, sort_keys=True).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()


def plan(spec, ctx, knobs, netlist, log=_log_default):
    """Points and jobs (folders not written yet)."""
    st = os.stat(netlist)
    nkey = [os.path.abspath(netlist), st.st_size, int(st.st_mtime)]
    wroot = work_dir(spec, netlist)
    points = [Point("base", "base", "base")]
    if spec["device"]:
        # the devices alone: every R device_r ohm, every C left out
        points.append(Point("device", "device only (R %g ohm, no C)" %
                            spec["device_r"], "device"))
    for k in knobs:
        for f in k.factor_list(spec["factors"]):
            points.append(Point("%s@%g" % (k.id, f), "%s x%g" % (
                k.label, f), "knob", knob=k, s=f))
    for p in spec["verify"]:
        sc = scale_mod.load_scaling(p)
        points.append(Point("verify:" + os.path.basename(p),
                            "what-if " + os.path.basename(p), "verify",
                            sc=sc, path=p))
    jobs = []
    for pt in points:
        if pt.kind == "base":
            pt.fr, pt.fc = np.ones(ctx.nr), np.ones(ctx.nc)
            pt.dir = os.path.join(wroot, "base")
        else:
            if pt.kind == "device":
                rv = np.asarray(ctx.nl.r_val, dtype=float)
                pt.fr = np.where(rv > 0, spec["device_r"] / np.where(
                    rv > 0, rv, 1.0), 1.0)
                pt.fc = np.zeros(ctx.nc)
            elif pt.kind == "knob":
                pt.fr, pt.fc = pt.knob.factors(pt.s, ctx)
                pt.extra = pt.knob.extra(pt.s, ctx)
            else:
                g = scale_mod.grouping_for(ctx.layers, ctx.cfg, pt.sc)
                pt.fr, pt.fc, unused = scale_mod.factors(
                    ctx.nl, ctx.rc, ctx.layers, pt.sc, g)
                for u in unused:
                    log("sim: %s: %s matches nothing" % (pt.path, u))
            h = _digest(pt.id)[:8]
            pt.dir = os.path.join(wroot, "%s_%s" % (
                _SAFE.sub("_", pt.id).strip("_")[:60], h))
        pt.netlist = netlist if pt.kind == "base" else os.path.join(
            pt.dir, os.path.basename(netlist))
        for dk in spec["decks"]:
            with io.open(dk["file"], "rb") as fh:
                dtext = fh.read()
            ms = dk["measures"] if dk["labels"] == dk["measures"] else [
                dk["measures"], dk["labels"]]
            key = _digest(nkey, hashlib.sha1(dtext).hexdigest(),
                          dk["commands"], dk["mt0"], ms,
                          spec["shell"], pt.fr, pt.fc,
                          *([pt.extra] if pt.extra else []))
            j = Job(pt, dk, os.path.join(pt.dir, dk["name"]), key)
            j.ctx, j.original = ctx, netlist
            jobs.append(j)
    return points, jobs


OWNER = ".nlv_netlist"


def work_dir(spec, netlist):
    """work/<netlist name>: the folder of a netlist's jobs; a netlist of
    the same name in another folder gets work/<name>_<hash>."""
    full = os.path.abspath(netlist)
    stem = _SAFE.sub("_", os.path.splitext(os.path.basename(netlist))[0])
    for d in (os.path.join(spec["work"], stem), os.path.join(
            spec["work"], "%s_%s" % (stem, _digest(full)[:6]))):
        own = os.path.join(d, OWNER)
        try:
            with io.open(own, "r") as fh:
                if fh.read().strip() == full:
                    return d
                continue
        except (IOError, OSError):
            pass
        if not os.path.isdir(d):
            os.makedirs(d)
        with io.open(own, "w") as fh:
            fh.write(full + "\n")
        return d
    raise SimError("%s: work folders of other netlists" % spec["work"])


def _cached(job):
    p = os.path.join(job.dir, "result.json")
    if not os.path.isfile(p):
        return False
    try:
        with open(p) as fh:
            r = json.load(fh)
    except (IOError, OSError, ValueError):
        return False
    if r.get("key") != job.key or not r.get("ok"):
        return False
    job.values = dict((k, v) for k, v in r.get("values", {}).items())
    job.state = "cached"
    return True


def _same_key(job):
    """The job folder was written for the same inputs (its key file)."""
    try:
        with open(os.path.join(job.dir, "key")) as fh:
            return fh.read().strip() == job.key
    except (IOError, OSError):
        return False


def _finished(job):
    """A job of the same inputs that ran but was not collected (an
    earlier run that only submitted it): collect it now."""
    if not _same_key(job) or not os.path.isfile(
            os.path.join(job.dir, "status")):
        return False
    if collect(job):
        job.state = "collected"
        return True
    return False


def _clean(d):
    """Remove a job / point folder of ours (it holds MARK)."""
    if os.path.isdir(d) and os.path.isfile(os.path.join(d, MARK)):
        shutil.rmtree(d, ignore_errors=True)


_NL_LOCK = threading.Lock()
_NL_LOCKS = {}


def _write_netlist(pt, ctx, original):
    """The scaled netlist of a point (once; the decks of a point may start
    at the same time)."""
    if pt.kind == "base":
        return
    with _NL_LOCK:
        lk = _NL_LOCKS.setdefault(pt.dir, threading.Lock())
    with lk:
        _write_netlist1(pt, ctx, original)


def _write_netlist1(pt, ctx, original):
    if os.path.isfile(pt.netlist):
        return
    if not os.path.isdir(pt.dir):
        os.makedirs(pt.dir)
    with open(os.path.join(pt.dir, MARK), "w") as fh:
        fh.write(pt.id + "\n")
    tmp = pt.netlist + ".tmp"
    gnd = (list(ctx.cfg.get("ground_nodes") or []) or ["0"])[0]
    scale_mod.rewrite(original, tmp, ctx.nl, pt.fr, pt.fc,
                      "simulation " + pt.label, ctx.fmt, extra=pt.extra,
                      gnd=gnd)
    os.rename(tmp, pt.netlist)


def prepare(job, spec, ctx, original):
    """Write the job folder: deck, run.sh, wrap.sh (old result removed)."""
    pt, dk = job.point, job.deck
    _write_netlist(pt, ctx, original)
    if os.path.isdir(job.dir):
        _clean(job.dir)
    os.makedirs(job.dir)
    with open(os.path.join(job.dir, MARK), "w") as fh:
        fh.write(job.name + "\n")
    with open(os.path.join(job.dir, "key"), "w") as fh:
        fh.write(job.key + "\n")
    with io.open(dk["file"], "r", errors="replace") as fh:
        text = fh.read()
    new, found = rewrite_deck(text, os.path.dirname(dk["file"]), original,
                              os.path.abspath(pt.netlist))
    if not found:
        raise SimError("%s: no .include of the netlist %s (or @NETLIST@)"
                       % (dk["file"], original))
    deck = os.path.join(job.dir, dk["base"])
    with io.open(deck, "w", encoding="ascii", errors="replace",
                 newline="\n") as fh:
        fh.write(new)
    cmds = dk["commands"].replace(dk["file"], deck)
    for k, v in (("{deck}", dk["base"]), ("{stem}", dk["stem"]),
                 ("{dir}", job.dir), ("{netlist}", pt.netlist),
                 ("{orig_dir}", os.path.dirname(dk["file"])),
                 ("{sim_dir}", os.path.dirname(spec["path"]))):
        cmds = cmds.replace(k, v)
    with io.open(os.path.join(job.dir, "run.sh"), "w", encoding="ascii",
                 errors="replace", newline="\n") as fh:
        fh.write(cmds.rstrip("\n") + "\n")
    q = shlex.quote
    with io.open(os.path.join(job.dir, "wrap.sh"), "w", encoding="ascii",
                 errors="replace", newline="\n") as fh:
        fh.write("#!/bin/sh\n# netlist_viewer simulation job: %s\n"
                 "cd %s || exit 97\nrm -f status\n%s run.sh > sim.log 2>&1\n"
                 "rc=$?\necho $rc > status.tmp\nmv status.tmp status\n"
                 "exit $rc\n" % (job.name, q(job.dir), spec["shell"]))
    job.values = {}
    job.error = ""


def _tail(path, n=6):
    try:
        with io.open(path, "r", errors="replace") as fh:
            lines = fh.read().splitlines()
    except (IOError, OSError):
        return ""
    return " | ".join(x.strip() for x in lines[-n:] if x.strip())


def collect(job):
    """Values of a finished job from its .mt0 file; result.json."""
    dk = job.deck
    p = os.path.join(job.dir, dk["mt0"])
    if not os.path.isfile(p):
        cand = [f for f in os.listdir(job.dir) if f.lower().endswith(".mt0")]
        if len(cand) == 1:
            p = os.path.join(job.dir, cand[0])
        else:
            st = _tail(os.path.join(job.dir, "status"), 1)
            job.error = "no %s (exit %s): %s" % (
                dk["mt0"], st or "?", _tail(os.path.join(job.dir,
                                                         "sim.log")))
            return False
    try:
        names, rows = parse_mt0(p)
    except (IOError, OSError) as e:
        job.error = "%s: %s" % (p, e)
        return False
    miss = [m for m in dk["measures"] if m.lower() not in names]
    if not rows or miss:
        job.error = "%s: %s" % (os.path.basename(p), (
            "no values" if not rows else "no measure " + ", ".join(miss)))
        return False
    job.values = dict((lab, rows[0][m.lower()]) for m, lab in zip(
        dk["measures"], dk["labels"]))
    with open(os.path.join(job.dir, "result.json"), "w") as fh:
        json.dump({"key": job.key, "ok": True, "values": job.values,
                   "mt0": os.path.basename(p), "rows": len(rows),
                   "time": time.strftime("%Y-%m-%d %H:%M:%S")}, fh)
    return True


# ------------------------------------------------------------- runners
class LocalRunner(object):
    def __init__(self, spec, log):
        self.spec, self.log = spec, log

    def run(self, jobs, start, done):
        from concurrent.futures import ThreadPoolExecutor
        lim = self.spec["time_limit"] * 60.0
        lock = threading.Lock()

        def one(job):
            while True:
                job.attempts += 1
                start(job)
                try:
                    pr = subprocess.Popen(["/bin/sh", "wrap.sh"],
                                          cwd=job.dir,
                                          stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL,
                                          start_new_session=True)
                    try:
                        pr.wait(timeout=lim)
                        ok = collect(job)
                    except subprocess.TimeoutExpired:
                        _kill(pr)
                        job.error = "time limit %g min" % (lim / 60.0)
                        ok = False
                except OSError as e:
                    job.error = str(e)
                    ok = False
                if ok or job.attempts > self.spec["retries"]:
                    with lock:
                        done(job, ok)
                    return
        with ThreadPoolExecutor(max_workers=max(1, self.spec["jobs"])) as ex:
            list(ex.map(one, jobs))


def _kill(pr):
    import signal
    try:
        os.killpg(pr.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        pr.kill()
    pr.wait()


class LsfRunner(object):
    def __init__(self, spec, log):
        self.spec, self.log = spec, log

    def _submit(self, job):
        sp = self.spec
        name = "%s_%s" % (sp["job_name"], hashlib.sha1(
            job.dir.encode("utf-8")).hexdigest()[:10])
        cmd = [sp["bsub"]]
        if sp["queue"]:
            cmd += ["-q", sp["queue"]]
        cmd += ["-W", str(max(1, int(math.ceil(sp["time_limit"])))),
                "-J", name, "-o", os.path.join(job.dir, "lsf.out"),
                "-e", os.path.join(job.dir, "lsf.err")]
        cmd += shlex.split(sp["bsub_options"])
        cmd += ["/bin/sh", os.path.join(job.dir, "wrap.sh")]
        try:
            r = subprocess.run(cmd, cwd=job.dir, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT,
                               universal_newlines=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SimError("bsub failed (%s): %s; set runner = 'local' or "
                           "bsub = the full path" % (" ".join(cmd[:1]), e))
        m = re.search(r"Job <(\d+)>", r.stdout or "")
        if not m:
            raise SimError("bsub: no job id in %r" % (r.stdout or "")[-300:])
        job.lsf_id = m.group(1)
        with open(os.path.join(job.dir, "lsf_id"), "w") as fh:
            fh.write(job.lsf_id + "\n")

    def stats(self, ids):
        """LSF state per job id (None: not known any more)."""
        out = {}
        ids = list(ids)
        for i in range(0, len(ids), 200):
            part = ids[i:i + 200]
            try:
                r = subprocess.run([self.spec["bjobs"], "-noheader", "-a"] +
                                   part, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT,
                                   universal_newlines=True, timeout=120)
                text = r.stdout or ""
            except (OSError, subprocess.TimeoutExpired) as e:
                self.log("sim: bjobs failed: %s" % e)
                return dict((x, "?") for x in ids)
            for ln in text.splitlines():
                t = ln.split()
                if len(t) >= 3 and t[0] in part:
                    out[t[0]] = t[2].upper()
        return out

    def adopt(self, jobs):
        """Jobs submitted by an earlier run that are still queued (same
        inputs); queued jobs of other inputs are killed (bkill)."""
        have = {}
        for j in jobs:
            p = os.path.join(j.dir, "lsf_id")
            if os.path.isfile(p) and not os.path.isfile(
                    os.path.join(j.dir, "status")):
                with open(p) as fh:
                    have[fh.read().strip()] = j
        if not have:
            return []
        st = self.stats(have)
        out = []
        stale = []
        for i, j in have.items():
            if st.get(i) not in LSF_ALIVE:
                continue
            if _same_key(j):
                j.lsf_id = i
                j.attempts = 1
                j.gone = 0
                out.append(j)
            else:
                stale.append(i)
        if stale:
            self.log("sim: killing %d queued jobs of other inputs" %
                     len(stale))
            try:
                subprocess.run([self.spec["bkill"]] + stale,
                               stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=120)
            except (OSError, subprocess.TimeoutExpired) as e:
                self.log("sim: bkill failed: %s" % e)
        return out

    def run(self, jobs, start, done, wait=True, adopted=()):
        sp = self.spec
        pending = list(jobs)
        active = OrderedDict((j.lsf_id, j) for j in adopted)
        t_end = time.time() + sp["max_wait"] * 3600.0
        last = 0.0
        while pending or active:
            while pending and len(active) < sp["max_running"]:
                j = pending.pop(0)
                j.attempts += 1
                start(j)
                self._submit(j)
                j.gone = 0
                active[j.lsf_id] = j
            if not wait and not pending:
                self.log("sim: %d jobs in the queue; run again to collect "
                         "them" % len(active))
                return list(active.values())
            if time.time() > t_end:
                self.log("sim: max_wait reached, %d jobs still in the "
                         "queue (run again to collect them)" % len(active))
                return list(active.values())
            time.sleep(sp["poll"])
            st = self.stats(active)
            for i, j in list(active.items()):
                fin = os.path.isfile(os.path.join(j.dir, "status"))
                s = st.get(i)
                if not fin:
                    if s in LSF_ALIVE or s == "?":
                        continue
                    if s in ("DONE", None):
                        j.gone += 1        # the status file may lag
                        if j.gone < 3:
                            continue
                    j.error = "LSF %s (time limit %g min?) %s" % (
                        s or "gone", sp["time_limit"], _tail(os.path.join(
                            j.dir, "lsf.err"), 2))
                    ok = False
                else:
                    ok = collect(j)
                del active[i]
                if ok or j.attempts > sp["retries"]:
                    done(j, ok)
                else:
                    pending.append(j)
            if time.time() - last > 60:
                last = time.time()
                self.log("sim: %d running / queued, %d waiting" % (
                    len(active), len(pending)))
        return []


def run_jobs(spec, jobs, mode="wait", log=_log_default):
    """Run the jobs that have no result yet (of one netlist or of several:
    every job knows its netlist, job.ctx and job.original; the runner
    settings are those of spec).  mode: wait, submit (LSF: submit and
    return), none (only results already there), plan (write the job
    folders, run nothing).  Fills job.state / values / error."""
    todo = []
    ncol = 0
    for j in jobs:
        if _cached(j):
            continue
        if _finished(j):
            ncol += 1
            continue
        todo.append(j)
    ncache = len(jobs) - len(todo)
    log("sim: %d jobs, %d with results%s%s" % (
        len(jobs), ncache, " (%d collected now)" % ncol if ncol else "",
        ", %d to run" % len(todo) if todo else ""))
    if not todo or mode == "none":
        for j in todo:
            j.state = "missing"
        return
    if mode == "plan":
        for j in todo:
            prepare(j, spec, j.ctx, j.original)
            j.state = "planned"
        log("sim: job folders written under %s (nothing run)" %
            spec["work"])
        return
    remain = {}                          # per point folder (netlists)
    for j in todo:
        remain[j.point.dir] = remain.get(j.point.dir, 0) + 1
    counts = {"done": 0, "failed": 0}
    t0 = time.time()

    def start(j):
        prepare(j, spec, j.ctx, j.original)
        j.state = "running"

    def done(j, ok):
        j.state = "done" if ok else "failed"
        counts["done" if ok else "failed"] += 1
        if not ok:
            log("sim: FAILED %s after %d tries: %s" % (j.name, j.attempts,
                                                       j.error))
        remain[j.point.dir] -= 1
        if remain[j.point.dir] == 0 and not spec["keep_netlists"] and \
                j.point.kind != "base":
            try:
                os.remove(j.point.netlist)
            except OSError:
                pass
        n = counts["done"] + counts["failed"]
        if n % 20 == 0 or n == len(todo):
            log("sim: %d / %d jobs done, %d failed (%.0f s)" % (
                n, len(todo), counts["failed"], time.time() - t0))
    try:
        if spec["runner"] == "local":
            LocalRunner(spec, log).run(todo, start, done)
            return
        lsf = LsfRunner(spec, log)
        adopted = lsf.adopt(todo)
        if adopted:
            log("sim: %d jobs of an earlier run still queued" % len(
                adopted))
        ids = set(id(j) for j in adopted)
        rest = [j for j in todo if id(j) not in ids]
        left = lsf.run(rest, start, done, wait=(mode == "wait"),
                       adopted=adopted)
        for j in left:
            j.state = "queued"
    finally:
        _drop_netlists(spec, jobs)


def _drop_netlists(spec, jobs):
    """Remove the scaled netlists of the points whose jobs all ended
    (unless keep_netlists)."""
    if spec["keep_netlists"]:
        return
    busy = set()
    pts = {}
    for j in jobs:
        pts[id(j.point)] = j.point
        if j.state in ("running", "queued", "planned"):
            busy.add(id(j.point))
    for k, pt in pts.items():
        if k in busy or pt.kind == "base":
            continue
        try:
            os.remove(pt.netlist)
        except OSError:
            pass


# ------------------------------------------------------------- results
def point_values(points, jobs, spec):
    """point.values = {measure: value in its unit or None}."""
    units = dict((m["name"], unit_scale(m["unit"])) for m in spec["measures"])
    for p in points:
        p.values = {}
    for j in jobs:
        for m, v in j.values.items():
            j.point.values[m] = None if v is None else v * units[m]


def slope(points_xy, y0):
    """Least squares slope through (0, y0) of (f - 1, y) points: dy / df
    at f = 1, the same as dy / d ln f there (exact for a value linear in
    the factor, as the Elmore delay is in every R / C factor)."""
    sx = sxy = 0.0
    for x, y in points_xy:
        if y is None:
            continue
        sx += x * x
        sxy += x * (y - y0)
    return sxy / sx if sx > 0 else None


def parse_arc(text):
    """'NET:ARC[:SINK]' -> (net, arc, sink or None)."""
    parts = str(text).split(":")
    if len(parts) < 2:
        raise SimError("arc %r: NET:ARC[:SINK], ARC rise, fall, in or "
                       "slowest" % text)
    net, arc = parts[0], parts[1].lower()
    if arc not in ("rise", "fall", "in", "slowest"):
        raise SimError("arc %r: ARC is rise, fall, in or slowest" % text)
    return net, arc, ":".join(parts[2:]) or None


def _sink_ok(name, want, dtypes):
    """A sink name matches SINK of an arc: the name (any case), or pmos /
    nmos: a gate pin of a P / N transistor."""
    w = want.lower()
    if w in ("pmos", "nmos"):
        inst, _, t = name.rpartition(":")
        return t.lower() == "g" and dtypes.get(inst) == w[0]
    return name.lower() == w


def elmore_arcs(spec, ctx, log=_log_default):
    """Per measure: the Elmore arcs given (net, arc, sink, T in s, R by
    class, C side contributions with their pair codes and aggressor
    nets, M rows for the page)."""
    from .analysis import analyze_netlist, cap_pairs
    nl, L = ctx.nl, ctx.L
    want = {}
    for m in spec["measures"]:
        for a in m["arcs"]:
            net, _, _ = parse_arc(a)
            if net not in nl.net_id:
                raise SimError("measure %s: no net %s in the netlist" % (
                    m["name"], net))
            want[net] = nl.net_id[net]
    if not want:
        return {}
    res, _ = analyze_netlist(nl, ctx.layers, ctx.rc, ctx.cfg,
                             nets=sorted(set(want.values())),
                             keep_detail=10 ** 6)
    by = dict((r.name, r) for r in res)
    dtypes = dict((i.name, i.dtype) for i in nl.instances)
    out = {}
    for m in spec["measures"]:
        arcs = []
        for a in m["arcs"]:
            net, tr, snk = parse_arc(a)
            r = by.get(net)
            if r is None or not r.arcs:
                raise SimError("measure %s: net %s has no driver -> sink "
                               "arc" % (m["name"], net))
            best = None
            for ar in r.arcs:
                if tr != "slowest" and ar.trans != tr:
                    continue
                for k, sn in enumerate(ar.sink_names):
                    if snk is not None and not _sink_ok(sn, snk, dtypes):
                        continue
                    if not math.isfinite(ar.T[k]):
                        continue
                    if best is None or ar.T[k] > best[0].T[best[1]]:
                        best = (ar, k)
            if best is None:
                raise SimError("measure %s: %s: no such arc / sink (SINK: a "
                               "pin, port:NAME, pmos or nmos; arcs of "
                               "%s: %s)" % (m["name"], a, net, "; ".join(
                                   "%s: %s" % (x.trans, ", ".join(
                                       x.sink_names[:6])) for x in r.arcs)))
            ar, k = best
            d = ar.details.get(k)
            ng = r.graph
            codes = cap_pairs(ng, L)
            cc = np.array([canon_code(c, L) for c in codes],
                          dtype=np.int64) if len(codes) else codes
            M = []
            if d is not None and getattr(d, "M", None) is not None:
                for ci, pi in zip(*np.nonzero(d.M)):
                    M.append([int(ci), int(ar.pairs[pi]),
                              float(d.M[ci, pi])])
            arcs.append({"spec": a, "net": net, "trans": ar.trans,
                         "sink": ar.sink_names[k], "T": float(ar.T[k]),
                         "cls": np.asarray(ar.cls_delay[k], dtype=float),
                         "cside": np.asarray(d.contrib_c, dtype=float)
                         if d is not None else np.zeros(0),
                         "dcode": np.asarray(codes), "ccode": cc,
                         "aggr": np.asarray(ng.cap_aggr), "net_id": r.net,
                         "kind": np.asarray(ng.cap_kind),
                         "lown": np.asarray(ng.cap_lown),
                         "loth": np.asarray(ng.cap_loth),
                         "w": np.asarray(ng.cap_weight(
                             ctx.cfg["miller_factor"]), dtype=float),
                         "M": M})
        out[m["name"]] = arcs
    return out


def elmore_knob(knob, arcs, ctx):
    """dT / d ln(knob) = dT / d(knob factor) at 1 of the Elmore arcs
    (s)."""
    g = ctx.grouping
    tot = 0.0
    for a in arcs:
        k = knob.kind
        if k == "r":
            tot += float(a["cls"][knob.cls])
        elif k == "c":
            tot += float(a["cside"][a["ccode"] == knob.code].sum())
        elif k == "all_r":
            tot += float(a["cls"].sum())
        elif k == "all_c":
            tot += float(a["cside"].sum())
        elif k == "rm":
            for i, nm in enumerate(ctx.rc.names):
                if g.disp_of(nm).lower() == knob.sc_key:
                    tot += float(a["cls"][i])
        elif k == "cm":
            for c in np.unique(a["dcode"]):
                o, t = g.decode(c)
                ino = g.disp_name(o).lower() == knob.sc_key
                if t < 0:
                    w = 1.0 if ino else 0.0
                else:
                    w = 0.5 * ino + 0.5 * (
                        g.disp_name(t).lower() == knob.sc_key)
                if w:
                    tot += w * float(a["cside"][a["dcode"] == c].sum())
        elif k == "g":
            for c in np.unique(a["dcode"]):
                gn = g.pair_group(c)
                if gn is not None and gn.lower() == knob.sc_key:
                    tot += float(a["cside"][a["dcode"] == c].sum())
        elif k == "rn":
            if a["net_id"] == knob.net:
                tot += float(a["cls"].sum())
        elif k == "cn":
            if a["net_id"] == knob.net:
                tot += float(a["cside"].sum())
            else:
                tot += float(a["cside"][a["aggr"] == knob.net].sum())
        elif k in PAIR_KINDS:
            tot += elmore_pair(knob, a)
    return tot


def elmore_pair(knob, a):
    """dT / d(factor) of one arc for a net pair knob: the capacitors of
    the pair (with their Miller factor), or (sides) the same capacitance
    to ground on one end (weight 1)."""
    if not len(a["cside"]):
        return 0.0
    ma, mb = knob.pair.arc_masks(a)
    if knob.kind == "pc":
        return float(a["cside"][ma | mb].sum())
    m = ma if knob.kind == "pa" else mb
    w = a["w"][m]
    return float((a["cside"][m] / np.where(w > 0, w, 1.0)).sum())


def _pred_elmore(arcs, ctx, sc):
    """Elmore change of the arcs for a scaling (exact: T' = sum sR sC M)."""
    g = scale_mod.grouping_for(ctx.layers, ctx.cfg, sc)
    sR = np.array([g.r_factor(n, sc) for n in ctx.rc.names])
    tot = 0.0
    for a in arcs:
        fc = {}
        for ci, code, v in a["M"]:
            if code not in fc:
                o, t = g.decode(code)
                fc[code] = g.c_factor(o, t, sc)
            tot += (sR[ci] * fc[code] - 1.0) * v
    return tot


def _interp(fs, vs, v0, s):
    """Change of a value at factor s from its points (f - 1, v - v0),
    linear in the factor between them, straight on past the outer ones."""
    pts = [(0.0, 0.0)] + [(f - 1.0, v - v0) for f, v in zip(fs, vs)
                          if v is not None]
    pts.sort()
    x = s - 1.0
    if len(pts) == 1:
        return 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        if x <= x1 or i == len(pts) - 2:
            if x < pts[0][0]:
                x0, y0 = pts[0]
                x1, y1 = pts[1]
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return 0.0


def _pred_sim(knobs, kv, ctx, sc, mname, v0):
    """Simulated change for a scaling: the atomic knobs added up."""
    g = scale_mod.grouping_for(ctx.layers, ctx.cfg, sc)
    L = ctx.L
    tot = 0.0
    used = False
    for k in knobs:
        if not k.atomic:
            continue
        if k.kind == "r":
            s = g.r_factor(ctx.rc.names[k.cls], sc)
        else:
            o, t = divmod(k.code, L + 2)
            own = o if o < L else -1
            oth = t if t < L else (-2 if t == L + 1 else -1)
            s = g.c_factor(own, oth, sc)
        if s == 1.0:
            continue
        fs, vs = kv[k.id]
        tot += _interp(fs, [v.get(mname) for v in vs], v0, s)
        used = True
    return tot if used else 0.0


def knob_parts(k, knobs, ctx):
    """A knob that is a union of atomic knobs as [[index in knobs,
    weight]] (the What-if rules: a pair between two layers half to each
    layer), else [] (net knobs).  Its first order change is the weighted
    sum of theirs."""
    g = ctx.grouping
    out = []
    if k.atomic or k.kind in ("rn", "cn") + PAIR_KINDS:
        return out
    for i, a in enumerate(knobs):
        if not a.atomic:
            continue
        w = 0.0
        if a.kind == "r":
            nm = ctx.rc.names[a.cls]
            if k.kind == "all_r" or (k.kind == "rm" and g.disp_of(
                    nm).lower() == k.sc_key):
                w = 1.0
        else:
            own, oth = g.decode(a.code)
            if k.kind == "all_c":
                w = 1.0
            elif k.kind == "cm":
                ino = g.disp_name(own).lower() == k.sc_key
                if oth < 0:
                    w = 1.0 if ino else 0.0
                else:
                    w = 0.5 * ino + 0.5 * (
                        g.disp_name(oth).lower() == k.sc_key)
            elif k.kind == "g":
                gn = g.pair_group(a.code)
                w = 1.0 if gn is not None and gn.lower() == k.sc_key \
                    else 0.0
        if w:
            out.append([i, w])
    return out


def summarize(spec, ctx, knobs, points, jobs, earcs):
    """The data of the page (DATA.sim) and the CSV rows."""
    base = points[0].values
    dev = next((p.values for p in points if p.kind == "device"), None)
    kv = {}
    for p in points:
        if p.kind == "knob":
            fs, vs = kv.setdefault(p.knob.id, ([], []))
            fs.append(p.s)
            vs.append(p.values)
    meas = []
    for m in spec["measures"]:
        u = m["unit"]
        arcs = earcs.get(m["name"], [])
        sc = TIME_UNITS.get(u)
        meas.append({
            "name": m["name"], "deck": m["deck"], "unit": u,
            "base": base.get(m["name"]),
            "device": dev.get(m["name"]) if dev is not None else None,
            "arcs": [{"spec": a["spec"], "net": a["net"],
                      "trans": a["trans"], "sink": a["sink"],
                      "T": a["T"] * sc if sc else None,
                      "M": [[c, p, v * sc] for c, p, v in a["M"]]
                      if sc else []} for a in arcs],
            "elmore": sum(a["T"] for a in arcs) * sc if arcs and sc
            else None})
    kn = []
    rows = []
    for k in knobs:
        fs, vs = kv.get(k.id, ([], []))
        d = k.as_dict()
        d["parts"] = knob_parts(k, knobs, ctx)
        d["f"] = fs
        d["v"] = [[v.get(m["name"]) for v in vs] for m in spec["measures"]]
        d["slope"] = []
        d["elm"] = []
        for mi, m in enumerate(spec["measures"]):
            v0 = base.get(m["name"])
            s = None if v0 is None else slope(
                [(f - 1.0, y) for f, y in zip(fs, d["v"][mi])], v0)
            arcs = earcs.get(m["name"], [])
            sc = TIME_UNITS.get(m["unit"])
            e = elmore_knob(k, arcs, ctx) * sc if arcs and sc else None
            d["slope"].append(s)
            d["elm"].append(e)
            rows.append([m["name"], k.id, k.label, k.atomic, s, e] +
                        d["v"][mi])
        if k.kind in PAIR_KINDS:
            # the Elmore change split by the arcs of each measure
            d["ea"] = []
            for m in spec["measures"]:
                sc = TIME_UNITS.get(m["unit"])
                d["ea"].append([elmore_pair(k, a) * sc if sc else None
                                for a in earcs.get(m["name"], [])])
        kn.append(d)
    pairs = []
    for k in knobs:
        if k.kind == "pc":
            pd = k.pair.as_dict(ctx)
            pd["knobs"] = dict((x.kind, x.id) for x in knobs
                               if x.pair is k.pair)
            pairs.append(pd)
    ver = []
    for p in points:
        if p.kind != "verify":
            continue
        e = {"name": os.path.basename(p.path), "path": p.path,
             "desc": scale_mod.describe(p.sc), "v": [], "sim": [],
             "elm": []}
        for m in spec["measures"]:
            v0 = base.get(m["name"])
            v = p.values.get(m["name"])
            e["v"].append(None if v is None or v0 is None else v - v0)
            e["sim"].append(None if v0 is None else _pred_sim(
                knobs, kv, ctx, p.sc, m["name"], v0))
            arcs = earcs.get(m["name"], [])
            sc = TIME_UNITS.get(m["unit"])
            e["elm"].append(_pred_elmore(arcs, ctx, p.sc) * sc
                            if arcs and sc else None)
        ver.append(e)
    st = {}
    for j in jobs:
        st[j.state] = st.get(j.state, 0) + 1
    failed = [{"job": j.name, "dir": j.dir, "error": j.error}
              for j in jobs if j.state == "failed"]
    data = {"ds": 0, "file": spec["path"], "runner": spec["runner"],
            "work": spec["work"], "factors": spec["factors"],
            "measures": meas, "knobs": kn, "verify": ver, "jobs": st,
            "pairs": pairs,
            "device_r": spec["device_r"] if spec["device"] else None,
            "failed": failed[:200], "nfailed": len(failed),
            "L": ctx.L}
    return data, rows


def pair_rows(data, mi):
    """Per net pair for measure mi: [pair, what, simulated, Elmore,
    Elmore by arc] for +10%: the pair, each side, the sum of the sides
    and pair - sum (what the coupling does beyond two capacitors to
    ground)."""
    by = dict((k["id"], k) for k in data["knobs"])
    g = 0.1
    out = []

    def val(k, key):
        v = k[key][mi] if k else None
        return None if v is None else v * g

    def ea(k):
        if not k or not k.get("ea"):
            return None
        return [None if v is None else v * g for v in k["ea"][mi]]

    def add(x, y, sign=1.0):
        # a difference of equal sums is 0, not rounding noise
        if x is None or y is None:
            return None
        v = x + sign * y
        return 0.0 if abs(v) <= 1e-9 * max(abs(x), abs(y)) else v
    for p in data.get("pairs", []):
        kc = by.get(p["knobs"].get("pc"))
        ka = by.get(p["knobs"].get("pa"))
        kb = by.get(p["knobs"].get("pb"))
        out.append([p["name"], "pair", val(kc, "slope"), val(kc, "elm"),
                    ea(kc)])
        if ka and kb:
            ra = [p["name"], "only " + p["nets"][0], val(ka, "slope"),
                  val(ka, "elm"), ea(ka)]
            rb = [p["name"], "only " + p["nets"][1], val(kb, "slope"),
                  val(kb, "elm"), ea(kb)]
            rs = [p["name"], "sum of the sides", add(ra[2], rb[2]),
                  add(ra[3], rb[3]), None]
            ri = [p["name"], "pair - sum of the sides",
                  add(out[-1][2], rs[2], -1.0), add(out[-1][3], rs[3], -1.0),
                  None]
            out.extend([ra, rb, rs, ri])
    return out


def write_csv(out, data, rows, prefix=""):
    """sim_knobs.csv, sim_pairs.csv, sim_verify.csv, sim_jobs.csv in
    out."""
    files = []
    p = os.path.join(out, prefix + "sim_measures.csv")
    with open(p, "w") as fh:
        fh.write("measure,deck,unit,measured,device_only,"
                 "measured_minus_device,elmore_of_arcs,arcs\n")
        for m in data["measures"]:
            b, d = m["base"], m.get("device")
            fh.write("%s,%s,%s,%s,%s,%s,%s,%s\n" % (
                _csv(m["name"]), _csv(m["deck"]), _csv(m["unit"]), _g(b),
                _g(d), _g(None if b is None or d is None else b - d),
                _g(m["elmore"]), _csv("; ".join(a["spec"]
                                                for a in m["arcs"]))))
    files.append(p)
    p = os.path.join(out, prefix + "sim_knobs.csv")
    nf = len(data["factors"])
    with open(p, "w") as fh:
        fh.write("measure,knob,label,atomic,sim_slope,elmore_slope,"
                 "sim_per_10pct,elmore_per_10pct,sim_over_elmore," +
                 ",".join("value_x%g" % f for f in data["factors"]) + "\n")
        for r in rows:
            m, kid, lab, at, s, e = r[:6]
            vals = r[6:6 + nf]
            g = 0.1
            fh.write("%s,%s,%s,%d,%s,%s,%s,%s,%s,%s\n" % (
                _csv(m), _csv(kid), _csv(lab), 1 if at else 0, _g(s), _g(e),
                _g(s * g if s is not None else None),
                _g(e * g if e is not None else None),
                _g(s / e if s is not None and e else None),
                ",".join(_g(v) for v in vals)))
    files.append(p)
    if data.get("pairs"):
        p = os.path.join(out, prefix + "sim_pairs.csv")
        with open(p, "w") as fh:
            fh.write("measure,pair,knob,sim_per_10pct,elmore_per_10pct,"
                     "elmore_by_arc\n")
            for mi, m in enumerate(data["measures"]):
                arcs = [a["spec"] for a in m["arcs"]]
                for r in pair_rows(data, mi):
                    fh.write("%s,%s,%s,%s,%s,%s\n" % (
                        _csv(m["name"]), _csv(r[0]), _csv(r[1]), _g(r[2]),
                        _g(r[3]), _csv("; ".join(
                            "%s %s" % (a, _g(v)) for a, v in
                            zip(arcs, r[4]))) if r[4] else ""))
        files.append(p)
    if data["verify"]:
        p = os.path.join(out, prefix + "sim_verify.csv")
        with open(p, "w") as fh:
            fh.write("whatif,measure,simulated_change,predicted_from_"
                     "simulations,predicted_elmore\n")
            for v in data["verify"]:
                for mi, m in enumerate(data["measures"]):
                    fh.write("%s,%s,%s,%s,%s\n" % (
                        _csv(v["name"]), _csv(m["name"]), _g(v["v"][mi]),
                        _g(v["sim"][mi]), _g(v["elm"][mi])))
        files.append(p)
    p = os.path.join(out, prefix + "sim_jobs.csv")
    with open(p, "w") as fh:
        fh.write("state,count\n")
        for k, v in sorted(data["jobs"].items()):
            fh.write("%s,%d\n" % (k, v))
        for f in data["failed"]:
            fh.write("failed,%s,%s\n" % (_csv(f["job"]), _csv(f["error"])))
    files.append(p)
    return files


def compare_table(sims):
    """The simulations of several netlists side by side: measures by
    name, knobs by label.  Returns (labels, rows) with rows = (measure,
    knob, atomic, [(sim, elmore) per netlist]): the change for +10%, and
    for knob "(measured)" the measured value and the Elmore delay of the
    arcs, "(device only)" the value with every R device_r and no C, and
    "(measured - device)" the delay the parasitics add next to the
    Elmore delay of the arcs."""
    labels = [s.get("label") or "ds%d" % s.get("ds", i)
              for i, s in enumerate(sims)]
    names = []
    for s in sims:
        for m in s["measures"]:
            if m["name"] not in names:
                names.append(m["name"])
    rows = []
    g = 0.1
    for name in names:
        mis = [next((i for i, m in enumerate(s["measures"])
                     if m["name"] == name), None) for s in sims]
        rows.append((name, "(measured)", True, [
            (None, None) if mi is None else
            (s["measures"][mi]["base"], s["measures"][mi]["elmore"])
            for s, mi in zip(sims, mis)]))
        if any(mi is not None and s["measures"][mi].get("device")
               is not None for s, mi in zip(sims, mis)):
            # the devices alone, and the delay the parasitics add (next
            # to the Elmore delay of the arcs, also the wires only)
            dv = [None if mi is None else s["measures"][mi].get("device")
                  for s, mi in zip(sims, mis)]
            rows.append((name, "(device only)", True,
                         [(d, None) for d in dv]))
            rows.append((name, "(measured - device)", True, [
                (None, None) if mi is None or d is None or
                s["measures"][mi]["base"] is None else
                (s["measures"][mi]["base"] - d,
                 s["measures"][mi]["elmore"])
                for s, mi, d in zip(sims, mis, dv)]))
        knobs = []
        for s in sims:
            for k in s["knobs"]:
                if (k["label"], k["atomic"]) not in knobs:
                    knobs.append((k["label"], k["atomic"]))
        for lab, at in knobs:
            vals = []
            for s, mi in zip(sims, mis):
                k = next((k for k in s["knobs"] if k["label"] == lab and
                          k["atomic"] == at), None)
                if k is None or mi is None:
                    vals.append((None, None))
                    continue
                sl, e = k["slope"][mi], k["elm"][mi]
                vals.append((None if sl is None else sl * g,
                             None if e is None else e * g))
            rows.append((name, lab, at, vals))
    return labels, rows


def write_compare_csv(out, sims, base=0):
    """sim_compare.csv: the knobs of every netlist side by side (change
    for +10%; the "(measured)" rows: the measured value and the Elmore
    delay of the arcs) and the difference of each netlist vs the base."""
    labels, rows = compare_table(sims)
    p = os.path.join(out, "sim_compare.csv")
    oth = [i for i in range(len(labels)) if i != base]
    with open(p, "w") as fh:
        fh.write("measure,knob,atomic," + ",".join(
            "%s_sim,%s_elmore" % (_csv(lb), _csv(lb)) for lb in labels) +
            "".join(",%s_sim_minus_%s" % (_csv(labels[i]),
                                          _csv(labels[base])) for i in oth) +
            "\n")
        for name, lab, at, vals in rows:
            b = vals[base][0]
            fh.write("%s,%s,%d,%s%s\n" % (
                _csv(name), _csv(lab), 1 if at else 0, ",".join(
                    "%s,%s" % (_g(s), _g(e)) for s, e in vals),
                "".join(",%s" % _g(None if vals[i][0] is None or b is None
                                   else vals[i][0] - b) for i in oth)))
    return [p]


def compare_lines(sims, base=0, top=8):
    """Summary text: the measured values, all R / all C +10% and the
    largest knobs of every netlist side by side."""
    labels, rows = compare_table(sims)
    w = max(12, max(len(lb) for lb in labels) + 2)
    out = ["", "SIMULATIONS SIDE BY SIDE (base %s; change for +10%%)" %
           labels[base]]
    names = []
    for r in rows:
        if r[0] not in names:
            names.append(r[0])
    for name in names:
        mr = [r for r in rows if r[0] == name]
        out.append("  %s" % name)
        out.append("    %-30s" % "" + "".join(
            ("%" + str(w) + "s") % lb[:w - 1] for lb in labels))
        big = [r for r in mr if not r[1].startswith("(") and r[1] not in (
            "all R", "all C")]
        big.sort(key=lambda r: -max(abs(v[0]) for v in r[3]
                                    if v[0] is not None)
                 if any(v[0] is not None for v in r[3]) else 0)
        show = [r for r in mr if r[1].startswith("(") or r[1] in (
            "all R", "all C")]
        for r in show + big[:top]:
            out.append("    %-30s" % r[1][:30] + "".join(
                ("%" + str(w) + "s") % _g(v[0]) if v[0] is not None
                else ("%" + str(w) + "s") % "-" for v in r[3]))
    return out


def _g(v):
    return "" if v is None else "%.6g" % v


def _csv(s):
    s = str(s)
    return '"' + s.replace('"', '""') + '"' if any(
        c in s for c in ',"\n') else s


def summary_lines(data):
    lab = data.get("label")
    out = ["", "SIMULATION%s (%s, %s)" % (
        " OF " + lab if lab else "", os.path.basename(data["file"]),
        data["runner"]),
           "  jobs: " + ", ".join("%d %s" % (v, k) for k, v in
                                  sorted(data["jobs"].items()))]
    for f in data["failed"][:10]:
        out.append("  FAILED %s: %s" % (f["job"], f["error"]))
    g = 0.1
    for mi, m in enumerate(data["measures"]):
        out.append("  %s (%s, %s): base %s %s%s" % (
            m["name"], m["deck"], ", ".join(a["spec"] for a in m["arcs"])
            or "no Elmore arc", _g(m["base"]), m["unit"],
            "; Elmore of the arcs %s %s" % (_g(m["elmore"]), m["unit"])
            if m["elmore"] is not None else ""))
        if m.get("device") is not None and m["base"] is not None:
            out.append("    device only %s %s, measured - device %s %s "
                       "(the delay the parasitics add)" % (
                           _g(m["device"]), m["unit"],
                           _g(m["base"] - m["device"]), m["unit"]))
        ks = [k for k in data["knobs"] if k["slope"][mi] is not None]
        ks.sort(key=lambda k: -abs(k["slope"][mi]))
        out.append("    %-34s %14s %14s" % ("knob (change at +10%)",
                                             "simulated", "Elmore"))
        for k in ks[:12]:
            e = k["elm"][mi]
            out.append("    %-34s %14s %14s" % (
                k["label"][:34], _g(k["slope"][mi] * g),
                _g(e * g) if e is not None else "-"))
    for p in data.get("pairs", []):
        out.append("  pair %s: %d capacitors, %s fF (%s <-> %s)" % (
            p["name"], p["n"], _g(p["c"]), ", ".join(p["a"][:4]),
            ", ".join(p["b"][:4])))
        for mi, m in enumerate(data["measures"]):
            arcs = [a["spec"] for a in m["arcs"]]
            for r in pair_rows(data, mi):
                if r[0] != p["name"]:
                    continue
                out.append("    %s %-26s simulated %10s  Elmore %10s%s" % (
                    m["name"], r[1][:26], _g(r[2]), _g(r[3]),
                    " (" + ", ".join("%s %s" % (a, _g(v)) for a, v in
                                     zip(arcs, r[4])) + ")"
                    if r[4] else ""))
    for v in data["verify"]:
        out.append("  what-if %s (%s):" % (v["name"], v["desc"]))
        for mi, m in enumerate(data["measures"]):
            out.append("    %s: simulated %s, predicted from the "
                       "simulations %s, Elmore %s" % (
                           m["name"], _g(v["v"][mi]), _g(v["sim"][mi]),
                           _g(v["elm"][mi])))
    return out
