"""Tests for shared pytest infrastructure conventions."""

from __future__ import annotations

import ast
import importlib
import inspect
import sys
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


def _sys_path_mutations(source: str) -> list[int]:
    """Line numbers of writes to ``sys.path`` (calls, assignments, deletions).

    Recognises ``sys.path`` reached through an alias (``import sys as s`` or
    ``from sys import path``), slice assignment, deletion and augmented
    assignment, not just ``insert``/``append``/``remove`` calls.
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

    def is_sys_name(node: ast.Name) -> bool:
        return sys_aliases.get(node.id, node.id) == "sys"

    def resolves_to_sys_path(node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return node.id in path_aliases or is_sys_name(node)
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

    def test_sys_path_guard_ignores_unrelated_path_objects(self):
        source = "path = []\npath.append('x')\n"
        assert _sys_path_mutations(source) == []
