"""Small things that need no model and no network: a spoken sum, dice, a coin, a random number."""

from __future__ import annotations

import ast
import operator
import re
import secrets
from decimal import Decimal
from fractions import Fraction

_ASK = re.compile(r"^(?:what(?:'s|s| is)|calculate|work out|compute|how much is)\s+(.+?)[\s?.!]*$", re.I)
_SUBS = [  # spoken forms to Python, in the order they must apply
    (r"(?<=\d)\s*(?:percent|%)\s*of\b", "*0.01*"),
    (r"%", "?"),  # any other percent is not a sum this can do, and Python's % would be a wrong answer
    (r"(?<=\d)\s*squared\b", "**2"),
    (r"(?<=\d)\s*cubed\b", "**3"),
    (r"\b(?:to the power of|raised to)\b", "**"),
    (r"\b(?:multiplied by|times)\b|(?<=\d)\s*[x×]\s*(?=\d)", "*"),
    (r"\bdivided by\b|\bover\b|÷", "/"),
    (r"\bplus\b", "+"),
    (r"\bminus\b", "-"),
    (r"\b(?:modulo|mod)\b", "%"),
]
_PLAIN = re.compile(r"[\d\s.+\-*/%()]+")
_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
TOO_BIG = 1e15
WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
MAX_DICE = 10
MAX_LEN = 80


def _eval(node: ast.AST) -> Fraction | float:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Fraction(str(node.value))  # exact: 0.1 + 0.2 - 0.3 is 0. A float only after a root
    if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub):
        value = _eval(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
            raise ValueError("too big")
        if isinstance(node.op, ast.Pow) and isinstance(a, Fraction):
            if abs(b) * max(a.numerator.bit_length(), a.denominator.bit_length()) > 10_000:
                a = float(a)  # exactly, a power of a power could take minutes and fill the memory
                if not a:
                    raise ValueError("too small for a float")
        r = _OPS[type(node.op)](a, b)
        if isinstance(r, complex) or r != r:  # a root of a negative, or inf minus inf: there is no answer
            raise ValueError("no answer")
        if (
            a
            and b
            and not r
            and isinstance(r, float)
            and not isinstance(node.op, (ast.Add, ast.Sub, ast.Mod))
        ):
            raise ValueError("too small for a float")  # it is not 0
        return r
    raise ValueError("not a sum")


def calc(said: str) -> str | None:
    """The answer to a spoken sum such as "what is 12 times 7", or None when it is not one."""
    m = _ASK.match(said.strip())
    if not m:
        return None
    expr = re.sub(r"(?<=\d),(?=\d{3})", "", m[1].lower())
    for pattern, new in _SUBS:
        expr = re.sub(pattern, new, expr)
    if len(expr) > MAX_LEN or not _PLAIN.fullmatch(expr) or not re.search(r"[+\-*/%]", expr.strip()[1:]):
        return None
    try:
        value = _eval(ast.parse(expr.strip(), mode="eval"))
    except ZeroDivisionError:
        return "That's dividing by zero, which has no answer."
    except (ValueError, TypeError, ArithmeticError, SyntaxError, RecursionError, MemoryError):
        return None
    if abs(value) >= TOO_BIG:
        return "That's too big for me to say out loud."
    if value and abs(value) < Fraction(1, 10**9):
        return "That's too small for me to say out loud."
    if value and abs(value) < 1e-4:  # rounded below it would be 0.0 or "1e-05"
        return f"That's {Decimal(f'{float(value):.3g}'):f}."
    value = int(value) if value.is_integer() else round(float(value), 6)
    return f"That's {value:,}." if isinstance(value, int) else f"That's {value}."


def dice(count: int) -> str:
    rolls = [secrets.randbelow(6) + 1 for _ in range(max(1, min(count, MAX_DICE)))]
    if len(rolls) == 1:
        return f"You rolled a {rolls[0]}."
    return f"You rolled {', '.join(map(str, rolls[:-1]))} and {rolls[-1]}, which makes {sum(rolls)}."


def coin() -> str:
    return "Heads." if secrets.randbelow(2) else "Tails."


def number(low: int, high: int) -> str:
    low, high = sorted((low, high))
    return f"Your number is {low + secrets.randbelow(high - low + 1)}."
