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
from conftest import REPO_ROOT, assert_text_not_contains

MIGRATION_MD = REPO_ROOT / "docs" / "azure" / "files" / "migration" / "migration.md"

REQUIRED_SECTIONS = (
    "Azure Migration Services Overview",
    "Azure Migrate in Detail",
    "Azure Database Migration Service (DMS)",
    "Azure Data Box",
    "Azure Site Recovery as a Migration Tool",
    "App Service Migration Assistant",
    "Storage Migration Service (SMS)",
    "Azure Arc for Migration Staging",
    "Migration Decision Flow",
)

DECISION_FLOW_HEADING = "## Migration Decision Flow"


def _is_delimiter_cell(cell: str) -> bool:
    """Return True if a table cell is a valid markdown delimiter entry.

    A delimiter cell may carry a leading and/or trailing colon for alignment and
    must contain at least three dashes.

    Args:
        cell: The raw cell text from a delimiter row.

    Returns:
        True when the cell is a valid delimiter entry.
    """
    core = cell.strip().strip(":")
    return len(core) >= 3 and set(core) == {"-"}


def _is_table_separator_row(line: str) -> bool:
    """Return True if a line is a markdown table delimiter row.

    Args:
        line: A candidate table row.

    Returns:
        True when every cell in the row is a valid delimiter entry.
    """
    cells = line.strip().strip("|").split("|")
    return all(_is_delimiter_cell(cell) for cell in cells)


def _table_separator_cell_count(text: str, header_fragment: str) -> int:
    """Count the cells in the delimiter row that follows a table header.

    The row immediately after the header must be a valid delimiter row. A data
    row (for example one that starts with '|' but contains text) is not accepted
    in its place, so deleting the delimiter row cannot pass silently.

    Args:
        text: The complete document text to inspect.
        header_fragment: Unique substring identifying the header row.

    Returns:
        The number of cells in the delimiter row.

    Raises:
        AssertionError: If the header row is missing or the next non-empty
            table row is not a valid delimiter row.
    """
    lines = text.splitlines()
    header_index = next(
        (index for index, line in enumerate(lines) if header_fragment in line),
        None,
    )
    assert header_index is not None, f"Missing table header containing {header_fragment!r}"

    for line in lines[header_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            break
        if not _is_table_separator_row(stripped):
            break
        return len(stripped.strip("|").split("|"))

    raise AssertionError(f"No valid table delimiter row found after header {header_fragment!r}")


def _h2_headings(text: str) -> set[str]:
    """Return the text of every level-2 heading in the document.

    Only lines starting with exactly '## ' are collected: '### ...' lines do
    not start with '## ' because their third character is '#', so demoting a
    section to a third-level heading removes it from this set.

    Args:
        text: The complete document text to inspect.

    Returns:
        The set of level-2 heading texts, without the leading '## ' marker.
    """
    return {line[3:].strip() for line in text.splitlines() if line.startswith("## ")}


def _table_data_rows(text: str, header_fragment: str) -> list[str]:
    """Return the data rows of the markdown table whose header contains the fragment.

    The header must be immediately followed by a valid delimiter row; data rows
    are the following non-empty lines that still look like table rows. The scan
    stops at the first blank line or the first line that is not a table row.

    Args:
        text: The complete document text to inspect.
        header_fragment: Unique substring identifying the header row.

    Returns:
        The raw text of each data row, without the surrounding blank lines.

    Raises:
        AssertionError: If the header is missing, the delimiter row is missing,
            or the table has no data rows.
    """
    lines = text.splitlines()
    header_index = next(
        (index for index, line in enumerate(lines) if header_fragment in line),
        None,
    )
    assert header_index is not None, f"Missing table header containing {header_fragment!r}"

    delimiter = lines[header_index + 1] if header_index + 1 < len(lines) else ""
    assert _is_table_separator_row(delimiter.strip()), (
        f"Missing table delimiter row after header {header_fragment!r}"
    )

    rows: list[str] = []
    for line in lines[header_index + 2 :]:
        stripped = line.strip()
        if not stripped.startswith("|"):
            break
        rows.append(stripped)
    assert rows, f"No data rows found in the table headed by {header_fragment!r}"
    return rows


def _assert_table_row(text: str, header_fragment: str, *needles: str) -> None:
    """Assert the table headed by header_fragment contains a row with all needles.

    Args:
        text: The complete document text to inspect.
        header_fragment: Unique substring identifying the header row.
        *needles: Substrings that must all occur in the same data row.

    Raises:
        AssertionError: If no data row contains every needle.
    """
    rows = _table_data_rows(text, header_fragment)
    matches = [row for row in rows if all(needle in row for needle in needles)]
    assert matches, (
        f"No data row in the table headed by {header_fragment!r} contains all of "
        f"{needles!r}; data rows: {rows}"
    )


@pytest.fixture(scope="module")
def migration_text():
    """Return the full text of the Azure Migration page."""
    return MIGRATION_MD.read_text(encoding="utf-8")


def _section_body(text: str, heading: str) -> str:
    """Return the body of the section that starts at the exact H2 heading.

    The body starts on the line after the heading and ends before the next
    level-2 heading. Matching the complete heading line means a demoted
    '### Migration Decision Flow' heading cannot satisfy the lookup.

    Args:
        text: The complete document text to inspect.
        heading: The exact level-2 heading line to locate.

    Returns:
        The section body, without the heading and without any following
        level-2 heading.

    Raises:
        AssertionError: If no line in the document equals heading.
    """
    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if line == heading),
        None,
    )
    assert start is not None, f"Missing required H2 heading {heading!r}"

    body: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return "\n".join(body)


