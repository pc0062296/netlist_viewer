"""docs/elmore.txt from the Help tab of the page, and the example
settings file docs/sim_two_netlists.toml.

    python -m netlist_viewer.helpdoc        (from the program directory)

writes them again after a change of the Help tab (assets/template.html)
or of a setting; a test checks that the files are up to date."""

import io
import os
import re
import textwrap
from html import unescape

from . import config
from .viewer import HELP_PARAMS

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "assets", "template.html")
DOC = os.path.join(os.path.dirname(HERE), "docs", "elmore.txt")
SIM_EXAMPLE = os.path.join(os.path.dirname(HERE), "docs",
                           "sim_two_netlists.toml")
W = 76


def _text(h):
    h = re.sub(r"<[^>]+>", "", h)
    return unescape(" ".join(h.split()))


def text():
    """The text of docs/elmore.txt."""
    with io.open(TEMPLATE, encoding="ascii") as f:
        src = f.read()
    sec = src[src.index('<section id="thelp"'):]
    sec = sec[:sec.index("</section>")]
    cards = re.findall(r'<div class="card" id="h-(\w+)"><div class="ctitle">'
                       r'(.*?)</div>(.*?)</div>\s*(?=<div class="card"|'
                       r'</div>\s*$)', sec, re.S)
    out = ["netlist_viewer: how the delay is computed",
           "==========================================",
           "",
           "The same text as the Help tab of the page (index.html).  Units: "
           "ohm, fF,",
           "ps (1 ohm x 1 fF = 0.001 ps).",
           ""]
    for key, title, body in cards:
        title = _text(title)
        out += [title, "-" * len(title), ""]
        if key == "params":
            out.append("Settings used by these computations (values: "
                       "config/config.toml and")
            out.append("-c files; the page shows the values of its run):")
            out.append("")
            for k in HELP_PARAMS + ("layer_merge", "cap_groups",
                                    "process_sigma"):
                out.append(k)
                out += textwrap.wrap(config.setting_help(k), W,
                                     initial_indent="    ",
                                     subsequent_indent="    ")
            out.append("")
            continue
        for m in re.finditer(r"<pre>(.*?)</pre>|<p>(.*?)</p>|<ul>(.*?)</ul>",
                             body, re.S):
            if m.group(1) is not None:
                for line in unescape(m.group(1)).split("\n"):
                    out.append("    " + line.rstrip())
                out.append("")
            elif m.group(2) is not None:
                out += textwrap.wrap(_text(m.group(2)), W)
                out.append("")
            else:
                for li in re.findall(r"<li>(.*?)</li>", m.group(3), re.S):
                    out += textwrap.wrap(_text(li), W, initial_indent="  - ",
                                         subsequent_indent="    ")
                out.append("")
    return "\n".join(out).rstrip() + "\n"


def main():
    t = text()
    t.encode("ascii")
    with io.open(DOC, "w", encoding="ascii", newline="\n") as f:
        f.write(t)
    print("wrote %s (%d lines)" % (DOC, len(t.splitlines())))
    from .simrun import example_two_netlists
    t = example_two_netlists()
    t.encode("ascii")
    with io.open(SIM_EXAMPLE, "w", encoding="ascii", newline="\n") as f:
        f.write(t)
    print("wrote %s (%d lines)" % (SIM_EXAMPLE, len(t.splitlines())))


if __name__ == "__main__":
    main()
