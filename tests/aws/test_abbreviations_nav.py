"""Tests for AWS abbreviations content and navigation.

Verifies that:
  - docs/aws/files/abbreviations/abbreviations.md exists with # ABBREVIATIONS heading
  - docs/aws/files/abbreviations/abbreviations.md contains a table with
    Abbreviation and Definition columns
  - mkdocs.yml has Abbreviations nav entry as first child under AWS (before Exam Coverage)
  - docs/aws/files/exams/exams.md has Abbreviations as first data row in the table
"""

import re

import pytest
import yaml
from conftest import REPO_ROOT, unescape_abbrev_text

AWS_ABBREV_MD = REPO_ROOT / "docs" / "aws" / "files" / "abbreviations" / "abbreviations.md"
MKDOCS_YML = REPO_ROOT / "mkdocs.yml"
AWS_EXAMS_MD = REPO_ROOT / "docs" / "aws" / "files" / "exams" / "exams.md"

# Key abbreviations that must appear in the AWS abbreviations table
AWS_REQUIRED_ABBREVIATIONS = [
    "ACL",
    "AMI",
    "ARN",
    "AZ",
    "CDN",
    "DNS",
    "EC2",
    "IAM",
    "KMS",
    "RDS",
    "S3",
    "SNS",
    "SQS",
    "VPC",
    "WAF",
]

# Every abbreviation in the reference table, in file order. Pinning the full
# sequence (not just a lower bound) makes row loss or reordering fail loudly.
EXPECTED_ABBREVIATIONS = (
    "ACL",
    "ACM",
    "ALB",
    "AMI",
    "ARN",
    "AZ",
    "CDN",
    "CIDR",
    "CMK",
    "CPU",
    "CRR",
    "DAX",
    "DLQ",
    "DNS",
    "DR",
    "DRT",
    "EBS",
    "EC2",
    "ECS",
    "EFS",
    "EKS",
    "ETL",
    "FIFO",
    "GPU",
    "HA",
    "IA",
    "IAM",
    "KMS",
    "MFA",
    "ML",
    "MTBF",
    "MTTR",
    "NAT",
    "NFS",
    "NLB",
    "OIDC",
    "OLAP",
    "OU",
    "PII",
    "RDS",
    "RPO",
    "RTO",
    "S3",
    "SAML",
    "SCP",
    "SIEM",
    "SLA",
    "SNS",
    "SQL",
    "SQS",
    "SSE",
    "SSO",
    "STS",
    "TCP",
    "TLS",
    "TPS",
    "UDP",
    "VPC",
    "VPN",
    "WAF",
)


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def aws_abbrev_text():
    return AWS_ABBREV_MD.read_text()


@pytest.fixture(scope="module")
def mkdocs_config():
    # mkdocs.yml uses !!python/name: tags that yaml.safe_load cannot handle.
    # Register a constructor that treats unknown python/* tags as plain strings.
    loader_class = yaml.SafeLoader

    def _python_name_constructor(loader, tag_suffix, node):
        return loader.construct_scalar(node)

    loader_class.add_multi_constructor(
        "tag:yaml.org,2002:python/name:",
        _python_name_constructor,
    )
    return yaml.load(MKDOCS_YML.read_text(), Loader=loader_class)


@pytest.fixture(scope="module")
def aws_exams_text():
    return AWS_EXAMS_MD.read_text()


# ── AWS abbreviations file tests ─────────────────────────────────────────────


class TestAbbreviationUnescaping:
    """Abbreviation text is unescaped without rewriting hyphens or Unicode.

    The non-ASCII literals in the cases below (fullwidth ``EC2``, the ``fi``
    ligature and a combining acute accent) are NFKC-changing. The identity
    assertions are the regression coverage: the helper must not apply
    ``unicodedata.normalize`` or otherwise rewrite them.
    """

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("EC2-Classic", "EC2-Classic"),
            ("CloudFront-S3", "CloudFront-S3"),
            ("EC2&amp;S3", "EC2&S3"),
            ("&lt;b&gt;EC2&lt;/b&gt;", "<b>EC2</b>"),
            ("EC2-Classic &amp; S3", "EC2-Classic & S3"),
            ("\uff25\uff23\uff32", "\uff25\uff23\uff32"),
            ("\ufb01", "\ufb01"),
            ("e\u0301", "e\u0301"),
        ],
    )
    def test_unescape_preserves_hyphens_and_entities(self, raw: str, expected: str) -> None:
        assert unescape_abbrev_text(raw) == expected


