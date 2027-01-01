# GitHub Copilot Instructions — tech-cheat-sheets-and-notes

Live site: https://tech-cheat-sheets-and-notes.vercel.app

---

## What This Repository Is

A comparison-oriented quick-reference for technology certifications and
architecture decisions. Content answers "which service and why?" via tables,
decision flows, and Mermaid diagrams — not step-by-step tutorials or portal
walkthroughs. Currently covers Microsoft Azure and AWS; more topics will be
added under their own subdirectory inside `docs/`.

---

## Repository Layout

```
docs/
  azure/
    diagrams/<domain>/    — standalone Mermaid sources (.mmd), one per diagram
      <slug>.mmd          — exam-agnostic slug, e.g. decision-flow.mmd
    files/<domain>/       — one Markdown page per domain
      <domain>.md         — e.g. networking/networking.md
    files/exams/          — exam coverage cross-reference
  aws/
    diagrams/<domain>/    — same pattern as azure
    files/<domain>/       — same pattern as azure
  index.md                — MkDocs site home page

scripts/
  validate_mermaid.py     — Mermaid diagram validation helper

tests/
  conftest.py
  test_validate_mermaid.py
  test_issue_*.py         — regression tests per issue

mkdocs.yml                — MkDocs Material configuration
pyproject.toml            — Python deps, ruff, pytest, coverage
Makefile                  — all local CI targets
CONTRIBUTING.md           — full contribution workflow
openspec/archive/         — closed spec/impl records (read-only)
```

Azure domains: `networking`, `security`, `storage`, `monitoring`, `compute`,
`identity`, `ha-dr`, `governance`, `messaging`, `waf`, `exams`

AWS domains: `compute`, `networking`, `storage`, `identity`, `security`,
`database`, `monitoring`, `messaging`, `governance`, `ha-dr`, `waf`

---

## Local Setup

Requirements: Python 3.11+, Node/npm on PATH.

```bash
# One-time per clone: creates .venv, installs Python + Node deps
make install

# Install pre-commit hooks (optional but recommended)
.venv/bin/pip install pre-commit
.venv/bin/pre-commit install
```

---

## Local CI

Run the full pipeline before opening a PR. All targets must pass:

```bash
make ci
```

| Target              | What it does                                              |
|---------------------|-----------------------------------------------------------|
| `make markdownlint` | markdownlint-cli2 over docs/, README.md, AGENTS.md        |
| `make mermaid-check`| Validates all .md and .mmd Mermaid diagrams via mmdc      |
| `make python-lint`  | ruff check + ruff format --check on scripts/ and tests/   |
| `make python-audit` | pip-audit CVE scan                                        |
| `make python-test`  | pytest with 90% coverage requirement on scripts/          |
| `make docs-build`   | MkDocs strict build into site/                            |

```bash
make docs-serve   # hot-reload local preview at http://127.0.0.1:8000
make ci-full      # also runs lychee dead-link check (requires lychee on PATH)
```

Per-version test targets: `make python-test-311`, `make python-test-312`,
`make python-test-313`.

---

## Content Conventions

### Table columns

Networking / compute services:

    | Service | Layer | Scope | Use Case | Key Feature |

Data / storage services:

    | Service | Type | Best For | Key Feature |

Always include `Service` and `Key Feature`. Do not add ad-hoc columns.
Use a Mermaid diagram when a free-form comparison is needed.

### Section headings

Top-level domain in ALL CAPS (`# NETWORKING`). Sub-topics as `##`.

### Exam tips

Place immediately after the relevant table:

    > **Exam tip:** Choose Azure Front Door when the requirement mentions
    > global HTTP load balancing, WAF, or SSL offload at the edge.

No plain blockquotes, bold sentences, or admonitions for exam tips.

### Deprecation warnings

Follow the callout format documented in CONTRIBUTING.md §10.

### Mermaid diagrams

Each diagram lives in its own `.mmd` file:

    docs/<cloud>/diagrams/<domain>/<slug>.mmd

Reference it from the section Markdown page via a PyMdown Snippets directive:

    ```mermaid
    --8<-- "<cloud>/diagrams/<domain>/<slug>.mmd"
    ```

The `.mmd` file is the single source of truth. Run `make mermaid-check` after
adding or editing any `.mmd` file.

