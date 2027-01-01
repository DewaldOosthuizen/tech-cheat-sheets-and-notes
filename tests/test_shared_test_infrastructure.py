"""Tests for shared pytest infrastructure conventions."""

from __future__ import annotations

import ast
import importlib
import inspect
import sys
from collections.abc import Sequence
from pathlib import Path

import conftest
import pytest
import validate_mermaid

TEST_MERMAID_VALIDATION = Path(__file__).parent / "test_mermaid_validation.py"


class TestSharedScriptsBootstrap:
    """Suite-wide bootstrap belongs in tests/conftest.py."""

    def test_validate_mermaid_imports_via_shared_bootstrap(self):
        scripts_file = (conftest.REPO_ROOT / "scripts" / "validate_mermaid.py").resolve()
        assert Path(validate_mermaid.__file__).resolve() == scripts_file

    def test_conftest_bootstrap_uses_absolute_scripts_dir_once(self):
        scripts_dir = str(conftest.REPO_ROOT / "scripts")
        importlib.reload(conftest)
        assert Path(scripts_dir).is_absolute()
        assert scripts_dir in sys.path
        assert sys.path.count(scripts_dir) == 1

    def test_conftest_does_not_keep_obsolete_cwd_relative_bootstrap_literal(self):
        src = inspect.getsource(conftest)
        assert 'sys.path.insert(0, "scripts")' not in src

    def test_conftest_does_not_duplicate_expand_snippets(self):
        src = inspect.getsource(conftest)
        assert "def expand_snippets" not in src, (
            "conftest must not carry its own expand_snippets body — "
            "it should re-export from validate_mermaid"
        )

    def test_conftest_expand_snippets_is_validate_mermaid_expand_snippets(self):
        assert conftest.expand_snippets is validate_mermaid.expand_snippets

    def test_conftest_snippet_constants_are_validate_mermaid_aliases(self):
        assert conftest._SNIPPET_RE is validate_mermaid._SNIPPET_RE
        assert conftest._MAX_EXPAND_DEPTH is validate_mermaid._MAX_EXPAND_DEPTH


