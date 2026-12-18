"""Tests for the issue #367 module split.

The Mermaid validator is split across three modules with one responsibility
each:

  - ``mermaid_discovery`` — file discovery and snippet extraction
  - ``mermaid_validation`` — mmdc subprocess invocation
  - ``validate_mermaid`` — CLI orchestration, re-exporting the historical
    public surface of the pre-split module

These tests pin the boundaries and the backward-compatible re-exports, so the
split cannot silently drift back into a single module or drop a name that the
rest of the suite still imports.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from typing import ClassVar
from unittest.mock import patch

import mermaid_discovery
import mermaid_validation
import pytest
import validate_mermaid


class TestModuleBoundaries:
    """Each responsibility lives in exactly one owning module."""

    @staticmethod
    def _module_imports(module) -> set[str]:
        """Return the module-level dotted names imported by *module*."""
        tree = ast.parse(inspect.getsource(module))
        names: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        return names

    def test_discovery_module_imports_only_discovery_dependencies(self):
        """mermaid_discovery must not pull in the mmdc machinery.

        ``path_utils`` is the shared existence predicate, not mmdc machinery.
        """
        assert self._module_imports(mermaid_discovery) == {
            "re",
            "pathlib",
            "path_utils",
        }

    def test_validation_module_imports_only_validation_dependencies(self):
        """mermaid_validation owns the subprocess/env machinery."""
        assert self._module_imports(mermaid_validation) == {
            "os",
            "subprocess",
            "sys",
            "tempfile",
            "time",
            "pathlib",
            "path_utils",
        }

    def test_wrapper_imports_only_orchestration_dependencies(self):
        """The CLI wrapper must not import the mmdc machinery itself."""
        assert self._module_imports(validate_mermaid) == {
            "argparse",
            "concurrent.futures",
            "os",
            "shutil",
            "sys",
            "pathlib",
            "mermaid_discovery",
            "mermaid_validation",
            "path_utils",
        }

    def test_discovery_owns_snippet_expansion(self):
        assert mermaid_discovery.expand_snippets.__module__ == "mermaid_discovery"

    def test_validation_owns_mmdc_invocation(self):
        assert mermaid_validation._run_mmdc.__module__ == "mermaid_validation"
        assert mermaid_validation.validate_block.__module__ == "mermaid_validation"

    def test_wrapper_owns_orchestration(self):
        for name in ("run", "main", "parse_args"):
            assert getattr(validate_mermaid, name).__module__ == "validate_mermaid"


class TestExistenceCheckInvariant:
    """AC-1: one pathlib predicate is used at every existence decision site.

    These are AST assertions rather than source greps: they fail if a guard
    reverts to a bare ``Path.is_file()``/``Path.exists()`` or if ``os.path``
    creeps back into the three modules.  The guarded list covers the discovery,
    validation and orchestration modules so a raw predicate cannot hide in a
    file that is only walked by the discovery loop.
    """

    GUARDED_FUNCTIONS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("mermaid_validation", "_run_mmdc"),
        ("mermaid_validation", "_validate_mmd_file"),
        ("validate_mermaid", "_discover_work_items"),
        ("path_utils", "resolve_regular_file_inside_repo"),
        ("mermaid_discovery", "discover_files"),
        ("mermaid_discovery", "extract_mermaid_blocks"),
    )
    # Every existence decision site routes through one of these shared
    # path_utils helpers: the predicate for pure checks, the guard that also
    # produces the error message for input rejection.
    GUARD_HELPERS: ClassVar[frozenset[str]] = frozenset(
        {
            "is_regular_file",
            "regular_file_error",
            "check_regular_file",
            "read_regular_file",
            "resolve_regular_file_inside_repo",
        }
    )
    RAW_PREDICATES: ClassVar[frozenset[str]] = frozenset({"exists", "is_file", "is_dir"})
    OS_PATH_CALLS: ClassVar[frozenset[str]] = frozenset(
        {"os.path.exists", "os.path.isfile", "os.path.isdir"}
    )

    @staticmethod
    def _dotted_name(node):
        """Return the dotted name of a simple expression, or "" if it is not one."""
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        return ""

    @classmethod
    def _function(cls, module_name, function_name):
        tree = ast.parse(inspect.getsource(importlib.import_module(module_name)))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == (
                function_name
            ):
                return node
        raise AssertionError(f"{module_name} does not define {function_name}")

    def test_no_os_path_calls_in_the_three_modules(self):
        for module_name in ("mermaid_validation", "mermaid_discovery", "validate_mermaid"):
            tree = ast.parse(inspect.getsource(importlib.import_module(module_name)))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    dotted = self._dotted_name(node.func)
                    assert dotted not in self.OS_PATH_CALLS, (
                        f"{module_name}:{node.lineno} must not call {dotted}"
                    )

    def test_guarded_functions_call_the_shared_helper(self):
        for module_name, function_name in self.GUARDED_FUNCTIONS:
            func = self._function(module_name, function_name)
            called = {
                self._dotted_name(node.func)
                for node in ast.walk(func)
                if isinstance(node, ast.Call)
            }
            assert bool(called & self.GUARD_HELPERS), (
                f"{module_name}.{function_name} must call a path_utils guard helper"
            )

    def test_guarded_functions_do_not_use_raw_path_predicates(self):
        for module_name, function_name in self.GUARDED_FUNCTIONS:
            func = self._function(module_name, function_name)
            for node in ast.walk(func):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                assert node.func.attr not in self.RAW_PREDICATES, (
                    f"{module_name}.{function_name}:{node.lineno} must not call "
                    f"{self._dotted_name(node.func)}()"
                )


class TestReExportSurface:
    """The wrapper re-exports the complete pre-split public surface."""

    def test_all_declares_fourteen_names(self):
        assert validate_mermaid.__all__ == [
            "MIN_VALID_SVG_SIZE_BYTES",
            "PUPPETEER_CONFIG",
            "_FENCE_SNIPPET_RE",
            "_MAX_EXPAND_DEPTH",
            "_SNIPPET_RE",
            "_expand_snippet",
            "_extract_from_text",
            "_repo_root",
            "_run_mmdc",
            "_validate_mmd_file",
            "discover_files",
            "expand_snippets",
            "extract_mermaid_blocks",
            "validate_block",
        ]

    def test_reexported_names_resolve(self):
        for name in validate_mermaid.__all__:
            assert hasattr(validate_mermaid, name), f"validate_mermaid is missing {name}"

    @pytest.mark.parametrize(
        "name",
        [
            "discover_files",
            "expand_snippets",
            "extract_mermaid_blocks",
            "_repo_root",
            "_FENCE_SNIPPET_RE",
            "_SNIPPET_RE",
            "_MAX_EXPAND_DEPTH",
            "_extract_from_text",
            "_expand_snippet",
        ],
    )
    def test_discovery_names_are_mermaid_discovery_objects(self, name):
        assert getattr(validate_mermaid, name) is getattr(mermaid_discovery, name)

    @pytest.mark.parametrize(
        "name",
        [
            "validate_block",
            "_run_mmdc",
            "_validate_mmd_file",
            "MIN_VALID_SVG_SIZE_BYTES",
            "PUPPETEER_CONFIG",
        ],
    )
    def test_validation_names_are_mermaid_validation_objects(self, name):
        assert getattr(validate_mermaid, name) is getattr(mermaid_validation, name)

    def test_pinned_discovery_names_resolve_to_expected_values(self):
        assert validate_mermaid._MAX_EXPAND_DEPTH == mermaid_discovery._MAX_EXPAND_DEPTH == 10
        assert (
            validate_mermaid.MIN_VALID_SVG_SIZE_BYTES == mermaid_validation.MIN_VALID_SVG_SIZE_BYTES
        )


class TestRunTupleNormalisation:
    """run() accepts the discover_files() 2-tuple as well as a flat list."""

    def test_run_concats_the_discover_files_tuple(self, tmp_path):
        md = tmp_path / "page.md"
        md.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        mmd = tmp_path / "diagram.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                return_value=["graph TD\n  A --> B\n"],
            ) as mock_extract,
            patch("validate_mermaid.validate_block", return_value=(True, "")) as mock_validate,
        ):
            result = validate_mermaid.run(([str(md)], [str(mmd)]))

        assert result == 0
        # The Markdown document is extracted from the content that discovery
        # already read, not through the file-opening helper.  Asserting the
        # call target and its argument pins the real call path: patching the
        # wrong helper would leave this assertion vacuous.
        mock_extract.assert_called_once_with(md.read_text(encoding="utf-8"))
        # The standalone .mmd is validated through validate_block, one call per
        # diagram block (1 in md + 1 in .mmd).  _validate_mmd_file is no longer
        # the routing for .mmd files.
        assert mock_validate.call_count == 2


class TestMainGuard:
    """The __main__ guard must remain the module's entry point."""

    def test_main_guard_is_the_last_statement_of_the_module(self):
        source = inspect.getsource(validate_mermaid)
        guard_index = source.index('if __name__ == "__main__":')
        tail = source[guard_index:]
        assert "main()" in tail
        assert tail.strip() == 'if __name__ == "__main__":\n    main()'


