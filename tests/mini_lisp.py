"""A tiny AutoLISP interpreter: runs the recipes in the AutoCAD guide without AutoCAD. Shapes made
with entmake land in `ents` (or in `blocks`), commands are recorded, and _.-HATCH / _.DIMLINEAR leave
a stand-in shape so (entlast) works the way it does in AutoCAD."""
import math
import re


class NoFunction(AssertionError):
    """AutoLISP's "no function definition": it also ends a script that is running."""


class Str(str):
    """A text (a plain str is a symbol)."""


def read_lisp(code: str) -> list:
    tokens = [t for t in re.findall(r';[^\n]*|"(?:\\.|[^"\\])*"|[()\']|[^\s()\'";]+', code) if t[0] != ";"]
    pos = 0

    def one():
        nonlocal pos
        t = tokens[pos]
        pos += 1
        if t == "(":
            out = []
            while tokens[pos] != ")":
                out.append(one())
            pos += 1
            return out
        if t == "'":
            return ["quote", one()]
        if t[0] == '"':
            return Str(re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), t[1:-1]))
        try:
            return int(t) if re.fullmatch(r"[+-]?\d+", t) else float(t)
        except ValueError:
            return t.lower()

    forms = []
    while pos < len(tokens):
        forms.append(one())
    return forms


class Pair(tuple):
    """A dotted pair."""


def quoted(x):
    if isinstance(x, list):
        if len(x) == 3 and x[1] == ".":
            return Pair((quoted(x[0]), quoted(x[2])))
        return [quoted(i) for i in x]
    return x


def true(v) -> bool:
    """Everything but nil is true in AutoLISP (0 and "" too)."""
    return v is not None and v is not False and v != []


def cdr(x):
    if isinstance(x, Pair):
        return x[1]
    return x[1:] or None if x else None


def cons(a, b):
    if b is None:
        return [a]
    return [a, *b] if isinstance(b, list) else Pair((a, b))