def _mermaid_blocks(text: str) -> list[str]:
    """Return the bodies of every fenced code block labelled mermaid.

    A mermaid block is only a block when a closing fence is present.  The
    repository's mermaid extractor uses a regex that requires a closing fence,
    so an unterminated block is dropped silently: the diagram and every line
    after it would disappear from the rendered page while unrelated content
    assertions still passed.

    Args:
        text: The text to scan.

    Returns:
        The body of each '```mermaid' block, in document order.

    Raises:
        AssertionError: If a '```mermaid' block is never closed.
    """
    blocks: list[str] = []
    current: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if current is None:
            if stripped.startswith("```mermaid"):
                current = []
            continue
        if stripped.startswith("```"):
            blocks.append("\n".join(current))
            current = None
        else:
            current.append(line)
    if current is not None:
        raise AssertionError(
            "Unterminated mermaid code block: a '```mermaid' opening fence has "
            "no matching closing fence"
        )
    return blocks


def _decision_flow_blocks(text: str) -> list[str]:
    """Return the mermaid code blocks contained in the Decision Flow section."""
    return _mermaid_blocks(_section_body(text, DECISION_FLOW_HEADING))


def _decision_flow_block(text: str) -> str:
    """Return the sole mermaid code block in the Migration Decision Flow section.

    Args:
        text: The complete document text to inspect.

    Returns:
        The body of the single mermaid code block in the section.

    Raises:
        AssertionError: If the section is missing or does not contain exactly
            one mermaid code block.
    """
    blocks = _decision_flow_blocks(text)
    assert len(blocks) == 1, (
        f"Expected exactly one mermaid code block in section "
        f"{DECISION_FLOW_HEADING!r}, found {len(blocks)}"
    )
    return blocks[0]


def _exam_tip_blocks(text: str) -> list[str]:
    """Return every exam-tip callout in the document.

    An exam-tip callout is a blockquote that starts with a line beginning with
    ``> **Exam tip:**`` and includes every following line that starts with
    ``>``. Collecting the whole callout — not just its opening line — lets
    assertions check that a phrase belongs to an exam tip rather than merely
    appearing somewhere on the page.

    Args:
        text: The complete document text to inspect.

    Returns:
        The raw text of every exam-tip callout, including the opening
        ``> **Exam tip:**`` line, in document order.
    """
    blocks: list[str] = []
    current: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("> **Exam tip:**"):
            if current is not None:
                blocks.append("\n".join(current))
            current = [line]
        elif current is not None and stripped.startswith(">"):
            current.append(line)
        elif current is not None:
            blocks.append("\n".join(current))
            current = None
    if current is not None:
        blocks.append("\n".join(current))
    return blocks


def _assert_exam_tip_contains(text: str, phrase: str) -> None:
    """Assert that a phrase appears inside one of the page's exam-tip callouts.

    Args:
        text: The complete document text to inspect.
        phrase: Substring that must occur within a single exam-tip callout.

    Raises:
        AssertionError: If no exam-tip callout contains the phrase.
    """
    blocks = _exam_tip_blocks(text)
    assert any(phrase in block for block in blocks), (
        f"Expected {phrase!r} to appear inside an exam-tip callout; exam tips found: {blocks}"
    )