class TestDiscoverFilesExclusionFilters:
    """discover_files() applies its exclusion filters in both directions."""

    def test_non_file_entries_are_skipped_and_filters_applied(self, tmp_path):
        docs = tmp_path / "docs"
        (docs / "azure" / "diagrams").mkdir(parents=True)
        (docs / "overrides").mkdir(parents=True)
        (docs / "files").mkdir(parents=True)
        (docs / "files" / "keep.md").write_text("# keep", encoding="utf-8")
        (docs / "files" / "diagram.mmd").write_text("graph LR\n  A-->B\n", encoding="utf-8")
        (docs / "azure" / "diagrams" / "excluded.mmd").write_text("graph LR\n", encoding="utf-8")
        (docs / "overrides" / "theme.md").write_text("# theme", encoding="utf-8")

        with patch("mermaid_discovery._repo_root", return_value=tmp_path):
            md_files, mmd_files = mermaid_discovery.discover_files()

        # The diagrams/ and overrides/ filters exclude .md files only; .mmd
        # files are collected from anywhere under docs/.
        assert md_files == ["docs/files/keep.md"]
        assert mmd_files == ["docs/azure/diagrams/excluded.mmd", "docs/files/diagram.mmd"]


class TestOwningModuleLookupRule:
    """Patch targets must be the module where the calling code looks a name up."""

    def test_run_resolves_discovery_names_in_wrapper_globals(self):
        source = inspect.getsource(validate_mermaid.run)
        assert "_repo_root" in source
        assert "_discover_work_items" in source
        assert "_validate_work_items" in source
        assert "_render_output" in source

    def test_main_resolves_discovery_in_wrapper_globals(self):
        assert "discover_files" in inspect.getsource(validate_mermaid.main)

    def test_run_mmdc_resolves_its_dependencies_in_validation_module(self):
        source = inspect.getsource(mermaid_validation._run_mmdc)
        assert "subprocess.run" in source
        assert "PUPPETEER_CONFIG" in source
        assert "MIN_VALID_SVG_SIZE_BYTES" in source

    def test_extract_mermaid_blocks_resolves_helpers_in_discovery_module(self):
        source = inspect.getsource(mermaid_discovery.extract_mermaid_blocks_from_content)
        assert "expand_snippets" in source
        assert "_extract_from_text" in source
        # The pre-pass expands every directive, so a per-block second pass would
        # be dead code and would duplicate the regular-file guard.  This
        # assertion fails if that dead loop is reintroduced.
        public_source = inspect.getsource(mermaid_discovery.extract_mermaid_blocks)
        assert "for block in raw_blocks" not in public_source
        assert "_expand_snippet(block" not in public_source
