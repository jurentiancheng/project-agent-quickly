#!/usr/bin/env python3
"""安全算术求值（不用 eval）：只允许四则运算、括号、少量白名单函数。

用法：
    python3 scripts/calc.py "1+2*3"
输出：
    {"expr": "1+2*3", "value": 7}
"""
from __future__ import annotations

import ast
import json
import operator
import sys

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {"abs": abs, "round": round, "min": min, "max": max}
_MAX_POW = 10000


def _eval(node: ast.AST) -> float | int:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError(f"不支持的常量：{node.value!r}")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > _MAX_POW:
            raise ValueError("指数过大")
        return _BIN_OPS[type(node.op)](left, right)  # type: ignore[operator]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval(node.operand))  # type: ignore[operator]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])  # type: ignore[return-value]
    raise ValueError(f"不支持的表达式节点：{type(node).__name__}")


def main() -> int:
    expr = sys.argv[1] if len(sys.argv) > 1 else ""
    if not expr.strip():
        print(json.dumps({"error": "用法: calc.py \"<表达式>\"", "expr": expr}, ensure_ascii=False))
        return 2
    try:
        value = _eval(ast.parse(expr, mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, TypeError) as exc:
        print(json.dumps({"expr": expr, "error": str(exc)}, ensure_ascii=False))
        return 1
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    print(json.dumps({"expr": expr, "value": value}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