# ── docs/azure/files/migration/migration.md — file and header contract ──────────────


class TestMigrationFileExists:
    """docs/azure/files/migration/migration.md must exist."""

    def test_migration_file_exists(self):
        assert MIGRATION_MD.exists(), f"{MIGRATION_MD} does not exist"


class TestMigrationHeader:
    """The migration page must begin with the '# Migration' top-level heading
    followed by every required second-level section."""

    def test_top_level_heading_present(self, migration_text):
        # Anchor to the start of the document: a plain '# Migration' substring would
        # also match "### Migration Phases" and "## Migration Decision Flow".
        lines = migration_text.splitlines()
        assert lines, "Migration page is empty"
        assert lines[0].strip() == "# Migration", (
            "Migration page must begin with a '# Migration' top-level heading, "
            f"found {lines[0].strip()!r}"
        )

    def test_required_section_headings_present(self, migration_text):
        headings = _h2_headings(migration_text)
        missing = [heading for heading in REQUIRED_SECTIONS if heading not in headings]
        assert not missing, "Migration page is missing required H2 section headings: " + ", ".join(
            missing
        )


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

    def test_dms_source_to_target_matrix_row(self, migration_text):
        _assert_table_row(
            migration_text,
            "| Source | Target Options |",
            "SQL Server (on-prem / IaaS)",
            "Azure SQL Managed Instance",
        )

    def test_databox_product_family_header(self, migration_text):
        assert "| Product | Capacity | Use Case |" in migration_text

    def test_databox_product_family_row(self, migration_text):
        _assert_table_row(
            migration_text,
            "| Product | Capacity | Use Case |",
            "Data Box Heavy",
            "770 TB usable",
        )

    def test_asma_steps_table_header(self, migration_text):
        assert "| Step | What Happens |" in migration_text

    def test_asma_steps_table_row(self, migration_text):
        _assert_table_row(
            migration_text,
            "| Step | What Happens |",
            "Readiness report",
            "blockers",
        )

    def test_sms_steps_table_header(self, migration_text):
        assert "| Step | Activity |" in migration_text

    def test_sms_steps_table_row(self, migration_text):
        _assert_table_row(
            migration_text,
            "| Step | Activity |",
            "Cutover",
            "name and IP",
        )


class TestMigrationExamTips:
    """At least six exam tip callouts must be present in the migration page."""

    def test_at_least_six_exam_tip_callouts(self, migration_text):
        blocks = _exam_tip_blocks(migration_text)
        assert len(blocks) >= 6, (
            "Expected at least six '> **Exam tip:**' callouts in the migration page, "
            f"found {len(blocks)}"
        )

    def test_dms_modes_exam_tip_present(self, migration_text):
        _assert_exam_tip_contains(
            migration_text,
            "Online migration to Azure SQL Managed Instance",
        )

    def test_data_box_exam_tip_present(self, migration_text):
        _assert_exam_tip_contains(
            migration_text,
            "Data Box is a one-time bulk transfer",
        )


class TestMigrationDecisionFlow:
    """The embedded Migration Decision Flow mermaid diagram must use flowchart TD."""

    def test_mermaid_block_present(self, migration_text):
        block = _decision_flow_block(migration_text)
        assert block.strip(), "Migration Decision Flow section contains an empty mermaid block"

    def test_decision_flow_uses_flowchart_td(self, migration_text):
        block = _decision_flow_block(migration_text)
        diagram_lines = block.strip().splitlines()
        assert diagram_lines and diagram_lines[0].strip() == "flowchart TD", (
            "Migration Decision Flow diagram must start with 'flowchart TD'"
        )

    def test_decision_flow_contains_key_nodes(self, migration_text):
        block = _decision_flow_block(migration_text)
        for token in ("DMS online migration", "Azure Data Box", "Storage Migration Service"):
            assert token in block, (
                f"Migration Decision Flow diagram is missing expected node {token!r}"
            )

    def test_no_graph_td_in_decision_flow(self, migration_text):
        # The decision flow must use flowchart TD, not graph TD.
        block = _decision_flow_block(migration_text)
        assert "graph TD" not in block
