"""Safe local tools for Dovaria AI: calculator, data stats, text utilities.

No arbitrary code execution. The calculator walks a whitelisted AST;
anything outside arithmetic, a small function set, and constants is
refused. Data tools operate on numbers/CSV the person supplies.
"""
from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
import math
import re
import statistics

_FUNCS = {
    "sqrt": math.sqrt, "abs": abs, "round": round, "min": min, "max": max,
    "log": math.log, "log10": math.log10, "exp": math.exp,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "floor": math.floor,
    "ceil": math.ceil,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}
_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
        ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
        ast.Pow: lambda a, b: a ** b}
_MAX_EXPR = 300


def calculate(expr: str) -> float:
    """Evaluate an arithmetic expression safely. Raises ValueError."""
    expr = expr.strip().replace(",", "").replace("^", "**")
    expr = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", expr)
    if not expr or len(expr) > _MAX_EXPR:
        raise ValueError("Expression empty or too long.")
    if not re.fullmatch(r"[0-9a-zA-Z_+\-*/().%\s]+", expr):
        raise ValueError("Only arithmetic is allowed here.")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"That expression does not parse: {exc.msg}") from exc
    return _eval(tree.body)


def _eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _eval(node.operand)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 64:
            raise ValueError("Exponent too large.")
        result = _OPS[type(node.op)](left, right)
        if isinstance(result, float) and (math.isinf(result) or math.isnan(result)):
            raise ValueError("Result is not a finite number.")
        return result
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCS and not node.keywords):
        args = [_eval(a) for a in node.args]
        if len(args) > 8:
            raise ValueError("Too many arguments.")
        return _FUNCS[node.func.id](*args)
    raise ValueError("Only arithmetic, pi/e, and sqrt/abs/round/min/max/"
                     "log/exp/sin/cos/tan/floor/ceil are allowed.")


def format_number(value: float) -> str:
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return f"{int(value):,}"
    return f"{value:,.10g}"


def number_stats(text: str) -> dict:
    """Stats over every number found in text. Raises ValueError if none."""
    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", text)]
    if len(nums) < 2:
        raise ValueError("Give me at least two numbers.")
    if len(nums) > 10000:
        raise ValueError("Too many numbers (10,000 max).")
    out = {"count": len(nums), "sum": sum(nums), "mean": statistics.fmean(nums),
           "median": statistics.median(nums), "min": min(nums), "max": max(nums)}
    if len(nums) > 1:
        out["stdev"] = statistics.pstdev(nums)
    return out


def csv_summary(text: str, max_rows: int = 5000) -> dict:
    """Summarize CSV text: columns, row count, numeric column stats."""
    reader = csv.reader(io.StringIO(text))
    rows = [r for r in reader if any(c.strip() for c in r)][:max_rows + 1]
    if not rows:
        raise ValueError("That CSV is empty.")
    header, body = rows[0], rows[1:]
    columns = []
    for i, name in enumerate(header[:30]):
        values = [r[i].strip() for r in body if i < len(r) and r[i].strip()]
        numeric = []
        for v in values:
            try:
                numeric.append(float(v.replace(",", "").replace("$", "")))
            except ValueError:
                pass
        col = {"name": name.strip() or f"column {i + 1}", "filled": len(values)}
        if numeric and len(numeric) >= max(1, len(values) // 2):
            col.update({"numeric": len(numeric), "sum": sum(numeric),
                        "mean": statistics.fmean(numeric),
                        "min": min(numeric), "max": max(numeric)})
        columns.append(col)
    return {"rows": len(body), "columns": columns}


def word_count(text: str) -> dict:
    words = re.findall(r"\S+", text)
    return {"words": len(words), "characters": len(text),
            "sentences": len(re.findall(r"[.!?]+(?:\s|$)", text)),
            "reading_minutes": round(len(words) / 200, 1)}


def json_check(text: str) -> dict:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"valid": False, "error": f"{exc.msg} at line {exc.lineno} "
                                        f"column {exc.colno}"}
    kind = type(value).__name__
    size = len(value) if isinstance(value, (list, dict, str)) else None
    return {"valid": True, "type": kind, "size": size,
            "pretty": json.dumps(value, indent=2)[:4000]}


def sha256_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
