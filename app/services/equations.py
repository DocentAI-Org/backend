"""Word equations (OMML) as one line of text: "x^2", "((a+b)/2)", "√(x)"."""

import re
from collections.abc import Callable

from docx.oxml.ns import qn


def _parts(element, name: str) -> list[str]:
    return [equation_text(e) for e in element.findall(qn(f"m:{name}"))]


def _part(element, name: str) -> str:
    return "".join(_parts(element, name))


def _setting(element, name: str, default: str) -> str:
    kind = element.tag.rpartition("}")[2]
    found = element.find(f"{qn(f'm:{kind}Pr')}/{qn(f'm:{name}')}")
    return default if found is None else found.get(qn("m:val"), default)


def _grouped(text: str) -> str:
    """In parentheses unless it is one symbol, a number or already in them."""
    if re.fullmatch(r"\w?|[\d.,]+|\([^()]*\)", text):
        return text
    return f"({text})"


def _scripts(element) -> str:
    sub, sup = (_grouped(_part(element, name)) for name in ("sub", "sup"))
    return (f"_{sub}" if sub else "") + (f"^{sup}" if sup else "")


def _fraction(element) -> str:
    # Without a bar it is a binomial coefficient.
    bar = " sobre " if _setting(element, "type", "bar") == "noBar" else "/"
    top, bottom = (_grouped(_part(element, name)) for name in ("num", "den"))
    return f"({top}{bar}{bottom})"


def _root(element) -> str:
    degree = _part(element, "deg")
    return f"√{f'[{degree}]' if degree else ''}({_part(element, 'e')})"


def _delimited(element) -> str:
    inner = _setting(element, "sepChr", "|").join(_parts(element, "e"))
    return _setting(element, "begChr", "(") + inner + _setting(element, "endChr", ")")


def _scripted(element) -> str:
    return _part(element, "e") + _scripts(element)


_FORMS: dict[str, Callable[..., str]] = {
    "t": lambda e: e.text or "",
    "f": _fraction,
    "rad": _root,
    "d": _delimited,
    "sSup": _scripted,
    "sSub": _scripted,
    "sSubSup": _scripted,
    "sPre": lambda e: f"{_scripts(e)} {_part(e, 'e')}",
    "nary": lambda e: f"{_setting(e, 'chr', '∫')}{_scripts(e)} {_part(e, 'e')}",
    "func": lambda e: f"{_part(e, 'fName')} {_part(e, 'e')}",
    "limLow": lambda e: f"{_part(e, 'e')}_{_grouped(_part(e, 'lim'))}",
    "limUpp": lambda e: f"{_part(e, 'e')}^{_grouped(_part(e, 'lim'))}",
    # Combining characters: a circumflex by default, and a line over the text.
    "acc": lambda e: _grouped(_part(e, "e")) + _setting(e, "chr", "\u0302"),
    "bar": lambda e: _grouped(_part(e, "e")) + "\u0305",
    "m": lambda e: f"[{'; '.join(_parts(e, 'mr'))}]",
    "mr": lambda e: ", ".join(_parts(e, "e")),
    "eqArr": lambda e: "; ".join(_parts(e, "e")),
}


def equation_text(element) -> str:
    form = _FORMS.get(str(element.tag).rpartition("}")[2])
    if form:
        return form(element)
    return "".join(equation_text(child) for child in element)