class TestEscapedBackslashRuns:
    """A pipe is a column delimiter only after an even run of backslashes."""

    @pytest.mark.parametrize(
        ("run", "expected_cells"),
        [
            (0, 3),
            (1, 2),
            (2, 3),
            (3, 2),
            (4, 3),
        ],
    )
    def test_pipe_delimiter_parity(self, run: int, expected_cells: int) -> None:
        line = "| A " + "\\" * run + "| B | C |"
        assert len(_split_table_row(line)) == expected_cells

    def test_double_backslash_before_pipe_is_a_delimiter(self) -> None:
        cells = _split_table_row(r"| A \\| B | C |")
        assert len(cells) == 3, cells
        assert cells[0].endswith("\\"), cells
        assert cells[1] == "B", cells

    def test_triple_backslash_before_pipe_stays_in_cell(self) -> None:
        cells = _split_table_row(r"| A \\\| B | C |")
        assert len(cells) == 2, cells
        assert "|" in cells[0], cells
        assert cells[1] == "C", cells

    def test_trailing_double_backslash_pipe_is_a_delimiter(self) -> None:
        cells = _split_table_row("| A \\\\|")
        assert cells == ["A \\\\"], cells

    def test_parse_rejects_row_with_double_backslash_pipe(self) -> None:
        text = (
            "| Abbreviation | Definition |\n"
            "| --- | --- |\n"
            r"| EC2-Classic | A \\| B |"
        )
        with pytest.raises(ValueError, match="expected 2 cells"):
            _parse_abbrev_rows(text)


_SEPARATOR_CELL_RE = re.compile(r"^:?-+:?$")


def _backslash_run_length(text: str, index: int) -> int:
    """Return the number of consecutive backslashes immediately before ``index``.

    Args:
        text: The string to inspect.
        index: The index immediately after the run to count.

    Returns:
        The number of consecutive backslashes ending at ``index - 1``, or ``0``
        when the preceding character is not a backslash.
    """
    count = 0
    position = index - 1
    while position >= 0 and text[position] == "\\":
        count += 1
        position -= 1
    return count


def _is_escaped(text: str, index: int) -> bool:
    """Return whether the character at ``index`` is escaped by a backslash.

    A backslash escapes only the single character that follows it, so a
    character is escaped only when an odd number of consecutive backslashes
    precedes it. A pipe preceded by two backslashes is therefore a column
    delimiter, while a pipe preceded by three is literal text inside a cell.

    Args:
        text: The string to inspect.
        index: The index of the character to test.

    Returns:
        ``True`` when the character at ``index`` is preceded by an odd run of
        backslashes, else ``False``.
    """
    if index <= 0:
        return False
    return _backslash_run_length(text, index) % 2 == 1


def _split_table_row(line: str) -> list[str]:
    """Split a Markdown table row on unescaped pipes.

    A pipe preceded by an odd run of backslashes is literal text inside a cell
    and is unescaped to ``|``; a pipe preceded by an even run (including no
    backslash at all) is a column delimiter. Leading and trailing pipes are
    delimiters only when they are unescaped, so a row that omits its closing
    delimiter keeps a trailing escaped pipe in its last cell.

    Args:
        line: One line from a Markdown table.

    Returns:
        The row's cells, stripped and with ``\\|`` unescaped to ``|``.
    """
    stripped = line.strip()
    if stripped.startswith("|") and not _is_escaped(stripped, 0):
        stripped = stripped[1:]
    if stripped.endswith("|") and not _is_escaped(stripped, len(stripped) - 1):
        stripped = stripped[:-1]

    cells: list[str] = []
    start = 0
    for index, char in enumerate(stripped):
        if char == "|" and not _is_escaped(stripped, index):
            cells.append(stripped[start:index].replace("\\|", "|").strip())
            start = index + 1
    cells.append(stripped[start:].replace("\\|", "|").strip())
    return cells


