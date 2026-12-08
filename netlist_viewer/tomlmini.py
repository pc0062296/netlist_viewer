"""Minimal TOML reader and writer for the settings file.

Python 3.11 has tomllib; this module keeps the program running on 3.8
without extra packages.  Supported: comments, bare / quoted / dotted
keys, [tables], [[arrays of tables]], basic and literal strings (also
multi-line), integers (also 0x / 0o / 0b and _ separators), floats (also
inf and nan), booleans, arrays (multi-line, trailing comma) and inline
tables (also over several lines).  Dates and times are not supported.

    loads(text, source="file") -> dict      (TomlError with line number)
    dump_value(v) -> TOML text of a value
    dump_key(k)   -> a key, quoted when needed
"""

import math
import re


class TomlError(ValueError):
    def __init__(self, msg, line=None, source=None):
        self.msg = msg
        self.line = line
        self.source = source
        where = source or "TOML"
        if line is not None:
            where += " line %d" % line
        ValueError.__init__(self, "%s: %s" % (where, msg))


_BARE = re.compile(r"[A-Za-z0-9_-]+")
_TOKEN = re.compile(r"[0-9A-Za-z_+.:-]+")
_DEC = re.compile(r"[+-]?(?:0|[1-9](?:_?[0-9])*)")
_FLOAT = re.compile(
    r"[+-]?(?:0|[1-9](?:_?[0-9])*)"
    r"(?:\.[0-9](?:_?[0-9])*)?"
    r"(?:[eE][+-]?[0-9](?:_?[0-9])*)?")
_HEX = re.compile(r"0x[0-9A-Fa-f](?:_?[0-9A-Fa-f])*")
_OCT = re.compile(r"0o[0-7](?:_?[0-7])*")
_BIN = re.compile(r"0b[01](?:_?[01])*")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}:\d{2}")
_ESC = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r",
        '"': '"', "\\": "\\", "e": "\x1b"}


def loads(text, source=None):
    if text.startswith("\ufeff"):
        text = text[1:]
    return _Parser(text.replace("\r\n", "\n"), source).parse()