class Lisp:
    def __init__(self, ents=(), tables=None, sysvars=None):
        self.ents, self.blocks, self.open_block = [list(e) for e in ents], {}, None
        self.tables = {"LAYER": {"0"}, "BLOCK": set(), "DIMSTYLE": {"Standard"}, **(tables or {})}
        self.sysvars = {"DIMSTYLE": Str("Standard"), "AREA": 0.0, "WORLDUCS": 1, **(sysvars or {})}
        self.commands, self.vars, self.fns = [], {"t": True, "nil": None, "pi": math.pi}, {}

    def run(self, code: str):
        out = None
        for f in read_lisp(code):
            out = self.eval(f)
        return out

    def apply(self, fn, args):
        params, body = fn
        names = params[:params.index("/")] + params[params.index("/") + 1:] if "/" in params else params
        old = {n: self.vars.get(n) for n in names}
        real = params[:params.index("/")] if "/" in params else params
        assert len(real) == len(args), "too many or too few arguments"
        self.vars.update({n: None for n in names})
        self.vars.update(zip(real, args))
        out = None
        for f in body:
            out = self.eval(f)
        self.vars.update(old)
        return out

    def eval(self, x):
        if not isinstance(x, list):
            return x if isinstance(x, (Str, int, float)) else self.vars[x] if x in self.vars else self.fns.get(x)
        op, a = x[0], x[1:]
        special = getattr(self, "do_" + str(op).replace("-", "_"), None)
        if special:
            return special(a)
        if op in self.fns:
            return self.apply(self.fns[op], [self.eval(i) for i in a])
        fn = self.calls().get(op)
        if not fn:
            raise NoFunction(f"no function definition: {op}")
        return fn(*[self.eval(i) for i in a])

    # --- special forms
    def do_quote(self, a): return quoted(a[0])
    def do_function(self, a): return a[0]
    def do_and(self, a): return all(true(self.eval(i)) for i in a) or None

    def do_defun(self, a):
        self.fns[a[0]] = (a[1], a[2:])

    do_defun_q = do_defun

    def do_setq(self, a):
        assert len(a) % 2 == 0
        for k, v in zip(a[::2], a[1::2]):
            self.vars[k] = self.eval(v)
        return self.vars[a[-2]]

    def do_if(self, a):
        assert 2 <= len(a) <= 3
        return self.eval(a[1]) if true(self.eval(a[0])) else self.eval(a[2]) if len(a) > 2 else None

    def do_cond(self, a):
        for test, *body in a:
            hit = self.eval(test)
            if true(hit):
                for f in body:
                    hit = self.eval(f)
                return hit

    def do_progn(self, a):
        out = None
        for f in a:
            out = self.eval(f)
        return out

    def do_repeat(self, a):
        for _ in range(int(self.eval(a[0]))):
            out = self.do_progn(a[1:])
        return out

    def do_while(self, a):
        while true(self.eval(a[0])):
            self.do_progn(a[1:])

    def do_foreach(self, a):
        for v in self.eval(a[1]) or []:
            self.vars[a[0]] = v
            self.do_progn(a[2:])

    def do_mapcar(self, a):
        fn = self.eval(a[0])
        lists = [self.eval(i) or [] for i in a[1:]]
        return [self.apply((fn[1], fn[2:]), list(args)) for args in zip(*lists)]

    # --- ordinary functions
    def calls(self):
        def minus(first, *r): return first - sum(r) if r else -first

        def rtos(v, mode, prec): return Str(f"{v:.{prec}f}")

        def subst(new, old, lst): return [new if i == old else i for i in lst]
        return {
            "+": lambda *v: sum(v), "-": minus, "*": lambda *v: math.prod(v),
            "/": lambda n, d: n // d if isinstance(n, int) and isinstance(d, int) else n / d,
            "1+": lambda v: v + 1, "=": lambda p, q: p == q or None, "not": lambda v: not true(v) or None,
            "/=": lambda p, q: p != q or None, "equal": lambda p, q: p == q or None,
            "logand": lambda p, q: p & q, "strcase": lambda v: Str(v.upper()),
            "atof": lambda v: float(re.match(r"\s*[-+]?[\d.]*", v)[0] or 0),
            ">": lambda p, q: p > q or None, "<": lambda p, q: p < q or None,
            "list": lambda *v: list(v), "cons": cons, "car": lambda v: v[0] if v else None, "cdr": cdr,
            "cadr": lambda v: v[1], "last": lambda v: v[-1], "length": len,
            "append": lambda *v: [i for l in v for i in (l or [])], "member": lambda v, l: v in l or None,
            "assoc": lambda k, l: next((i for i in l or [] if i[0] == k), None), "subst": subst,
            "strcat": lambda *v: Str("".join(v)), "rtos": rtos,
            "polar": lambda p, g, d: [p[0] + d * math.cos(g), p[1] + d * math.sin(g), *p[2:]],
            "tblsearch": lambda t, n: n in self.tables[t] or None, "getvar": lambda n: self.sysvars[n],
            "setvar": lambda n, v: self.sysvars.__setitem__(n, v), "entmake": self.entmake,
            "entlast": lambda: self.ents[-1], "entget": lambda e: list(e), "entmod": self.entmod,
            "ssget": lambda *v: self.ents or None, "sslength": len, "ssname": lambda s, i: s[i],
            "command": self.command,
        }

    def entmod(self, data):
        # an entity is its own handle here; only the last one is ever changed by the recipes
        self.ents[-1][:] = data
        return data

    def entmake(self, data):
        kind, name = dict_get(data, 0), dict_get(data, 2)
        if kind == "LAYER":
            self.tables["LAYER"].add(name)
        elif kind == "BLOCK":
            assert self.open_block is None
            self.open_block, self.blocks[name] = name, []
        elif kind == "ENDBLK":
            self.tables["BLOCK"].add(self.open_block)
            self.open_block = None
        else:
            assert dict_get(data, 8) in self.tables["LAYER"], f"layer missing: {dict_get(data, 8)}"
            assert kind != "INSERT" or name in self.tables["BLOCK"]
            (self.blocks[self.open_block] if self.open_block else self.ents).append(list(data))
        return data

    def command(self, *c):
        assert self.open_block is None
        self.commands.append(c)
        if c[0] == "_.-HATCH":
            edge = c[c.index("_S", 3) + 1]
            self.ents.append([Pair((0, "HATCH")), Pair((8, "0")), Pair((2, c[2].lstrip("_"))), ("edge", edge)])
        elif c[0] == "_.DIMLINEAR":
            pts = c[2], c[4], c[6]
            self.ents.append([Pair((0, "DIMENSION")), Pair((8, "0")), Pair((3, self.sysvars["DIMSTYLE"])), ("pts", pts)])
        elif c[:2] == ("_.-DIMSTYLE", "_S"):
            self.tables["DIMSTYLE"].add(c[2])
            self.sysvars["DIMSTYLE"] = c[2]
        elif c[:2] == ("_.-DIMSTYLE", "_R"):
            assert c[2] in self.tables["DIMSTYLE"]
            self.sysvars["DIMSTYLE"] = c[2]
        elif c[:2] == ("_.AREA", "_O"):
            p = points(c[2])
            self.sysvars["AREA"] = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2


def dict_get(data, code):
    return next((i[1] for i in data if i[0] == code), None)


def points(e) -> list:
    return [list(i[1:]) for i in e if i[0] == 10 and isinstance(i, list)]
