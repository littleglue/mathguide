"""A small, tolerant LaTeX-math parser that renders to Unicode text.

Tkinter can only show plain text, so instead of trying to fake typesetting we
parse the common subset of math commands into a tiny AST and render it in a
linear but unambiguous form: fractions use ``/`` with parentheses when needed,
scripts use Unicode where available, matrices become bracketed rows, and
integrals/sums keep their limits as ``∫₀¹`` / ``∑_{n=1}^∞`` style.

It never raises: unknown commands degrade to their bare name so the reader
still sees something sensible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

# ---------------------------------------------------------------- glyph maps
SYMBOLS: dict[str, str] = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ",
    "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "ϕ",
    "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ",
    "Omega": "Ω",
    "cdot": "·", "times": "×", "div": "÷", "pm": "±", "mp": "∓",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "equiv": "≡", "cong": "≅", "sim": "∼", "simeq": "≃",
    "propto": "∝", "ll": "≪", "gg": "≫", "infty": "∞", "partial": "∂",
    "nabla": "∇", "forall": "∀", "exists": "∃", "nexists": "∄",
    "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆",
    "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩", "setminus": "∖",
    "emptyset": "∅", "varnothing": "∅", "therefore": "∴", "because": "∵",
    "to": "→", "rightarrow": "→", "longrightarrow": "→", "leftarrow": "←",
    "leftrightarrow": "↔", "longleftrightarrow": "↔", "Rightarrow": "⇒",
    "Leftarrow": "⇐", "Leftrightarrow": "⇔", "implies": "⇒", "iff": "⇔",
    "mapsto": "↦", "uparrow": "↑", "downarrow": "↓", "nearrow": "↗",
    "searrow": "↘", "sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫",
    "iint": "∬", "iiint": "∭", "oint": "∮", "angle": "∠", "perp": "⊥",
    "parallel": "∥", "triangle": "△", "circ": "∘", "dagger": "†", "ell": "ℓ",
    "hbar": "ℏ", "aleph": "ℵ", "prime": "′", "degree": "°", "ast": "∗",
    "star": "⋆", "oplus": "⊕", "otimes": "⊗", "odot": "⊙", "langle": "⟨",
    "rangle": "⟩", "lceil": "⌈", "rceil": "⌉", "lfloor": "⌊", "rfloor": "⌋",
    "vert": "|", "Vert": "‖", "mid": "|", "colon": ":", "neg": "¬", "lnot": "¬",
    "land": "∧", "wedge": "∧", "lor": "∨", "vee": "∨", "top": "⊤", "bot": "⊥",
    "models": "⊨", "vdash": "⊢", "ldots": "…", "cdots": "⋯", "dots": "…",
    "vdots": "⋮", "ddots": "⋱", "dotsc": "…", "sqsubset": "⊏",
    "sqsubseteq": "⊑", "nmid": "∤", "mid": "|", "triangleq": "≜",
}

FUNCTIONS = {
    "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh", "coth", "log", "ln", "lg", "exp", "lim", "sup",
    "inf", "max", "min", "det", "dim", "ker", "gcd", "lcm", "arg", "deg",
    "Pr", "mod", "bmod",
}

# AMS symbols that used to leak as bare command names ("bigcap", "bigcup", …).
SYMBOLS.update({
    "bigcap": "⋂", "bigcup": "⋃", "bigoplus": "⨁", "bigotimes": "⨂",
    "bigodot": "⨀", "bigvee": "⋁", "bigwedge": "⋀", "bigsqcup": "⨆",
    "biguplus": "⨄", "coprod": "∐", "amalg": "⨿", "wr": "≀",
    "diamond": "⋄", "square": "□", "blacksquare": "■", "checkmark": "✓",
    "lVert": "‖", "rVert": "‖", "lvert": "|", "rvert": "|",
    "lAngle": "⟪", "rAngle": "⟫", "langle": "⟨", "rangle": "⟩",
    "leqslant": "⩽", "geqslant": "⩾", "leqq": "≦", "geqq": "≧",
    "lneqq": "≨", "gneqq": "≩", "lneq": "⪇", "gneq": "⪈",
    "lesssim": "≲", "gtrsim": "≳", "lessgtr": "≶", "gtrless": "≷",
    "prec": "≺", "succ": "≻", "preceq": "≼", "succeq": "≽",
    "asymp": "≍", "doteq": "≐", "fallingdotseq": "≒", "risingdotseq": "≓",
    "eqcirc": "≖", "circeq": "≗", "bumpeq": "≏", "Bumpeq": "≎",
    "subsetneq": "⊊", "supsetneq": "⊋", "nsubseteq": "⊈", "nsupseteq": "⊉",
    "Subset": "⋐", "Supset": "⋑", "Join": "⋈", "bowtie": "⋈",
    "nmid": "∤", "nparallel": "∦", "nleq": "≰", "ngeq": "≱",
    "nless": "≮", "ngtr": "≯", "nsim": "≁", "ncong": "≇", "nequiv": "≢",
    "setminus": "∖", "smallsetminus": "∖", "backslash": "∖",
    "sphericalangle": "∢", "measuredangle": "∡", "mho": "℧", "eth": "ð",
    "hslash": "ℏ", "imath": "ı", "jmath": "ȷ",
    "diagup": "╱", "diagdown": "╲", "vartriangle": "△", "triangledown": "▽",
    "triangleleft": "◁", "triangleright": "▷", "square": "□",
    "because": "∵", "therefore": "∴", "eqslantless": "⪕", "eqslantgtr": "⪖",
    "lg": "lg", "arccot": "arccot", "coth": "coth", "sech": "sech",
    "csch": "csch", "ulcorner": "⌜", "urcorner": "⌝", "llcorner": "⌞",
    "lrcorner": "⌟", "S": "§", "P": "¶", "copyright": "©",
    "xrightarrow": "→", "xleftarrow": "←", "xRightarrow": "⇒",
    "xLeftarrow": "⇐", "xleftrightarrow": "↔", "xLeftrightarrow": "⇔",
    "hookrightarrow": "↪", "hookleftarrow": "↩", "twoheadrightarrow": "↠",
    "rightsquigarrow": "⇝", "leadsto": "⇝", "nrightarrow": "↛",
    "nRightarrow": "⇏", "curvearrowright": "↷", "curvearrowleft": "↶",
    "circlearrowright": "↻", "circlearrowleft": "↺", "looparrowright": "↬",
    "Rrightarrow": "⇛", "Lleftarrow": "⇚", "multimap": "⊸",
    "intercal": "⊺", "smallfrown": "⌢", "smallsmile": "⌣",
    "vartriangleleft": "⊲", "vartriangleright": "⊳", "ntriangleleft": "⋪",
    "ntriangleright": "⋫", "boxplus": "⊞", "boxminus": "⊟", "boxtimes": "⊠",
    "boxdot": "⊡", "divideontimes": "⋇", "ltimes": "⋉", "rtimes": "⋊",
    "leftthreetimes": "⋋", "rightthreetimes": "⋌", "curlywedge": "⋏",
    "curlyvee": "⋎", "pitchfork": "⋔", "therefore": "∴",
})

# \not followed by one of these renders the "slashed" symbol.
_NEGATED = {
    "=": "≠", "∈": "∉", "∋": "∌", "⊂": "⊄", "⊃": "⊅", "≤": "≰",
    "≥": "≱", "⊆": "⊈", "⊇": "⊉", "≡": "≢", "∼": "≁", "≈": "≉",
    "∥": "∦", "⊢": "⊬", "⊨": "⊭", "<": "≮", ">": "≯", "≺": "⊀",
    "≻": "⊁", "∣": "∤", "⊑": "⋢", "⊒": "⋣",
}

# Arrows that take a label: ``\xrightarrow{f}`` -> ``→ f``.
_XARROWS = {
    "xrightarrow": "→", "xleftarrow": "←", "xRightarrow": "⇒",
    "xLeftarrow": "⇐", "xleftrightarrow": "↔", "xLeftrightarrow": "⇔",
}

SPACING = {
    ",": " ", ";": " ", ":": " ", "!": "", " ": " ", "quad": "  ",
    "qquad": "    ", "enspace": " ", "thinspace": " ", "hspace": "",
    "vspace": "", "limits": "", "nolimits": "",
}

MATHBB = {
    "R": "ℝ", "N": "ℕ", "Z": "ℤ", "Q": "ℚ", "C": "ℂ", "P": "ℙ", "H": "ℍ",
}

SUPERSCRIPT = {
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶",
    "7": "⁷", "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽",
    ")": "⁾", "n": "ⁿ", "i": "ⁱ", "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ",
    "e": "ᵉ", "f": "ᶠ", "g": "ᵍ", "h": "ʰ", "j": "ʲ", "k": "ᵏ", "l": "ˡ",
    "m": "ᵐ", "o": "ᵒ", "p": "ᵖ", "r": "ʳ", "s": "ˢ", "t": "ᵗ", "u": "ᵘ",
    "v": "ᵛ", "w": "ʷ", "x": "ˣ", "y": "ʸ", "z": "ᶻ", "'": "′", "′": "′",
    "T": "ᵀ",
}
SUBSCRIPT = {
    "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆",
    "7": "₇", "8": "₈", "9": "₉", "+": "₊", "-": "₋", "=": "₌", "(": "₍",
    ")": "₎", "a": "ₐ", "e": "ₑ", "h": "ₕ", "i": "ᵢ", "j": "ⱼ", "k": "ₖ",
    "l": "ₗ", "m": "ₘ", "n": "ₙ", "o": "ₒ", "p": "ₚ", "r": "ᵣ", "s": "ₛ",
    "t": "ₜ", "u": "ᵤ", "v": "ᵥ", "x": "ₓ",
}

BIG_OPS = {"∑", "∏", "∐", "∫", "∬", "∭", "∮", "lim", "sup", "inf", "max", "min", "liminf", "limsup"}

ACCENTS = {
    "overline": "‾", "underline": "_", "bar": "‾", "hat": "̂", "widehat": "̂",
    "tilde": "̃", "widetilde": "̃", "vec": "⃗", "dot": "̇", "ddot": "̈",
    "check": "̌", "breve": "̆",
}


# ------------------------------------------------------------------- AST
@dataclass
class Atom:
    text: str  # already-rendered plain text


@dataclass
class Seq:
    items: list = field(default_factory=list)


@dataclass
class Script:
    base: object
    sup: object | None = None
    sub: object | None = None


@dataclass
class Frac:
    num: object
    den: object


@dataclass
class Sqrt:
    body: object
    index: object | None = None


@dataclass
class Group:
    body: object
    delim: str = "{"


class ParseError(Exception):
    pass


class Parser:
    def __init__(self, src: str) -> None:
        self.src = src or ""
        self.i = 0

    # -- utilities ------------------------------------------------------
    def peek(self) -> str:
        return self.src[self.i] if self.i < len(self.src) else ""

    def skip_ws(self) -> None:
        while self.i < len(self.src) and self.src[self.i] in " \t\n\r":
            self.i += 1

    def parse(self) -> Seq:
        seq = self.parse_seq(stop="")
        return seq

    def parse_seq(self, stop: str) -> Seq:
        items: list = []
        while self.i < len(self.src):
            ch = self.src[self.i]
            if stop and ch in stop:
                break
            if ch in " \t\n\r":
                self.i += 1
                # Collapse runs of whitespace into a single separator.
                if items and not (isinstance(items[-1], Atom) and items[-1].text.endswith(" ")):
                    items.append(Atom(" "))
                continue
            node = self.parse_atom()
            if node is None:
                continue
            # Attach ^ / _ scripts, allowing whitespace between base and script.
            while True:
                save = self.i
                self.skip_ws()
                if self.peek() in ("^", "_"):
                    mark = self.peek()
                    self.i += 1
                    arg = self.parse_script_arg()
                    if isinstance(node, Script):
                        if mark == "^":
                            node.sup = arg
                        else:
                            node.sub = arg
                    else:
                        node = Script(node, arg if mark == "^" else None,
                                      arg if mark == "_" else None)
                else:
                    self.i = save
                    break
            items.append(node)
        return Seq(items)

    def parse_script_arg(self) -> object:
        self.skip_ws()
        ch = self.peek()
        if not ch:
            return Atom("")
        if ch == "{":
            return self.parse_braced()
        if ch == "\\":
            return self.parse_command()
        self.i += 1
        return Atom(ch)

    def parse_braced(self) -> object:
        assert self.peek() == "{"
        self.i += 1
        seq = self.parse_seq(stop="}")
        if self.peek() == "}":
            self.i += 1
        return seq

    def parse_atom(self) -> object | None:
        ch = self.peek()
        if ch == "{":
            return self.parse_braced()
        if ch == "}":
            self.i += 1
            return None
        if ch == "\\":
            return self.parse_command()
        if ch == "&":
            self.i += 1
            return Atom("  ")
        self.i += 1
        if ch == "~":
            return Atom(" ")
        if ch == "'":
            return Atom("′")
        if ch == "$":
            return None
        return Atom(ch)

    def parse_command(self) -> object:
        self.i += 1  # backslash
        start = self.i
        while self.i < len(self.src) and self.src[self.i].isalpha():
            self.i += 1
        name = self.src[start : self.i]
        if not name:
            nxt = self.peek()
            self.i += 1
            if nxt == "\\":
                return Atom("\n")
            return Atom({"\\": " ", "{": "{", "}": "}", "%": "%", "$": "$",
                         "&": "&", "#": "#", "_": "_", ",": " ", ";": " ",
                         "!": "", " ": " "}.get(nxt, nxt))

        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            num = self.parse_group_arg()
            den = self.parse_group_arg(required=True)
            return Frac(num, den)
        if name == "binom":
            top = self.parse_group_arg()
            bottom = self.parse_group_arg(required=True)
            return Frac(top, bottom, )
        if name == "sqrt":
            self.skip_ws()
            index = None
            if self.peek() == "[":
                end = self.src.find("]", self.i)
                if end != -1:
                    index = Parser(self.src[self.i + 1 : end]).parse()
                    self.i = end + 1
            body = self.parse_group_arg()
            return Sqrt(body, index)
        if name == "not":
            # ``\not\in`` / ``\not=`` -> the slashed symbol.
            self.skip_ws()
            if self.peek() == "\\":
                save = self.i
                node = self.parse_command()
                text = node.text if isinstance(node, Atom) else ""
                if text in _NEGATED:
                    return Atom(_NEGATED[text])
                if text:
                    return Atom(_NEGATED["="] + text)
                self.i = save
                return Atom("≠")
            ch = self.peek()
            if ch:
                self.i += 1
                return Atom(_NEGATED.get(ch, "≠" + ch))
            return Atom("≠")
        if name == "operatorname":
            # ``\operatorname*{arg max}`` must not leak the star.
            if self.peek() == "*":
                self.i += 1
            return self.parse_group_arg()
        if name in ("overset", "stackrel", "underset"):
            top = self.parse_group_arg()
            bottom = self.parse_group_arg(required=True)
            if name == "underset":
                return Seq([bottom, Atom("("), Atom(_render(top)), Atom(")")])
            return Seq([bottom, Atom("("), Atom(_render(top)), Atom(")")])
        if name in _XARROWS:
            label = self.parse_group_arg()
            body = _render(label)
            return Seq([Atom(_XARROWS[name]), Atom(" "), Atom(body)] if body else [Atom(_XARROWS[name])])
        if name in ACCENTS:
            body = self.parse_group_arg()
            return Seq([body, Atom(ACCENTS[name])])
        if name in ("text", "textbf", "textit", "textrm", "mathrm", "mathbf",
                    "mathit", "mathsf", "mathtt", "operatorname", "mbox",
                    "textnormal", "mathcal", "mathfrak", "boldsymbol", "bm"):
            body = self.parse_group_arg()
            if name == "mathbb":
                pass
            return body
        if name == "mathbb":
            raw = self._raw_group()
            return Atom(MATHBB.get(raw.strip(), raw))
        if name in ("left", "right", "big", "Big", "bigg", "Bigg", "bigl",
                    "bigr", "Bigl", "Bigr", "middle"):
            self.skip_ws()
            ch = self.peek()
            if ch == ".":
                self.i += 1
                return None
            if ch == "\\":
                return self.parse_command()
            self.i += 1
            return Atom(ch)
        if name in ("label", "ref", "eqref", "cite", "tag", "hspace", "vspace",
                    "phantom", "color", "textcolor", "cline"):
            self.skip_ws()
            if self.peek() == "{":
                self.parse_braced()
            return None
        if name in ("quad", "qquad", "enspace", "thinspace") or name in SPACING:
            return Atom(SPACING.get(name, " "))
        if name in ("begin", "end"):
            raw = self._raw_group()
            return self._environment(name, raw)
        if name in SYMBOLS:
            return Atom(SYMBOLS[name])
        if name in FUNCTIONS:
            # keep a following space so \lim x^n reads well
            return Atom(name)
        if name in ("nonumber", "notag", "displaystyle", "textstyle",
                    "scriptstyle", "limits", "nolimits", "mathstrut", "strut",
                    "!nospace"):
            return None
        # Unknown command: show the bare name.
        return Atom(name)

    def _raw_group(self) -> str:
        self.skip_ws()
        if self.peek() != "{":
            return ""
        saved = self.i
        depth = 0
        i = self.i
        while i < len(self.src):
            ch = self.src[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    raw = self.src[saved + 1 : i]
                    self.i = i + 1
                    return raw
            i += 1
        self.i = len(self.src)
        return self.src[saved + 1 :]

    def parse_group_arg(self, required: bool = False) -> object:
        self.skip_ws()
        if self.peek() == "{":
            return self.parse_braced()
        if self.peek() == "\\":
            return self.parse_command()
        if not self.peek():
            return Atom("")
        ch = self.peek()
        self.i += 1
        return Atom(ch)

    def _environment(self, which: str, name: str) -> object:
        """Consume until the matching \\end{name} and render the environment."""
        end_token = f"\\end{{{name}}}"
        end = self.src.find(end_token, self.i)
        if end == -1:
            body = self.src[self.i :]
            self.i = len(self.src)
        else:
            body = self.src[self.i : end]
            self.i = end + len(end_token)
        if which == "end":
            return None
        return EnvRenderer.render(name, body)


class EnvRenderer:
    """Turn matrix / cases / aligned bodies into multi-line plain text."""

    @staticmethod
    def render(name: str, body: str) -> Atom:
        rows = [r for r in body.split("\\\\") if r.strip()]
        cleaned: list[list[str]] = []
        for row in rows:
            row = row.replace("&", "  ")
            row = row.replace("\\hline", "").strip()
            row = row.strip()
            if not row:
                continue
            cells = [c.strip() for c in row.split("  ") if c.strip()]
            cleaned.append(cells)
        if not cleaned:
            return Atom("")
        if name in ("matrix", "smallmatrix", "array", "pmatrix", "bmatrix",
                    "vmatrix", "Vmatrix", "cases", "dcases", "rcases"):
            lines = ["  ".join(cells) for cells in cleaned]
            if name == "bmatrix":
                open_b, close_b = "[", "]"
            elif name == "pmatrix":
                open_b, close_b = "(", ")"
            elif name == "vmatrix":
                open_b, close_b = "|", "|"
            elif name in ("cases", "dcases", "rcases"):
                open_b, close_b = "{", ""
            else:
                open_b, close_b = "[", "]"
            if len(lines) == 1:
                return Atom(f"{open_b}{lines[0]}{close_b}")
            width = max(len(x) for x in lines)
            rendered = [f"{open_b}{line.ljust(width)}{close_b}" for line in lines]
            return Atom("\n" + "\n".join(rendered))
        # aligned / gather: render each row as its own line.
        lines = ["  ".join(cells) for cells in cleaned]
        return Atom("\n" + "\n".join(lines))


# ------------------------------------------------------------------ render
def _render(node: object, top: bool = False) -> str:
    if node is None:
        return ""
    if isinstance(node, Atom):
        return node.text
    if isinstance(node, Seq):
        return "".join(_render(x, top) for x in node.items)
    if isinstance(node, Group):
        return _render(node.body, top)
    if isinstance(node, Frac):
        num = _render(node.num)
        den = _render(node.den)
        if _low_precedence(num):
            num = f"({num})"
        if _low_precedence(den):
            den = f"({den})"
        frac = f"{num}/{den}"
        return frac if top else f"({frac})"
    if isinstance(node, Sqrt):
        body = _render(node.body)
        if len(body) <= 1 or body.replace(".", "").isalnum():
            core = f"√{body}"
        else:
            core = f"√({body})"
        if node.index is not None:
            return f"{_render(node.index)}{core}"
        return core
    if isinstance(node, Script):
        base = _render(node.base)
        sup = _render(node.sup) if node.sup is not None else ""
        sub = _render(node.sub) if node.sub is not None else ""
        out = base
        if sub:
            out += _script_text(sub, SUBSCRIPT, "_")
        if sup:
            out += _script_text(sup, SUPERSCRIPT, "^")
        return out
    return str(node)


def _low_precedence(text: str) -> bool:
    """True when ``text`` has a top-level +/- (so a fraction needs parens)."""
    depth = 0
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and ch in "+-±∓":
            if ch == "-" and text.startswith("-"):
                continue
            return True
    return False


def _script_text(text: str, table: dict[str, str], marker: str) -> str:
    text = text.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] in "+-" and text[1] in table:
        return table[text[0]] + table[text[1]]
    if all(ch in table for ch in text) and 1 <= len(text) <= 4:
        return "".join(table[ch] for ch in text)
    if text.replace("-", "").isdigit() and len(text) <= 3:
        return "".join(table.get(ch, ch) for ch in text)
    # Fall back to the familiar LaTeX form: x^{n+1}, A_{ij}.
    return f"{marker}{{{text}}}"


def render_math(src: str) -> str:
    """Parse and render one math fragment (without ``$`` delimiters)."""
    try:
        ast = Parser(src).parse()
        text = _render(ast, top=True)
    except Exception:  # noqa: BLE001 - never break the chat on odd input
        text = src
    # Tidy: no double spaces, no dangling spaces before punctuation.
    text = text.replace("\n\n", "\n")
    import re

    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    # Relations and operators read better without surrounding spaces
    # ("n≥ 1" -> "n≥1", "a = b" -> "a=b").
    text = re.sub(r"[ \t]*([=≈≠≤≥<>⇒⇔⇐→←↔±∓×·÷∈∉⊂⊆∪∩])[ \t]*", r"\1", text)
    text = re.sub(r"\s+([,.;:，。；：])", r"\1", text)
    return text.strip()
