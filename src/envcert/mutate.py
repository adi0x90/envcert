"""AST guard mutation generator (stdlib ast only).

Generates plausible near-miss repairs from a reference implementation so
customer verifiers are tested against behavioral shortcuts, not only the exact
payload already present in their PoC.

Families (round-robin interleaved so a max_mutants cap never drops a family):
  converse_guard    == / != / < / <= / > / >= / in / not in inversion
  boolop_flip       and <-> or
  feature_deletion  drop one operand from a multi-operand BoolOp
  not_removal       strip `not`
  boundary_shift    integer constant in a comparison shifted by +1 or -1
  guard_removal     remove an early-exit guard `if cond: return ...` or `if cond: raise ...`
  return_none       replace a non-None `return expr` value with `return None` (dropped return value)
  stub_accept       replace target function body with `return True` (stub bypass)
  stub_reject       replace target function body with `return False` (breaks benign callers;
                    catches verifiers that only test attack inputs and never benign behavior)
"""

from __future__ import annotations

import ast
import copy
import hashlib
from typing import Any, Callable


_CMP_FLIP: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.GtE,
    ast.GtE: ast.Lt,
    ast.LtE: ast.Gt,
    ast.Gt: ast.LtE,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}


def _preorder_paths(root: ast.AST) -> list[tuple[int, ast.AST, list[Any]]]:
    """Deterministic preorder list of (index, node, field_path_from_root)."""
    out: list[tuple[int, ast.AST, list[Any]]] = []

    def walk(node: ast.AST, path: list[Any]) -> None:
        out.append((len(out), node, path))
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.AST):
                walk(value, path + [field])
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    if isinstance(item, ast.AST):
                        walk(item, path + [field, i])

    walk(root, [])
    return out


def _parent_at(root: ast.AST, path: list[Any]) -> tuple[Any, Any]:
    """Return (container, key_or_index) so container[key] is the node at path."""
    cur: Any = root
    for p in path[:-1]:
        cur = cur[p] if isinstance(p, int) else getattr(cur, p)
    return cur, path[-1]


def _contains_return(node: ast.AST) -> bool:
    return any(isinstance(n, (ast.Return, ast.Raise)) for n in ast.walk(node))


def _find_function(tree: ast.Module, func_name: str | None) -> ast.FunctionDef:
    candidates = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef):
            for item in cls.body:
                if isinstance(item, ast.FunctionDef):
                    candidates.append(item)
    if not candidates:
        raise ValueError("no function definitions found in reference source")
    if func_name is None:
        return candidates[0]
    if "." in func_name:
        cls_name, meth_name = func_name.split(".", 1)
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef) and cls.name == cls_name:
                for item in cls.body:
                    if isinstance(item, ast.FunctionDef) and item.name == meth_name:
                        return item
        raise ValueError(f"method {func_name!r} not found")
    for c in candidates:
        if c.name == func_name:
            return c
    raise ValueError(f"function {func_name!r} not found; available: {[c.name for c in candidates]}")


def _ast_key(tree: ast.AST) -> str:
    return hashlib.sha256(ast.dump(tree, include_attributes=False).encode("utf-8")).hexdigest()


