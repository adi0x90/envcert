"""Recognize direct literal checks without importing or executing repository tests."""
from __future__ import annotations

import ast


def _call(node, bindings):
    if not isinstance(node, ast.Call):
        return None
    name = bindings.get(ast.unparse(node.func))
    if not name or any(k.arg is None for k in node.keywords):
        return None
    args = [*node.args, *(k.value for k in node.keywords)]
    if any(not isinstance(part, (ast.Constant, ast.Tuple, ast.List, ast.Dict, ast.Load,
                                 ast.UnaryOp, ast.USub, ast.UAdd)) for arg in args for part in ast.walk(arg)):
        return None
    parts = [ast.unparse(a) for a in node.args]
    parts.extend(sorted(k.arg + "=" + ast.unparse(k.value) for k in node.keywords))
    return name + "(" + ", ".join(parts) + ")"


def signature(expr, bindings):
    """Keep the expectation in the key. Another assertion on that input may add coverage."""
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "accepts"
            and expr.args and isinstance(expr.args[0], ast.Name)):
        call = _call(ast.Call(expr.args[0], expr.args[1:], expr.keywords), bindings)
        return (call, "accepts", "") if call else None
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        op = expr.ops[0]
        if not isinstance(op, (ast.Eq, ast.Is, ast.NotEq, ast.IsNot)):
            return None
        left, right = expr.left, expr.comparators[0]
        if isinstance(right, ast.Call):
            left, right = right, left
        call = _call(left, bindings)
        if not call:
            return None
        kind = type(op).__name__
        if isinstance(right, ast.Constant) and type(right.value) in (bool, type(None)):
            kind = "Eq" if isinstance(op, (ast.Is, ast.Eq)) else "NotEq"
        return call, kind, ast.unparse(right)
    negative = isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not)
    call = _call(expr.operand if negative else expr, bindings)
    if call:
        return call, "Eq", str(not negative)
    return None


def _bindings(tree, targets):
    bindings = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and not node.level:
            for item in node.names:
                if targets.get(item.name) == node.module:
                    bindings[item.asname or item.name] = item.name
        elif isinstance(node, ast.Import):
            for item in node.names:
                for name, module in targets.items():
                    if item.name == module:
                        bindings[(item.asname or module) + "." + name] = name
    return bindings


def _checks(tree):
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test"):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Assert):
                yield node.test
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"):
                if node.func.attr in ("assertEqual", "assertIs") and len(node.args) >= 2:
                    yield ast.Compare(node.args[0], [ast.Eq()], [node.args[1]])
                if node.func.attr in ("assertTrue", "assertFalse") and node.args:
                    yield ast.Compare(node.args[0], [ast.Eq()], [ast.Constant(node.func.attr == "assertTrue")])


def checks(text, targets):
    """Best effort only. Unsupported fixtures and dynamic calls remain eligible."""
    try:
        tree = ast.parse(text)
        bindings = _bindings(tree, targets)
        if not bindings:
            return set()
        return {key for expr in _checks(tree) if (key := signature(expr, bindings))}
    except (SyntaxError, RecursionError, ValueError):
        return set()


class Inventory:
    """Local comparison only. Never send the inventory of repository tests to a provider."""
    def __init__(self, head, targets):
        modules = {target.rsplit(":", 1)[1]: spec["module"] for target, spec in targets.items()}
        self.bindings = {name: name for name in modules}
        self.known = set()
        self.skipped = 0
        for path, text in head.items():
            if path.endswith(".py") and any(name in text for name in modules):
                self.known.update(checks(text, modules))

    def duplicate(self, expr):
        key = signature(expr, self.bindings)
        if key and key in self.known:
            self.skipped += 1
            return True
        if key:
            self.known.add(key)
        return False