def _find_abbrev_table(text: str) -> tuple[int, list[str], list[str]]:
    """Return the header row index, header cells, and separator cells.

    Locates the first two-column pipe table whose header row is exactly
    ``Abbreviation | Definition`` (both cells compared case-insensitively) and
    returns its header row index, its header cells, and the cells of the
    alignment separator row, exactly as the table parser sees them.

    Args:
        text: The contents of the AWS abbreviations Markdown file.

    Returns:
        The header row index, the header cells, and the separator cells.

    Raises:
        ValueError: If the table has no header row or no separator row. When
            no full-width header matches, the message names the header row
            that only had an ``Abbreviation`` first cell, if one was seen.
    """
    lines = text.splitlines()
    first_cell_candidate: list[str] | None = None
    for index, line in enumerate(lines):
        if not line.strip().startswith("|"):
            continue
        header = _split_table_row(line)
        if len(header) != 2 or header[0].lower() != "abbreviation":
            continue
        first_cell_candidate = header
        if header[1].lower() != "definition":
            continue
        if index + 1 >= len(lines):
            raise ValueError("Abbreviations table has no separator row")
        return index, header, _split_table_row(lines[index + 1])
    hint = (
        f" (last header with an 'Abbreviation' first cell: {first_cell_candidate!r})"
        if first_cell_candidate is not None
        else ""
    )
    raise ValueError(f"No '| Abbreviation | Definition |' header row found{hint}")


def _parse_abbrev_rows(text: str) -> list[tuple[str, str]]:
    """Return ``(abbreviation, definition)`` pairs from the abbreviations table.

    The table is located by its header row, so unrelated pipe-delimited prose
    outside the table is ignored. Rows inside the table are validated: any line
    starting with ``|`` that does not produce exactly two cells raises
    ``ValueError`` instead of being silently dropped. A pipe preceded by an odd
    run of backslashes is escaped and stays inside its cell; a pipe preceded
    by an even run (including no backslash) is a column delimiter. Alignment
    separators (``:---``, ``---:``, ``:---:``) are recognised.

    Args:
        text: The contents of the AWS abbreviations Markdown file.

    Returns:
        One ``(abbreviation, definition)`` pair per data row, in file order.

    Raises:
        ValueError: If the table header, its separator, or any data row is
            malformed.
    """
    header_index, _header, separator = _find_abbrev_table(text)
    if len(separator) != 2 or not all(_SEPARATOR_CELL_RE.match(cell) for cell in separator):
        raise ValueError(
            "Expected a two-column alignment separator after the abbreviations "
            f"header, got {separator!r}"
        )

    lines = text.splitlines()
    rows = []
    for line_number in range(header_index + 2, len(lines)):
        line = lines[line_number]
        stripped = line.strip()
        if not stripped.startswith("|"):
            break
        cells = _split_table_row(stripped)
        if len(cells) != 2:
            raise ValueError(
                f"Malformed abbreviation table row at line {line_number + 1}: "
                f"expected 2 cells, got {len(cells)}: {line!r}"
            )
        if all(_SEPARATOR_CELL_RE.match(cell) for cell in cells):
            raise ValueError(f"Unexpected separator row at line {line_number + 1}: {line!r}")
        rows.append((cells[0], cells[1]))
    return rows


def _abbreviation_diff_message(actual: list[str], expected: list[str]) -> str:
    """Describe how parsed abbreviation rows differ from the pinned sequence.

    Args:
        actual: Abbreviation values in file order.
        expected: Pinned abbreviation values in file order.

    Returns:
        A message naming missing and unexpected values, noting that the same
        values appear with different multiplicities or in a different order,
        confirming that the sequences match, or naming the first index where
        they diverge.
    """
    if actual == expected:
        return (
            "Parsed abbreviation rows match the pinned sequence; "
            f"expected {len(expected)} rows, got {len(actual)}"
        )
    missing = sorted(set(expected) - set(actual))
    unexpected = sorted(set(actual) - set(expected))
    if missing or unexpected:
        details = f"missing: {missing}; unexpected: {unexpected}"
    elif len(actual) != len(expected):
        details = "the same abbreviations are present with different multiplicities"
    else:
        details = "the same abbreviations are present in a different order"
    first_difference = next(
        (
            index
            for index in range(min(len(actual), len(expected)))
            if actual[index] != expected[index]
        ),
        None,
    )
    position = f" at index {first_difference}" if first_difference is not None else ""
    return (
        f"Parsed abbreviation rows do not match the pinned sequence; "
        f"expected {len(expected)} rows, got {len(actual)}{position}; {details}"
    )