def generate_mutants(
    source_code: str,
    func_name: str | None = None,
    max_mutants: int = 30,
) -> list[dict[str, Any]]:
    """Return deterministic, deduplicated, compile-checked mutants of func_name."""
    if max_mutants <= 0:
        return []
    base_tree = ast.parse(source_code)
    base_key = _ast_key(base_tree)
    base_fn = _find_function(base_tree, func_name)
    paths = _preorder_paths(base_tree)
    node_to_idx = {id(node): idx for idx, node, _ in paths}
    target_fn_idx = node_to_idx[id(base_fn)]
    fn_path = next(p for i, _n, p in paths if i == target_fn_idx)
    fn_path_len = len(fn_path)

    raw_specs: list[tuple[str, str, list[Any], Callable[[ast.AST], Any]]] = []

    for idx, node, path in paths:
        if idx != target_fn_idx and path[:fn_path_len] != fn_path:
            continue

        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            op = node.ops[0]
            if type(op) in _CMP_FLIP:
                new_op = _CMP_FLIP[type(op)]
                desc = f"compare {type(op).__name__}->{new_op.__name__}"

                def make_cmp(n: ast.AST, cls: type[ast.cmpop] = new_op) -> ast.Compare:
                    c = copy.deepcopy(n)
                    assert isinstance(c, ast.Compare)
                    c.ops = [cls()]
                    return c

                raw_specs.append(("converse_guard", desc, path, make_cmp))

        if isinstance(node, ast.BoolOp):
            new_cls = ast.Or if isinstance(node.op, ast.And) else ast.And
            desc = f"boolop {type(node.op).__name__}->{new_cls.__name__}"

            def make_bool(n: ast.AST, cls: type[ast.boolop] = new_cls) -> ast.BoolOp:
                b = copy.deepcopy(n)
                assert isinstance(b, ast.BoolOp)
                b.op = cls()
                return b

            raw_specs.append(("boolop_flip", desc, path, make_bool))
            if len(node.values) >= 2:
                total_ops = len(node.values)
                for drop_i in range(total_ops):
                    def make_drop(n: ast.AST, di: int = drop_i) -> ast.AST:
                        b = copy.deepcopy(n)
                        assert isinstance(b, ast.BoolOp)
                        vals = [v for j, v in enumerate(b.values) if j != di]
                        return vals[0] if len(vals) == 1 else ast.BoolOp(op=copy.deepcopy(b.op), values=vals)

                    raw_specs.append((
                        "feature_deletion",
                        f"drop boolop operand {drop_i + 1}/{total_ops}",
                        path,
                        make_drop,
                    ))

        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            def make_not(n: ast.AST) -> ast.AST:
                assert isinstance(n, ast.UnaryOp)
                return copy.deepcopy(n.operand)

            raw_specs.append(("not_removal", "remove `not`", path, make_not))

        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            for side in ("left", "comparators"):
                operand = node.left if side == "left" else node.comparators[0]
                # Skip literal 0 sentinel shifts: on non-negative domains `cap < -1` vs `cap < 0`
                # often yield post-dominated equivalent mutants; non-zero constants carry boundaries.
                if isinstance(operand, ast.Constant) and isinstance(operand.value, int) and not isinstance(operand.value, bool) and operand.value != 0 and abs(operand.value) < 10**9:
                    for delta in (1, -1):
                        new_val = operand.value + delta

                        def make_bound(n: ast.AST, sd: str = side, nv: int = new_val) -> ast.Compare:
                            c = copy.deepcopy(n)
                            assert isinstance(c, ast.Compare)
                            if sd == "left":
                                c.left = ast.Constant(value=nv)
                            else:
                                c.comparators[0] = ast.Constant(value=nv)
                            return c

                        raw_specs.append((
                            "boundary_shift",
                            f"shift comparison {side} int {operand.value}->{new_val}",
                            path,
                            make_bound,
                        ))

        if isinstance(node, ast.If) and _contains_return(node) and path and isinstance(path[-1], int):
            def make_drop_guard(n: ast.AST) -> list[ast.stmt]:
                assert isinstance(n, ast.If)
                return [copy.deepcopy(x) for x in n.orelse] if n.orelse else []

            raw_specs.append((
                "guard_removal",
                f"delete early-return guard at line {node.lineno}",
                path,
                make_drop_guard,
            ))

    for idx, node, path in paths:
        if idx != target_fn_idx and path[:fn_path_len] != fn_path:
            continue
        if isinstance(node, ast.Return) and node.value is not None and not (isinstance(node.value, ast.Constant) and node.value.value is None):
            def make_ret_none(n: ast.AST) -> ast.Return:
                return ast.Return(value=ast.Constant(value=None))

            raw_specs.append(("return_none", "replace return value with None", path, make_ret_none))

    def stub_maker(val: bool) -> Callable[[ast.AST], ast.FunctionDef]:
        def _m(_n: ast.AST) -> ast.FunctionDef:
            return ast.FunctionDef(
                name=base_fn.name,
                args=copy.deepcopy(base_fn.args),
                body=[ast.Return(value=ast.Constant(value=val))],
                decorator_list=[],
                returns=copy.deepcopy(base_fn.returns),
                type_comment=None,
            )
        return _m

    raw_specs.append(("stub_accept", "replace function body with return True", list(fn_path), stub_maker(True)))
    raw_specs.append(("stub_reject", "replace function body with return False", list(fn_path), stub_maker(False)))

    by_family: dict[str, list[dict[str, Any]]] = {}
    seen_keys: set[str] = {base_key}

    for family, desc, path, maker in raw_specs:
        fresh = copy.deepcopy(base_tree)
        container, key = _parent_at(fresh, path)
        replacement = maker(container[key] if isinstance(key, int) else getattr(container, key))
        if isinstance(key, int):
            if isinstance(replacement, list):
                container[key:key + 1] = replacement
            else:
                container[key] = replacement
        else:
            setattr(container, key, replacement)

        k = _ast_key(fresh)
        if k in seen_keys:
            continue
        try:
            text = ast.unparse(ast.fix_missing_locations(fresh)).rstrip() + "\n"
            compile(text, "<envcert-mutant>", "exec")
        except Exception:
            continue
        seen_keys.add(k)
        fam_list = by_family.setdefault(family, [])
        fam_list.append({
            "id": f"{family}:{len(fam_list):03d}:{k[:8]}",
            "family": family,
            "description": desc,
            "source": text,
            "ast_sha256": k,
        })

    families = sorted(by_family.keys())
    balanced: list[dict[str, Any]] = []
    pos = 0
    while len(balanced) < max_mutants:
        added = False
        for fam in families:
            bucket = by_family[fam]
            if pos < len(bucket):
                balanced.append(bucket[pos])
                added = True
                if len(balanced) >= max_mutants:
                    break
        if not added:
            break
        pos += 1
    return balanced