class _Parser(object):
    def __init__(self, text, source):
        self.s = text
        self.n = len(text)
        self.i = 0
        self.source = source

    # ---- helpers -------------------------------------------------------
    def error(self, msg, pos=None):
        pos = self.i if pos is None else pos
        raise TomlError(msg, self.s.count("\n", 0, pos) + 1, self.source)

    def peek(self):
        return self.s[self.i:self.i + 1]

    def ws(self):
        while self.i < self.n and self.s[self.i] in " \t":
            self.i += 1

    def comment(self):
        if self.i < self.n and self.s[self.i] == "#":
            j = self.s.find("\n", self.i)
            self.i = self.n if j < 0 else j

    def ws_nl(self):
        """Spaces, newlines and comments."""
        while self.i < self.n:
            c = self.s[self.i]
            if c in " \t\n":
                self.i += 1
            elif c == "#":
                self.comment()
            else:
                break

    def eol(self):
        """Only a comment may follow until the end of the line."""
        self.ws()
        self.comment()
        if self.i < self.n:
            if self.s[self.i] != "\n":
                self.error("unexpected %r after the value (one setting "
                           "per line; strings need quotes)" % self.s[self.i])
            self.i += 1

    # ---- document -------------------------------------------------------
    def parse(self):
        root = {}
        cur = root
        headers = set()
        while True:
            self.ws_nl()
            if self.i >= self.n:
                return root
            start = self.i
            if self.s.startswith("[[", self.i):
                self.i += 2
                keys = self.key()
                if not self.s.startswith("]]", self.i):
                    self.error("expected ']]' to close the table header")
                self.i += 2
                parent = self.walk(root, keys[:-1], start)
                lst = parent.setdefault(keys[-1], [])
                if not isinstance(lst, list):
                    self.error("[[%s]]: %s is already a value" % (
                        ".".join(keys), keys[-1]), start)
                cur = {}
                lst.append(cur)
                self.eol()
            elif self.s[self.i] == "[":
                self.i += 1
                keys = self.key()
                if self.peek() != "]":
                    self.error("expected ']' to close the table header")
                self.i += 1
                cur = self.walk(root, keys, start)
                if id(cur) in headers:
                    self.error("table [%s] is defined twice" %
                               ".".join(keys), start)
                headers.add(id(cur))
                self.eol()
            else:
                keys = self.key()
                if self.peek() != "=":
                    self.error("expected '=' after %s" % ".".join(keys))
                self.i += 1
                self.ws()
                v = self.value()
                self.put(cur, keys, v, start)
                self.eol()

    def walk(self, tbl, keys, pos):
        for k in keys:
            nxt = tbl.setdefault(k, {})
            if isinstance(nxt, list) and nxt and isinstance(nxt[-1], dict):
                nxt = nxt[-1]
            if not isinstance(nxt, dict):
                self.error("%s is already a value, not a table" % k, pos)
            tbl = nxt
        return tbl

    def put(self, tbl, keys, v, pos):
        t = self.walk(tbl, keys[:-1], pos)
        if keys[-1] in t:
            self.error("%s is set twice" % ".".join(keys), pos)
        t[keys[-1]] = v

    def key(self):
        parts = []
        while True:
            self.ws()
            c = self.peek()
            if c == '"':
                parts.append(self.basic())
            elif c == "'":
                parts.append(self.literal())
            else:
                m = _BARE.match(self.s, self.i)
                if not m:
                    self.error("expected a setting name, found %s" % (
                        repr(c) if c and c != "\n" else "end of line"))
                parts.append(m.group())
                self.i = m.end()
            self.ws()
            if self.peek() != ".":
                return parts
            self.i += 1

    # ---- values ---------------------------------------------------------
    def value(self):
        c = self.peek()
        if c in ("", "\n", "#"):
            self.error("missing value after '='")
        if c == '"':
            if self.s.startswith('"""', self.i):
                return self.ml_basic()
            return self.basic()
        if c == "'":
            if self.s.startswith("'''", self.i):
                return self.ml_literal()
            return self.literal()
        if c == "[":
            return self.array()
        if c == "{":
            return self.table()
        m = _TOKEN.match(self.s, self.i)
        if not m:
            self.error("invalid value starting with %r" % c)
        t = m.group()
        start = self.i
        self.i = m.end()
        if t == "true":
            return True
        if t == "false":
            return False
        if t in ("inf", "+inf", "-inf", "nan", "+nan", "-nan"):
            return float(t)
        if _HEX.fullmatch(t):
            return int(t[2:].replace("_", ""), 16)
        if _OCT.fullmatch(t):
            return int(t[2:].replace("_", ""), 8)
        if _BIN.fullmatch(t):
            return int(t[2:].replace("_", ""), 2)
        if _DEC.fullmatch(t):
            return int(t.replace("_", ""))
        if _FLOAT.fullmatch(t):
            return float(t.replace("_", ""))
        if _DATE.match(t):
            self.error("dates and times are not supported", start)
        if t.lower() in ("true", "false"):
            self.error("write %s in lower case" % t.lower(), start)
        self.error("invalid value %r (text needs quotes: \"%s\", a "
                   "regular expression single quotes: '%s')" % (t, t, t),
                   start)

    def escape(self):
        """At a backslash in a basic string."""
        pos = self.i
        e = self.s[self.i + 1:self.i + 2]
        if e in _ESC:
            self.i += 2
            return _ESC[e]
        if e in ("u", "U"):
            k = 4 if e == "u" else 8
            h = self.s[self.i + 2:self.i + 2 + k]
            if len(h) == k and re.fullmatch(r"[0-9A-Fa-f]+", h):
                self.i += 2 + k
                return chr(int(h, 16))
        self.error("invalid escape \\%s in a \"...\" string (for regular "
                   "expressions use single quotes '...', where a "
                   "backslash is kept as typed)" % e, pos)

    def basic(self):
        start = self.i
        self.i += 1
        out = []
        while True:
            c = self.peek()
            if c in ("", "\n"):
                self.error("string not closed with \"", start)
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\":
                out.append(self.escape())
            else:
                out.append(c)
                self.i += 1

    def ml_basic(self):
        start = self.i
        self.i += 3
        if self.peek() == "\n":
            self.i += 1
        out = []
        while True:
            if self.i >= self.n:
                self.error('string not closed with """', start)
            if self.s.startswith('"""', self.i):
                q = 3
                while q < 5 and self.s[self.i + q:self.i + q + 1] == '"':
                    q += 1
                out.append('"' * (q - 3))
                self.i += q
                return "".join(out)
            c = self.s[self.i]
            if c == "\\":
                m = re.compile(r"\\[ \t]*\n[ \t\n]*").match(self.s, self.i)
                if m:
                    self.i = m.end()
                    continue
                out.append(self.escape())
            else:
                out.append(c)
                self.i += 1

    def literal(self):
        start = self.i
        j = self.s.find("'", self.i + 1)
        nl = self.s.find("\n", self.i + 1)
        if j < 0 or (0 <= nl < j):
            self.error("string not closed with '", start)
        self.i = j + 1
        return self.s[start + 1:j]

    def ml_literal(self):
        start = self.i
        b = self.i + 3
        if self.s[b:b + 1] == "\n":
            b += 1
        j = self.s.find("'''", b)
        if j < 0:
            self.error("string not closed with '''", start)
        q = 3
        while q < 5 and self.s[j + q:j + q + 1] == "'":
            q += 1
        self.i = j + q
        return self.s[b:j + q - 3]

    def array(self):
        start = self.i
        self.i += 1
        out = []
        while True:
            self.ws_nl()
            if self.i >= self.n:
                self.error("list not closed with ']'", start)
            if self.peek() == "]":
                self.i += 1
                return out
            out.append(self.value())
            self.ws_nl()
            c = self.peek()
            if c == ",":
                self.i += 1
            elif c == "]":
                self.i += 1
                return out
            elif c == "":
                self.error("list not closed with ']'", start)
            else:
                self.error("expected ',' or ']' in the list, found %r" % c)

    def table(self):
        start = self.i
        self.i += 1
        out = {}
        while True:
            self.ws_nl()
            if self.i >= self.n:
                self.error("table not closed with '}'", start)
            if self.peek() == "}":
                self.i += 1
                return out
            pos = self.i
            keys = self.key()
            if self.peek() != "=":
                self.error("expected '=' after %s" % ".".join(keys))
            self.i += 1
            self.ws()
            self.put(out, keys, self.value(), pos)
            self.ws_nl()
            c = self.peek()
            if c == ",":
                self.i += 1
            elif c == "}":
                self.i += 1
                return out
            else:
                self.error("expected ',' or '}' in the table, found %r" % (
                    c or "end of file"))


# ---- writer -------------------------------------------------------------
def _basic_quote(s):
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif o < 32 or o == 127:
            out.append("\\u%04X" % o)
        elif o > 126:
            out.append("\\u%04X" % o if o < 0x10000 else "\\U%08X" % o)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def dump_string(s):
    """A string: '...' (backslashes kept as typed) when it has a
    backslash and no quote or special character, else "..."."""
    plain = all(32 <= ord(ch) <= 126 for ch in s)
    if "\\" in s and "'" not in s and plain:
        return "'" + s + "'"
    return _basic_quote(s)


def dump_key(k):
    """A key; with a backslash (a regex key) in single quotes when it
    can be written that way."""
    k = str(k)
    if _BARE.fullmatch(k):
        return k
    if "\\" in k and "'" not in k and \
            all(32 <= ord(ch) <= 126 for ch in k):
        return "'" + k + "'"
    return _basic_quote(k)


def dump_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        return repr(v)
    if isinstance(v, str):
        return dump_string(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(dump_value(x) for x in v) + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        return "{ " + ", ".join("%s = %s" % (dump_key(k), dump_value(x))
                                for k, x in v.items()) + " }"
    if v is None:
        raise TypeError("TOML has no null value")
    return dump_string(str(v))