Directive by purpose:

| Purpose                    | Directive       |
|----------------------------|-----------------|
| Decision flows (if/else)   | flowchart TD    |
| Hierarchy / ecosystem maps | graph TD        |
| Connectivity / network     | graph LR        |

---

## Python Toolchain

- Interpreter: Python 3.11+ (tested on 3.11, 3.12, 3.13)
- Linter/formatter: ruff — line length 100, rules E/F/I/B/C4/UP/SIM/RUF
- Tests: pytest + pytest-cov — coverage threshold 90% on `scripts/`
- Dependency audit: pip-audit

---

## Pull Request Checklist

1. Assign the GitHub issue to yourself before starting.
2. Branch from `main` with the correct prefix:
   - `feature/<issue-id>-<topic>` — new content
   - `fix/<issue-id>-<topic>` — corrections
   - `chore/<topic>` — tooling / CI / deps
   - `docs/<topic>` — meta-documentation
3. Run `make ci` locally — must pass clean.
4. Verify diagrams and Markdown render via `make docs-serve`.
5. Keep changes scoped to one improvement area per PR.
6. Describe which section changed and why it improves the cheat sheet.

## CI Dependency Maintenance

GitHub Actions in `.github/workflows/pr-gate.yml` and
`.github/workflows/release.yml` must be pinned to a full 40-character
hexadecimal commit SHA with a readable `# vX.Y.Z` version comment, for example
`actions/checkout@<40-character-sha>  # v7.0.1`. Mutable tags such as
`@vX` or `@latest` are prohibited. Review the action inventory — every
third-party action, its version comment, its commit SHA, and each
`uses:` line — in the pull request description before merging action
updates.

Every allowlisted action is bound to one reviewed commit SHA and version in
`REVIEWED_ACTION_RELEASES`, so a stale commit wearing a refreshed comment
is rejected for every action; a bumped SHA or version requires a map update
in the same change. `actions/setup-python` is additionally subject to a
v7.1.0-or-newer floor, so its pin is tied to the commit and not the comment.

Dependabot runs weekly (Mondays at 06:00 UTC) with intentionally
independent groups: `github-actions`, `npm-dependencies`, and
`uv-dependencies`. Never merge different ecosystems into one group. Each
group also sets `applies-to: version-updates`, so security updates are
not folded into version-bump PRs.

There is deliberately no pip ecosystem entry: Dependabot's pip ecosystem
also scans `pyproject.toml`, which the `uv` entry already monitors, so a
pip bump would open a duplicate PR. `uv.lock` is the source of truth and
`requirements-docs.txt` is generated from it by `make update-docs-reqs`
and enforced by the `check-docs-deps` gate.

The monitored ecosystem list is closed: only `github-actions`, `npm`, and
`uv` entries are allowed. Adding another ecosystem (for example `docker`)
is a policy change: extend `REQUIRED_ECOSYSTEMS`, `REQUIRED_GROUPS`, and
`REQUIRED_LABELS` in `tests/test_workflow_dependency_policy.py` and this
section in the same change. Until then the gate rejects it with an
actionable message. A `pip` entry remains forbidden because it would
duplicate the `uv` entry's `pyproject.toml` scan.

If a uv PR touches the `docs` extra or a shared transitive dependency, run
`make update-docs-reqs` and commit the regenerated `requirements-docs.txt`
in the same PR; otherwise `check-docs-deps` fails.

Do not add a `target-branch` key either: every entry targets the default
branch (`main`).

npm updates must respect the current Node engine and peer requirements.
For example, `puppeteer@26.3.0` requires Node >=22.12 and conflicts with
`@mermaid-js/mermaid-cli@12.2.0`'s Puppeteer `^25.0.0` peer range, so do
not force that major update while the existing constraints remain.
`markdownlint-cli2` stays on 0.24.2 to match the PR Gate action bundle,
and `@mermaid-js/mermaid-cli` is at its current 12.2.0 release. If no
compatible update exists, retain the current manifest and lockfile
entries and record the reason rather than forcing a major bump. Keep
such incompatibilities explicit until the Node or peer-dependency
constraints are intentionally changed.

Full workflow: CONTRIBUTING.md
