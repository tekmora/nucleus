# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Refuse tests whose checks all disappear when a loop runs zero times."""

import ast
from collections import Counter, defaultdict
from pathlib import Path

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE = (*_FUNCTION, ast.ClassDef, ast.Lambda)


def _nodes(scope: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    """Visit parents before children, without entering nested definitions."""
    nodes = []
    pending = list(scope.body)
    for _ in range(sum(1 for _ in ast.walk(scope))):
        if not pending:
            break
        node = pending.pop()
        nodes.append(node)
        if not isinstance(node, _SCOPE):
            pending.extend(ast.iter_child_nodes(node))
    return nodes


def _literal(node: ast.expr) -> bool:
    match node:
        case ast.Tuple(elts=items) | ast.List(elts=items) | ast.Set(elts=items):
            return any(not isinstance(item, ast.Starred) for item in items)
        case ast.Dict(keys=keys):
            return any(key is not None for key in keys)
        case ast.Call(func=ast.Name(id="range"), args=[ast.Constant(value=n)], keywords=[]):
            return isinstance(n, int) and not isinstance(n, bool) and n > 0
    return False


def _literal_targets(node: ast.AST) -> list[ast.expr]:
    match node:
        case ast.Assign(targets=targets, value=value) if _literal(value):
            return targets
        case ast.AnnAssign(target=target, value=ast.expr() as value) if _literal(value):
            return [target]
    return []


def _bindings(nodes: list[ast.AST], inherited: set[str]) -> set[str]:
    """A local write shadows the module binding, even when the new value is unknown."""
    writes = Counter(
        n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    )
    return inherited.difference(writes) | {
        target.id
        for node in nodes
        for target in _literal_targets(node)
        if isinstance(target, ast.Name) and writes[target.id] == 1
    }


def _nonempty(expr: ast.expr, known: set[str]) -> bool:
    """Peel at most one wrapper per node of the original expression."""
    for _ in ast.walk(expr):
        match expr:
            case ast.Name(id=name):
                return name in known
            case ast.Call(func=ast.Name(id=name), args=[arg, *_]) if name in {
                "sorted",
                "list",
                "tuple",
                "enumerate",
                "reversed",
            }:
                expr = arg
            case ast.Call(func=ast.Attribute(value=obj, attr=method), args=[], keywords=[]) if (
                method in {"items", "keys", "values"}
            ):
                expr = obj
            case _:
                return _literal(expr)
    return False


def _direct_check(node: ast.AST) -> bool:
    match node:
        case ast.Assert() | ast.Raise():
            return True
        case ast.withitem(
            context_expr=ast.Call(func=ast.Attribute(value=ast.Name(id="pytest"), attr="raises"))
        ):
            return True
        case ast.Call(func=ast.Attribute(value=ast.Name(id="pytest"), attr="fail")):
            return True
    return False


def _callee(node: ast.AST, caller: str) -> str | None:
    match node:
        case ast.Call(func=ast.Name(id=name)):
            return name
        case ast.Call(func=ast.Attribute(value=ast.Name(id=owner), attr=method)):
            if owner in {"self", "cls"}:
                owner = caller.rpartition(".")[0]
            return f"{owner}.{method}"
    return None


def _checks(bodies: dict[str, list[ast.AST]]) -> set[ast.AST]:
    """Mark each check and its call sites, visiting each caller once even in a cycle."""
    callers = defaultdict(list)
    checks = set()
    checking = set()
    for name, nodes in bodies.items():
        for node in nodes:
            if _direct_check(node):
                checks.add(node)
                checking.add(name)
            if callee := _callee(node, name):
                callers[callee].append((name, node))

    pending = list(checking)
    for _ in range(len(bodies)):
        if not pending:
            break
        for caller, call in callers[pending.pop()]:
            checks.add(call)
            if caller not in checking:
                checking.add(caller)
                pending.append(caller)
    return checks


def _only_inside(nodes: list[ast.AST], known: set[str], checks: set[ast.AST]) -> bool:
    inside = set()
    found = False
    for node in nodes:
        if node in inside:
            inside.update(ast.iter_child_nodes(node))
        elif isinstance(node, ast.While):
            inside.update(node.body)
        elif isinstance(node, (ast.For, ast.AsyncFor)) and not _nonempty(node.iter, known):
            inside.update(node.body)

        if node in checks:
            if node not in inside:
                return False
            found = True
    return found


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    functions = {}
    for node in tree.body:
        if isinstance(node, _FUNCTION):
            functions[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(method, _FUNCTION):
                    functions[f"{node.name}.{method.name}"] = method
    return functions


def empty_loop_tests(source: str) -> list[str]:
    """Return test names in source order, including methods of test classes."""
    tree = ast.parse(source)
    constants = _bindings(_nodes(tree), set())
    functions = _functions(tree)
    bodies = {name: _nodes(fn) for name, fn in functions.items()}
    checks = _checks(bodies)
    offenders = []
    for name, fn in functions.items():
        if fn.name.startswith("test_"):
            params = {arg.arg for arg in ast.walk(fn.args) if isinstance(arg, ast.arg)}
            known = _bindings(bodies[name], constants - params)
            if _only_inside(bodies[name], known, checks):
                offenders.append(fn.name)
    return offenders


def test_no_test_depends_on_a_loop_running():
    here = Path(__file__).resolve()
    files = sorted(here.parent.rglob("*.py"))
    assert files, "No Python files under tests/"
    assert here in files
    offenders = [
        f"{path.relative_to(here.parent)}::{name}"
        for path in files
        for name in empty_loop_tests(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "Checks only inside possibly empty loops:\n" + "\n".join(offenders)


def test_refuses_computed_loops_and_indirect_checks():
    source = """
def test_glob():
    for path in root.glob("*.py"):
        assert path.is_file()

def test_filtered():
    for item in (x for x in items if x.enabled):
        with pytest.raises(ValueError):
            item.validate()

def test_nested():
    for group in groups:
        for index in range(2):
            raise AssertionError(index)

class TestExamples:
    def test_method(self):
        for key in ("fixed",):
            for value in self.lookup(key):
                pytest.fail(value)

def test_helper():
    while pending:
        check(pending.pop())

def check(item):
    verify(item)

def verify(item):
    assert item
    check(item)
"""
    assert empty_loop_tests(source) == [
        "test_glob",
        "test_filtered",
        "test_nested",
        "test_method",
        "test_helper",
    ]


def test_method_checks_stay_in_their_class():
    source = """
class TestChecked:
    def check(self, item):
        assert item

    def test_indirect(self):
        for item in self.items:
            self.check(item)

class TestUnchecked:
    def check(self, item):
        print(item)

    def test_no_check(self):
        for item in self.items:
            self.check(item)
"""
    assert empty_loop_tests(source) == ["test_indirect"]


def test_accepts_checks_outside_uncertain_loops():
    source = """
def test_before():
    assert items
    for item in items:
        assert item

def test_count():
    checked = 0
    for item in items:
        assert item
        checked += 1
    assert checked

def test_raises():
    with pytest.raises(ValueError):
        read()
    for item in items:
        assert item

def test_else():
    for item in items:
        assert item
    else:
        assert finished()

def test_no_check():
    for item in items:
        print(item)

def checked_items():
    assert items
    return items

def test_checked_iterable():
    for item in checked_items():
        assert item
"""
    assert empty_loop_tests(source) == []


def test_only_provably_nonempty_iterables_are_transparent():
    for expr in (
        "(1,)",
        "[1]",
        "{1}",
        "{1: 2}",
        "range(1)",
        "CASES",
        "local",
        "sorted(CASES.keys())",
        "list(tuple(CASES.values()))",
        "enumerate(reversed(local), start=1)",
        "CASES.items()",
    ):
        source = f"""
CASES = {{"one": 1}}
def test_case():
    local: list = [1]
    for item in {expr}:
        assert item
"""
        assert empty_loop_tests(source) == [], expr

    for expr in (
        "()",
        "[]",
        "{}",
        "range(0)",
        "range(-1)",
        "range(limit)",
        "sorted([])",
        "[*items]",
        "{**mapping}",
        "CASES",
    ):
        source = f"""
CASES = [1]
def test_case():
    CASES = [2]
    CASES = read()
    for item in {expr}:
        assert item
"""
        assert empty_loop_tests(source) == ["test_case"], expr