def _assert_hyphens_survive_unescaping(rows: list[tuple[str, str]]) -> None:
    """Assert that unescaping preserves hyphens and entity-free text.

    Full equality is only asserted for rows without ``&`` because an entity
    legitimately changes the text. Every row, entity-free or not, is checked
    per cell for hyphen preservation so an entity cannot mask a hyphen rewrite.

    Args:
        rows: ``(abbreviation, definition)`` pairs to check.
    """

    def hyphen_count(text: str) -> int:
        return text.count("-")

    for abbrev, definition in rows:
        unescaped_abbrev = unescape_abbrev_text(abbrev)
        unescaped_definition = unescape_abbrev_text(definition)
        for label, raw, normalised in (
            ("abbreviation", abbrev, unescaped_abbrev),
            ("definition", definition, unescaped_definition),
        ):
            assert hyphen_count(normalised) == hyphen_count(raw), (
                f"Unescaping {label} changed the hyphen count: "
                f"{raw.count('-')} -> {normalised.count('-')} in {raw!r} -> {normalised!r}"
            )
        if "&" not in abbrev and "&" not in definition:
            assert (unescaped_abbrev, unescaped_definition) == (abbrev, definition), (
                "Unescaping entity-free hyphenated content changed it: "
                f"{abbrev!r}/{definition!r} -> "
                f"{unescaped_abbrev!r}/{unescaped_definition!r}"
            )


class TestAbbreviationContentUnescaping:
    """The stored table keeps its hyphens and unescapes its entities."""

    def test_parsed_table_matches_pinned_abbreviations(self, aws_abbrev_text):
        rows = _parse_abbrev_rows(aws_abbrev_text)
        actual = [abbrev for abbrev, _ in rows]
        assert actual == list(EXPECTED_ABBREVIATIONS), _abbreviation_diff_message(
            actual, list(EXPECTED_ABBREVIATIONS)
        )

    def test_hyphenated_table_cells_survive_unescaping(self, aws_abbrev_text):
        rows = _parse_abbrev_rows(aws_abbrev_text)
        hyphenated = [
            (abbrev, definition)
            for abbrev, definition in rows
            if "-" in abbrev or "-" in definition
        ]
        assert hyphenated, "Expected hyphenated table content to exercise the hyphen rule"
        _assert_hyphens_survive_unescaping(hyphenated)

    def test_hyphenated_entity_row_survives_unescaping(self) -> None:
        """An entity in a hyphenated row is decoded without rewriting hyphens."""
        text = (
            "| Abbreviation | Definition |\n"
            "| --- | --- |\n"
            "| EC2-Classic&amp;Linux | EC2-Classic &amp; S3 |\n"
            "| RDS | RDS &amp; S3 |\n"
        )
        rows = _parse_abbrev_rows(text)
        _assert_hyphens_survive_unescaping(rows)
        # The helper skips its full identity check for rows containing '&', so
        # assert the decoded rows explicitly: entities become characters and
        # hyphens are untouched.
        assert [
            (unescape_abbrev_text(abbrev), unescape_abbrev_text(definition))
            for abbrev, definition in rows
        ] == [
            ("EC2-Classic&Linux", "EC2-Classic & S3"),
            ("RDS", "RDS & S3"),
        ]

    def test_entities_are_unescaped_in_fixture_rows(self):
        text = (
            "| Abbreviation | Definition |\n"
            "| --- | --- |\n"
            "| RDS | RDS &amp; S3 |\n"
            "| EC2-Classic | EC2-Classic &amp; S3 |\n"
            "| ESCAPED | A \\| B &amp; C |\n"
        )
        rows = _parse_abbrev_rows(text)
        assert [
            (unescape_abbrev_text(abbrev), unescape_abbrev_text(definition))
            for abbrev, definition in rows
        ] == [
            ("RDS", "RDS & S3"),
            ("EC2-Classic", "EC2-Classic & S3"),
            ("ESCAPED", "A | B & C"),
        ]

    def test_keeps_trailing_escaped_pipe_without_closing_delimiter(self) -> None:
        text = "| Abbreviation | Definition |\n| --- | --- |\n| RDS | A \\| B\n"
        assert _parse_abbrev_rows(text) == [("RDS", "A | B")]

    @pytest.mark.parametrize(
        "separator",
        (":---|:---:|", "---:|---:", ":---|---:", "---|:---:", "---:|---"),
    )
    def test_parser_accepts_alignment_separators(self, separator: str) -> None:
        text = f"| Abbreviation | Definition |\n{separator}\n| RDS | RDS &amp; S3 |\n"
        rows = _parse_abbrev_rows(text)
        assert [
            (unescape_abbrev_text(abbrev), unescape_abbrev_text(definition))
            for abbrev, definition in rows
        ] == [("RDS", "RDS & S3")]

    @pytest.mark.parametrize(
        ("text", "match"),
        [
            pytest.param(
                "| Name | Definition |\n| --- | --- |\n| RDS | value |\n",
                "header row found",
                id="missing-header",
            ),
            pytest.param(
                "| Abbreviation | Definition |\n",
                "no separator row",
                id="missing-separator",
            ),
            pytest.param(
                "| Abbreviation | Definition |\n| --- |\n| RDS | value |\n",
                "two-column alignment separator",
                id="malformed-separator",
            ),
            pytest.param(
                "| Abbreviation | Definition |\n| --- | --- |\n| RDS | RDS &amp; S3 | extra |\n",
                "expected 2 cells",
                id="malformed-data-row",
            ),
            pytest.param(
                "| Abbreviation | Definition |\n| --- | --- |\n| --- | --- |\n",
                "Unexpected separator row",
                id="unexpected-separator",
            ),
        ],
    )
    def test_parser_rejects_malformed_input(self, text: str, match: str) -> None:
        with pytest.raises(ValueError, match=match):
            _parse_abbrev_rows(text)


