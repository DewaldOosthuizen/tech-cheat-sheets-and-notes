"""Tests for the Azure Migration page content contract.

Verifies that:
  - docs/azure/files/migration/migration.md exists with the required section headings
  - The page includes the required service comparison table, migration phases table,
    DMS modes table, DMS source-to-target matrix, Data Box product family table,
    ASMA and SMS step tables
  - A minimum of six exam tip callouts are present
  - The embedded Migration Decision Flow mermaid diagram uses flowchart TD

The new module pins the content contract for the Azure Migration domain so that a
future edit cannot silently remove a section, a table header, or an exam tip
without being detected by the CI suite.
"""

from __future__ import annotations

import pytest
from conftest import REPO_ROOT, assert_text_contains, assert_text_not_contains

MIGRATION_MD = REPO_ROOT / "docs" / "azure" / "files" / "migration" / "migration.md"


def _table_separator_cell_count(text: str, header_fragment: str) -> int:
    """Count the cells in the separator row that follows a table header.

    Args:
        text: The complete document text to inspect.
        header_fragment: Unique substring identifying the header row.

    Returns:
        The number of cells in the separator row.

    Raises:
        AssertionError: If the header row is missing or no separator row follows it.
    """
    lines = text.splitlines()
    header_index = next(
        (index for index, line in enumerate(lines) if header_fragment in line),
        None,
    )
    assert header_index is not None, f"Missing table header containing {header_fragment!r}"
    for line in lines[header_index + 1 :]:
        if not line.strip():
            break
        if line.lstrip().startswith("|"):
            return len(line.strip().strip("|").split("|"))
    raise AssertionError(f"No table separator row found after header {header_fragment!r}")


@pytest.fixture(scope="module")
def migration_text():
    """Return the full text of the Azure Migration page."""
    return MIGRATION_MD.read_text(encoding="utf-8")


def _decision_flow_block(text: str) -> str:
    """Return the mermaid code block under the Migration Decision Flow heading."""
    heading = "## Migration Decision Flow"
    start = text.index("```mermaid", text.index(heading)) + len("```mermaid")
    end = text.index("```", start)
    return text[start:end]


# ── docs/azure/files/migration/migration.md — file and header contract ──────────────


class TestMigrationFileExists:
    """docs/azure/files/migration/migration.md must exist."""

    def test_migration_file_exists(self):
        assert MIGRATION_MD.exists(), f"{MIGRATION_MD} does not exist"


class TestMigrationHeader:
    """The migration page must contain the # Migration top-level heading followed
    by every required second-level section."""

    def test_top_level_heading_present(self, migration_text):
        assert "# Migration" in migration_text

    def test_required_section_headings_present(self, migration_text):
        assert "## Azure Migration Services Overview" in migration_text
        assert "## Azure Migrate in Detail" in migration_text
        assert "## Azure Database Migration Service (DMS)" in migration_text
        assert "## Azure Data Box" in migration_text
        assert "## Azure Site Recovery as a Migration Tool" in migration_text
        assert "## App Service Migration Assistant" in migration_text
        assert "## Storage Migration Service (SMS)" in migration_text
        assert "## Azure Arc for Migration Staging" in migration_text
        assert "## Migration Decision Flow" in migration_text


class TestMigrationContentQuality:
    """The migration page must be free of placeholder and todo markers left by
    editors or generators."""

    def test_no_todo_markers(self, migration_text):
        assert_text_not_contains(migration_text, "TODO")

    def test_no_placeholder_markers(self, migration_text):
        assert_text_not_contains(migration_text, "PLACEHOLDER")


class TestMigrationServices:
    """Every Azure service covered by the migration domain page must appear."""

    def test_azure_migrate_present(self, migration_text):
        assert "**Azure Migrate**" in migration_text

    def test_azure_database_migration_service_present(self, migration_text):
        assert "**Azure Database Migration Service**" in migration_text

    def test_azure_data_box_present(self, migration_text):
        assert "**Azure Data Box**" in migration_text

    def test_azure_site_recovery_present(self, migration_text):
        assert "**Azure Site Recovery**" in migration_text

    def test_azure_arc_present(self, migration_text):
        assert "**Azure Arc**" in migration_text

    def test_app_service_migration_assistant_present(self, migration_text):
        assert "**App Service Migration Assistant**" in migration_text

    def test_azure_data_factory_present(self, migration_text):
        assert "**Azure Data Factory**" in migration_text

    def test_storage_migration_service_present(self, migration_text):
        assert "**Storage Migration Service**" in migration_text


class TestMigrationTables:
    """The migration page must include every required comparison and step table."""

    def test_service_comparison_table_header(self, migration_text):
        assert (
            "| Service | Abbreviation | Source Type | Pattern | Key Capability |" in migration_text
        )

    def test_service_comparison_separator_row(self, migration_text):
        header = "| Service | Abbreviation | Source Type | Pattern | Key Capability |"
        assert _table_separator_cell_count(migration_text, header) == 5

    def test_migration_phases_table_present(self, migration_text):
        assert "| Phase | Activity | Tools Used |" in migration_text

    def test_migration_phases_present(self, migration_text):
        assert "**Discover**" in migration_text
        assert "**Assess**" in migration_text
        assert "**Migrate**" in migration_text
        assert "**Optimise**" in migration_text
        assert "**Secure & Manage**" in migration_text

    def test_dms_modes_table_present(self, migration_text):
        assert "| Mode | Downtime | Use Case |" in migration_text

    def test_dms_modes_present(self, migration_text):
        assert "**Offline**" in migration_text
        assert "**Online**" in migration_text

    def test_dms_source_to_target_matrix_header(self, migration_text):
        assert "| Source | Target Options |" in migration_text

    def test_databox_product_family_table_header(self, migration_text):
        assert "| Product | Capacity | Use Case |" in migration_text

    def test_asma_steps_table_header(self, migration_text):
        assert "| Step | What Happens |" in migration_text

    def test_sms_steps_table_header(self, migration_text):
        assert "| Step | Activity |" in migration_text


class TestMigrationExamTips:
    """At least six exam tip callouts must be present in the migration page."""

    def test_at_least_six_exam_tip_callouts(self, migration_text):
        assert migration_text.count("> **Exam tip:**") >= 6, (
            "Expected at least six '> **Exam tip:**' callouts in the migration page"
        )

    def test_dms_modes_exam_tip_present(self, migration_text):
        assert_text_contains(
            migration_text,
            "Online migration to Azure SQL Managed Instance",
        )

    def test_data_box_exam_tip_present(self, migration_text):
        assert_text_contains(
            migration_text,
            "Data Box is a one-time bulk transfer",
        )


class TestMigrationDecisionFlow:
    """The embedded Migration Decision Flow mermaid diagram must use flowchart TD."""

    def test_mermaid_block_present(self, migration_text):
        assert "```mermaid" in migration_text

    def test_decision_flow_uses_flowchart_td(self, migration_text):
        assert "flowchart TD" in _decision_flow_block(migration_text)

    def test_no_graph_td_in_decision_flow(self, migration_text):
        # The decision flow must use flowchart TD, not graph TD.
        assert "graph TD" not in _decision_flow_block(migration_text)
