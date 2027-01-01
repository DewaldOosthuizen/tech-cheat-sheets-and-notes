"""Tests for shared pytest infrastructure conventions."""

from __future__ import annotations

import ast
import importlib
import inspect
import sys
from pathlib import Path

import conftest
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
    """Line numbers of imports of *module* that are not at module top level."""
    tree = ast.parse(source)
    lines: list[int] = []

    def visit(body: list[ast.stmt], top_level: bool) -> None:
        for node in body:
            if isinstance(node, ast.Import):
                if not top_level and any(alias.name == module for alias in node.names):
                    lines.append(node.lineno)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            elif isinstance(node, ast.If):
                visit(node.body, False)
                visit(node.orelse, False)
            elif isinstance(node, ast.Try):
                visit(node.body, False)
                visit(node.orelse, False)
                visit(node.finalbody, False)
                for handler in node.handlers:
                    visit(handler.body, False)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith)):
                visit(node.body, False)
                visit(getattr(node, "orelse", []), False)

    visit(tree.body, True)
    return lines


def _sys_path_mutations(source: str) -> list[int]:
    """Line numbers of ``sys.path`` insert/append/remove calls."""
    tree = ast.parse(source)
    lines: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in {"insert", "append", "remove"}:
            continue
        target = node.func.value
        if (
            isinstance(target, ast.Attribute)
            and target.attr == "path"
            and isinstance(target.value, ast.Name)
            and target.value.id == "sys"
        ):
            lines.append(node.lineno)
    return lines


class TestMermaidValidationBootstrapOwnership:
    """validate_mermaid tests must rely on shared bootstrap only."""

    def test_mermaid_validation_has_no_local_scripts_bootstrap(self):
        src = TEST_MERMAID_VALIDATION.read_text(encoding="utf-8")
        # ``sys`` is imported once in the module's top-level import block; a
        # second import inside a test or helper would mean a local bootstrap
        # crept back in.  The name itself is not banned.
        assert _local_import_lines(src, "sys") == [], (
            "sys must be imported once in the module's top-level import block"
        )
        assert _sys_path_mutations(src) == [], (
            "tests/test_mermaid_validation.py must not bootstrap its own sys.path"
        )