class TestFindAbbrevTableHeader:
    """The table locator requires the documented two-cell header."""

    def test_accepts_definition_second_cell(self) -> None:
        text = "| Abbreviation | Definition |\n| --- | --- |\n| RDS | value |\n"
        header_index, header, separator = _find_abbrev_table(text)
        assert header_index == 0
        assert header == ["Abbreviation", "Definition"]
        assert separator == ["---", "---"]

    def test_rejects_other_second_header_cell(self) -> None:
        text = "| Abbreviation | Term |\n| --- | --- |\n| RDS | value |\n"
        with pytest.raises(ValueError, match=r"header row found.*'Term'"):
            _find_abbrev_table(text)


class TestAbbreviationDiffMessage:
    """The diff helper covers each mismatch branch and the first divergence."""

    @pytest.mark.parametrize(
        ("actual", "expected", "fragments"),
        [
            pytest.param(
                ["RDS"],
                ["EC2", "S3"],
                ["missing: ['EC2', 'S3']", "unexpected: ['RDS']", " at index 0"],
                id="missing-and-unexpected",
            ),
            pytest.param(
                ["EC2", "EC2"],
                ["EC2"],
                ["different multiplicities", "expected 1 rows, got 2"],
                id="different-multiplicities",
            ),
            pytest.param(
                ["EC2", "S3"],
                ["S3", "EC2"],
                ["different order", " at index 0"],
                id="different-order",
            ),
            pytest.param(
                ["EC2", "S3", "X"],
                ["EC2", "S3", "Y"],
                ["missing: ['Y']", "unexpected: ['X']", " at index 2"],
                id="first-difference-index",
            ),
            pytest.param(
                ["EC2", "S3"],
                ["EC2", "S3"],
                ["match the pinned sequence", "expected 2 rows, got 2"],
                id="identical",
            ),
        ],
    )
    def test_describes_diff_branches(
        self, actual: list[str], expected: list[str], fragments: list[str]
    ) -> None:
        message = _abbreviation_diff_message(actual, expected)
        for fragment in fragments:
            assert fragment in message, f"{fragment!r} not in: {message!r}"


class TestAwsAbbreviationsFileExists:
    """docs/aws/files/abbreviations/abbreviations.md must exist."""

    def test_file_exists(self):
        assert AWS_ABBREV_MD.exists(), (
            f"{AWS_ABBREV_MD} does not exist — create it with # ABBREVIATIONS heading"
        )


class TestAwsAbbreviationsHeading:
    """The AWS abbreviations file must start with # ABBREVIATIONS."""

    def test_heading_present(self, aws_abbrev_text):
        assert "# ABBREVIATIONS" in aws_abbrev_text


class TestAwsAbbreviationsTableStructure:
    """The AWS abbreviations file must contain a two-column Markdown table."""

    def test_table_header_present(self, aws_abbrev_text):
        _, header, _ = _find_abbrev_table(aws_abbrev_text)
        assert [cell.lower() for cell in header] == ["abbreviation", "definition"]

    def test_table_separator_present(self, aws_abbrev_text):
        _, _, separator = _find_abbrev_table(aws_abbrev_text)
        assert len(separator) == 2
        assert all(_SEPARATOR_CELL_RE.match(cell) for cell in separator)