def _local_import_lines(source: str, module: str) -> list[int]:
    """Line numbers of imports of *module* outside the module's top level.

    Covers ``import module`` (and aliases) as well as
    ``from module import name``.  Imports nested in functions, classes or
    compound statements are local rebindings just like top-level ones, so
    they are reported too.
    """
    tree = ast.parse(source)
    lines: list[int] = []

    def is_import_of(node: ast.stmt) -> bool:
        if isinstance(node, ast.Import):
            return any(alias.name == module for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            return node.module == module
        return False

    def visit(body: list[ast.stmt], top_level: bool) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if not top_level and is_import_of(node):
                    lines.append(node.lineno)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # A local import rebinds the name inside that scope, so it
                # still violates the single top-level import block.
                visit(node.body, False)
            elif isinstance(node, ast.If):
                visit(node.body, False)
                visit(node.orelse, False)
            elif isinstance(node, (ast.Try, ast.TryStar)):
                visit(node.body, False)
                visit(node.orelse, False)
                visit(node.finalbody, False)
                for handler in node.handlers:
                    visit(handler.body, False)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                visit(node.body, False)
                visit(getattr(node, "orelse", []), False)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    visit(case.body, False)

    visit(tree.body, True)
    return lines


def _scope_bindings(tree: ast.AST) -> dict[int, dict[str, bool]]:
    """Map scope ids to bound names and whether each refers to ``sys``.

    A name bound by a parameter or an assignment shadows the ``sys`` module;
    a name imported from ``sys`` (or an alias of it) still refers to it.
    Comprehension targets bind in their own scope in Python 3, so they must
    shadow names used in the element expression.  Nested function, lambda
    and class scopes are separate entries.
    """
    bindings: dict[int, dict[str, bool]] = {id(tree): {}}

    def bind(scope_id: int, name: str, refers_to_sys: bool) -> None:
        bindings.setdefault(scope_id, {})[name] = refers_to_sys

    def comprehension_names(target: ast.expr) -> list[str]:
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            names: list[str] = []
            for element in target.elts:
                names.extend(comprehension_names(element))
            return names
        if isinstance(target, ast.Starred):
            return comprehension_names(target.value)
        return []

    def dispatch(node: ast.AST, scope_id: int) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bind(scope_id, node.name, False)
            child_scope = id(node)
            args = node.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                bind(child_scope, arg.arg, False)
            if args.vararg is not None:
                bind(child_scope, args.vararg.arg, False)
            if args.kwarg is not None:
                bind(child_scope, args.kwarg.arg, False)
            # Defaults are evaluated in the enclosing scope.
            for default in (*args.defaults, *args.kw_defaults):
                if default is not None:
                    walk([default], scope_id)
            walk(node.body, child_scope)
        elif isinstance(node, ast.Lambda):
            child_scope = id(node)
            args = node.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                bind(child_scope, arg.arg, False)
            if args.vararg is not None:
                bind(child_scope, args.vararg.arg, False)
            if args.kwarg is not None:
                bind(child_scope, args.kwarg.arg, False)
            for default in (*args.defaults, *args.kw_defaults):
                if default is not None:
                    walk([default], scope_id)
            walk([node.body], child_scope)
        elif isinstance(node, ast.ClassDef):
            bind(scope_id, node.name, False)
            walk(node.body, id(node))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bind(scope_id, node.id, False)
        elif isinstance(node, ast.arg):
            bind(scope_id, node.arg, False)
        elif isinstance(node, ast.alias):
            name = node.asname or node.name.split(".")[0]
            bind(scope_id, name, node.name == "sys" or node.name == "path")
        elif isinstance(node, ast.ExceptHandler) and node.name is not None:
            bind(scope_id, node.name, False)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for name in node.names:
                bind(scope_id, name, name in {"sys", "path"})
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            # Comprehension targets bind in their own scope; the iterable and
            # guards are evaluated in the enclosing scope.
            child_scope = id(node)
            for generator in node.generators:
                for target_name in comprehension_names(generator.target):
                    bind(child_scope, target_name, False)
                walk([generator.iter], scope_id)
                for condition in generator.ifs:
                    walk([condition], scope_id)
            element = node.key if isinstance(node, ast.DictComp) else node.elt
            walk([element], child_scope)
        elif isinstance(node, ast.comprehension):
            # A comprehension reached on its own (not from a ListComp and
            # friends): targets bind in a child scope, iterables/guards in the
            # enclosing scope.
            child_scope = id(node)
            for target_name in comprehension_names(node.target):
                bind(child_scope, target_name, False)
            walk([node.iter], scope_id)
            for condition in node.ifs:
                walk([condition], scope_id)
        else:
            for child in ast.iter_child_nodes(node):
                dispatch(child, scope_id)

    def walk(body: Sequence[ast.AST], scope_id: int) -> None:
        for statement in body:
            dispatch(statement, scope_id)

    walk(list(tree.body), id(tree))
    return bindings


def _shadowed_name_ids(
    tree: ast.AST,
    bindings: dict[int, dict[str, bool]],
) -> set[int]:
    """Ids of name nodes that resolve to a local binding, not the ``sys`` module."""

    parents: dict[int, ast.AST] = {
        id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }

    def enclosing_scopes(node: ast.AST) -> list[int]:
        scopes: list[int] = []
        current = parents.get(id(node))
        while current is not None:
            if isinstance(
                current,
                (
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.ClassDef,
                    ast.Lambda,
                    ast.ListComp,
                    ast.SetComp,
                    ast.DictComp,
                    ast.GeneratorExp,
                ),
            ):
                scopes.append(id(current))
            current = parents.get(id(current))
        return scopes

    shadowed: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Name):
            continue
        for scope_id in enclosing_scopes(node):
            local = bindings.get(scope_id, {})
            if node.id in local:
                if not local[node.id]:
                    shadowed.add(id(node))
                break
    return shadowed