class TestAwsAbbreviationsAlphaOrder:
    """Abbreviations must appear in alphabetical order (first column)."""

    def test_alphabetically_sorted(self, aws_abbrev_text):
        abbrevs = [abbrev for abbrev, _ in _parse_abbrev_rows(aws_abbrev_text)]
        assert abbrevs == sorted(abbrevs), f"Abbreviations are not sorted: {abbrevs}"


class TestAwsRequiredAbbreviations:
    """Key AWS abbreviations must be present in the table."""

    @pytest.mark.parametrize("abbrev", AWS_REQUIRED_ABBREVIATIONS)
    def test_abbreviation_present(self, aws_abbrev_text, abbrev):
        assert abbrev in aws_abbrev_text, (
            f"Expected abbreviation '{abbrev}' not found in aws abbreviations.md"
        )


# ── AWS navigation tests ─────────────────────────────────────────────────────


class TestAwsAbbreviationsNav:
    """Abbreviations must be the first child under AWS with correct file path."""

    def test_abbreviations_nav_entry_present(self, mkdocs_config):
        csp_section = next(
            (
                item["Cloud Service Providers"]
                for item in mkdocs_config["nav"]
                if "Cloud Service Providers" in item
            ),
            None,
        )
        aws_section = next(
            (item["AWS"] for item in csp_section if "AWS" in item),
            None,
        )
        entry_keys = [next(iter(e.keys())) for e in aws_section]
        assert "Abbreviations" in entry_keys, "Abbreviations entry not found in AWS nav"

    def test_abbreviations_points_to_correct_file(self, mkdocs_config):
        csp_section = next(
            (
                item["Cloud Service Providers"]
                for item in mkdocs_config["nav"]
                if "Cloud Service Providers" in item
            ),
            None,
        )
        aws_section = next(
            (item["AWS"] for item in csp_section if "AWS" in item),
            None,
        )
        abbrev_entry = next(
            (e["Abbreviations"] for e in aws_section if "Abbreviations" in e),
            None,
        )
        assert abbrev_entry == "aws/files/abbreviations/abbreviations.md", (
            f"AWS Abbreviations nav points to '{abbrev_entry}', expected "
            "'aws/files/abbreviations/abbreviations.md'"
        )

    def test_abbreviations_before_exam_coverage(self, mkdocs_config):
        csp_section = next(
            (
                item["Cloud Service Providers"]
                for item in mkdocs_config["nav"]
                if "Cloud Service Providers" in item
            ),
            None,
        )
        aws_section = next(
            (item["AWS"] for item in csp_section if "AWS" in item),
            None,
        )
        entry_keys = [next(iter(e.keys())) for e in aws_section]
        abbrev_idx = entry_keys.index("Abbreviations")
        exam_idx = entry_keys.index("Exam Coverage")
        assert abbrev_idx < exam_idx, (
            f"Abbreviations (index {abbrev_idx}) must come before "
            f"Exam Coverage (index {exam_idx}) in AWS nav"
        )


# ── AWS exams.md tests ───────────────────────────────────────────────────────


class TestAwsExamsAbbreviationsRow:
    """docs/aws/files/exams/exams.md must have Abbreviations as first data row."""

    def test_abbreviations_row_present(self, aws_exams_text):
        assert "[Abbreviations](../abbreviations/abbreviations.md)" in aws_exams_text

    def test_abbreviations_is_first_data_row(self, aws_exams_text):
        lines = aws_exams_text.splitlines()
        data_rows = [
            ln
            for ln in lines
            if ln.strip().startswith("|") and "---" not in ln and "Section" not in ln
        ]
        assert len(data_rows) > 0, "No data rows found in aws exams.md table"
        assert "[Abbreviations]" in data_rows[0], (
            f"First data row must be Abbreviations, got: {data_rows[0]}"
        )

    def test_abbreviations_row_has_dash_placeholders(self, aws_exams_text):
        lines = aws_exams_text.splitlines()
        for ln in lines:
            if "[Abbreviations]" in ln and ln.strip().startswith("|"):
                assert ln.count("— |") >= 2, (
                    f"Expected dash placeholders in abbreviations row: {ln}"
                )
                break