def _sys_path_mutations(source: str) -> list[int]:
    """Line numbers of writes to ``sys.path`` (calls, assignments, deletions).

    Recognises ``sys.path`` reached through an alias (``import sys as s`` or
    ``from sys import path``), annotated assignments, slice assignment,
    deletion and augmented assignment, not just
    ``insert``/``append``/``remove`` calls.  A name bound as a parameter,
    local or class attribute shadows the module, so
    ``def f(sys): sys.path.append(...)`` is not a write to the real
    ``sys.path``.
    """
    tree = ast.parse(source)
    lines: list[int] = []

    # Aliases that resolve to the sys module or to the path list itself.
    sys_aliases: dict[str, str] = {}
    path_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sys":
                    sys_aliases[alias.asname or "sys"] = "sys"
        elif isinstance(node, ast.ImportFrom) and node.module == "sys":
            for alias in node.names:
                if alias.name == "path":
                    path_aliases.add(alias.asname or "path")

    bindings = _scope_bindings(tree)
    shadowed_names = _shadowed_name_ids(tree, bindings)

    def is_sys_name(node: ast.Name) -> bool:
        if id(node) in shadowed_names:
            return False
        return sys_aliases.get(node.id, node.id) == "sys"

    def is_sys_path_name(node: ast.Name) -> bool:
        """True when *node* denotes ``sys.path`` through a module or alias.

        A name rebound by a parameter, local, class attribute, closure or
        comprehension target shadows the import, so the binding check must
        apply to ``from sys import path`` aliases as well as the ``sys``
        module itself.
        """
        if id(node) in shadowed_names:
            return False
        return node.id in path_aliases or sys_aliases.get(node.id, node.id) == "sys"

    def resolves_to_sys_path(node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return is_sys_path_name(node)
        if isinstance(node, ast.Attribute):
            return (
                node.attr == "path" and isinstance(node.value, ast.Name) and is_sys_name(node.value)
            )
        if isinstance(node, ast.Subscript):
            # ``sys.path[:] = [...]`` / ``del sys.path[0]``.
            return resolves_to_sys_path(node.value)
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in {"insert", "append", "remove", "extend", "pop", "clear"}
                and resolves_to_sys_path(func.value)
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Assign):
            if any(resolves_to_sys_path(target) for target in node.targets):
                lines.append(node.lineno)
        elif isinstance(node, ast.AnnAssign):
            # ``sys.path: list = []`` rebinds the attribute like an Assign.
            if node.value is not None and resolves_to_sys_path(node.target):
                lines.append(node.lineno)
        elif isinstance(node, ast.AugAssign):
            if resolves_to_sys_path(node.target):
                lines.append(node.lineno)
        elif isinstance(node, ast.Delete):
            for target in node.targets:
                if resolves_to_sys_path(target):
                    lines.append(node.lineno)
    return lines


class TestMermaidValidationBootstrapOwnership:
    """validate_mermaid tests must rely on shared bootstrap only."""

    def test_mermaid_validation_has_no_local_scripts_bootstrap(self):
        src = TEST_MERMAID_VALIDATION.read_text(encoding="utf-8")
        # ``sys`` is imported once in the module's top-level import block; a
        # second import inside a function, class or block would mean a local
        # bootstrap crept back in.  The name itself is not banned.
        assert _local_import_lines(src, "sys") == [], (
            "sys must be imported once in the module's top-level import block"
        )
        assert _sys_path_mutations(src) == [], (
            "tests/test_mermaid_validation.py must not bootstrap its own sys.path"
        )

    def test_local_import_guard_catches_nested_and_from_imports(self):
        source = (
            "import sys\n"
            "\n"
            "\n"
            "def helper():\n"
            "    import sys\n"
            "\n"
            "\n"
            "class C:\n"
            "    from sys import path\n"
        )
        # Lines 5 and 9: a function-local ``import sys`` and a class-local
        # ``from sys import path`` both violate the single top-level block.
        assert _local_import_lines(source, "sys") == [5, 9]

    def test_local_import_guard_allows_only_the_top_level_import(self):
        assert _local_import_lines("import sys\n", "sys") == []
        assert _local_import_lines("from sys import path\n", "sys") == []

    @pytest.mark.parametrize(
        "label, source, expected",
        [
            (
                "if/else",
                "import sys\n\nif True:\n    import sys\nelse:\n    from sys import path\n",
                [4, 6],
            ),
            (
                "try/except/finally",
                "import sys\n\n"
                "try:\n"
                "    import sys\n"
                "except ImportError:\n"
                "    from sys import path\n"
                "finally:\n"
                "    import sys\n",
                [4, 6, 8],
            ),
            (
                "for/else",
                "import sys\n\nfor _ in ():\n    import sys\nelse:\n    from sys import path\n",
                [4, 6],
            ),
            (
                "with/match",
                "import sys\n\n"
                "with open('x') as handle:\n"
                "    import sys\n"
                "\n"
                "match 1:\n"
                "    case 1:\n"
                "        from sys import path\n",
                [4, 8],
            ),
            (
                "nested in a function",
                "import sys\n\n"
                "def helper():\n"
                "    if True:\n"
                "        import sys\n"
                "    try:\n"
                "        from sys import path\n"
                "    finally:\n"
                "        import sys\n",
                [5, 7, 9],
            ),
            (
                "compound block importing another module",
                "import sys\n\nif True:\n    import os\n",
                [],
            ),
        ],
    )
    def test_local_import_guard_catches_compound_statement_blocks(self, label, source, expected):
        """Imports nested in compound statements are local rebindings.

        The helper documents that imports nested in functions, classes or
        compound statements are reported, so each recursion branch is pinned
        here: if/else, try/except with finally, for/else, with and match,
        plus the same branches nested inside a function.  The last case is a
        negative control: a compound block that imports a different module
        must not be reported.
        """
        assert sorted(_local_import_lines(source, "sys")) == sorted(expected), label

    def test_sys_path_guard_catches_assignments_deletions_and_aliases(self):
        source = (
            "import sys as system\n"
            "\n"
            "from sys import path as system_path\n"
            "\n"
            "\n"
            "def bootstrap():\n"
            "    system.path.append('scripts')\n"
            "    system_path.insert(0, 'scripts')\n"
            "    system.path[:] = ['scripts']\n"
            "    del system.path[0]\n"
            "    system.path = []\n"
            "    system.path += ['scripts']\n"
        )
        # Lines 7-12: method calls, slice assignment, deletion, rebinding and
        # augmented assignment, reached through aliases.
        assert sorted(_sys_path_mutations(source)) == [7, 8, 9, 10, 11, 12]

    @pytest.mark.parametrize(
        "label, source, expected",
        [
            ("annotated rebinding", "import sys\nsys.path: list = []\n", [2]),
            (
                "annotated assignment in a function",
                "import sys\n\ndef f():\n    sys.path: list = []\n",
                [4],
            ),
            ("annotated slice assignment", "import sys\nsys.path[0:0] = ['scripts']\n", [2]),
            (
                "local parameter named sys",
                "import sys\n\ndef f(sys):\n    sys.path.append('x')\n",
                [],
            ),
            (
                "local variable named sys",
                "import sys\n\ndef f():\n    sys = []\n    sys.path.append('x')\n",
                [],
            ),
            (
                "closure over an enclosing local named sys",
                "import sys\n\ndef outer():\n    sys = []\n\n"
                "    def inner():\n        sys.path.append('x')\n    inner()\n",
                [],
            ),
            (
                "class-body binding named sys",
                "import sys\n\nclass C:\n    sys = []\n    sys.path.append('x')\n",
                [],
            ),
            (
                "alias parameter shadows the module",
                "import sys as system\n\ndef f(system):\n    system.path.append('x')\n",
                [],
            ),
            (
                "function-local import from sys still refers to sys.path",
                "import sys\n\ndef f():\n    from sys import path\n    path.append('x')\n",
                [5],
            ),
            (
                "module-level from sys import path write",
                "from sys import path\npath.append('x')\n",
                [2],
            ),
            (
                "from sys import path rebound locally",
                "import sys\n"
                "\n"
                "def f():\n"
                "    from sys import path\n"
                "    path = []\n"
                "    path.append('x')\n",
                [],
            ),
            (
                "from sys import path parameter",
                "from sys import path\n\ndef f(path):\n    path.append('x')\n",
                [],
            ),
            (
                "from sys import path closure",
                "from sys import path\n"
                "\n"
                "def outer():\n"
                "    path = []\n"
                "\n"
                "    def inner():\n"
                "        path.append('x')\n"
                "    inner()\n",
                [],
            ),
            (
                "from sys import path class body",
                "from sys import path\n\nclass C:\n    path = []\n    path.append('x')\n",
                [],
            ),
            (
                "comprehension target shadows sys",
                "import sys\nX = [sys.path.append(p) for sys in [[1]]]\n",
                [],
            ),
            (
                "comprehension target shadows path alias",
                "from sys import path\nX = [path.append(p) for path in [[1]]]\n",
                [],
            ),
            (
                "comprehension still sees the real alias",
                "import sys\nX = [sys.path.append(p) for p in [1]]\n",
                [2],
            ),
        ],
    )
    def test_sys_path_guard_scope_aware_resolution(self, label, source, expected):
        """Annotated writes are reported and shadowed names are not.

        The guard must see ``sys.path: list = []`` (an annotated rebinding
        the older scanner missed) and must not flag a ``sys.path`` write that
        goes through a local named ``sys``, a ``from sys import path`` alias,
        or a comprehension target, in any scope.
        """
        assert sorted(_sys_path_mutations(source)) == sorted(expected), label

    def test_sys_path_guard_ignores_unrelated_path_objects(self):
        source = "path = []\npath.append('x')\n"
        assert _sys_path_mutations(source) == []
