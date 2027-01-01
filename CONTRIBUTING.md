# Contributing to Tech Cheat Sheets

Thank you for contributing. This guide covers the full workflow for making
clean, reviewable contributions to this repository.

---

## Table of Contents

- [Contributing to Tech Cheat Sheets](#contributing-to-tech-cheat-sheets)
  - [Table of Contents](#table-of-contents)
  - [1. Code of Conduct](#1-code-of-conduct)
  - [2. Getting Started](#2-getting-started)
  - [3. Picking Up an Issue](#3-picking-up-an-issue)
  - [4. Branch Naming](#4-branch-naming)
  - [5. Development Setup](#5-development-setup)
  - [6. Running Checks Locally](#6-running-checks-locally)
  - [7. Commit Message Style](#7-commit-message-style)
  - [8. Pull Request Process](#8-pull-request-process)
  - [9. Coding Standards](#9-coding-standards)
    - [Content Style](#content-style)
    - [Alphabetical Ordering](#alphabetical-ordering)
    - [Python Scripts](#python-scripts)
    - [Section Snippet Files](#section-snippet-files)
    - [Diagram Files](#diagram-files)
    - [Mermaid Diagrams](#mermaid-diagrams)
  - [10. Deprecation warnings](#10-deprecation-warnings)
  - [11. Source metadata for volatile cloud facts](#11-source-metadata-for-volatile-cloud-facts)
  - [12. Documentation dependency management](#12-documentation-dependency-management)
  - [13. Dependabot update strategy](#13-dependabot-update-strategy)
  - [14. Production releases](#14-production-releases)
  - [15. Lychee version and digest updates](#15-lychee-version-and-digest-updates)

---

## 1. Code of Conduct

Be respectful, constructive, and collaborative. Contributions that are
disrespectful, dismissive, or harmful will not be accepted.

---

## 2. Getting Started

1. Fork the repository.
2. Clone your fork locally.
3. Follow the [Development Setup](#5-development-setup) section below.

---

## 3. Picking Up an Issue

**Before you write a single line of content or code:**

1. Browse the [GitHub Issues](https://github.com/DewaldOosthuizen/tech-cheat-sheets-and-notes/issues) tab and find an issue you want to work on.
2. **Assign the issue to yourself** before starting any work.
   Go to the issue page → Assignees (right sidebar) → assign yourself.
   This signals to all other contributors that the issue is claimed.
3. Leave a comment on the issue stating you are picking it up and your
   intended approach — especially for larger changes.
4. Only then create your branch and begin work.

> Why this matters: two contributors working on the same issue in parallel
> wastes effort and creates painful merge conflicts. A self-assignment takes
> five seconds and saves hours.

If you were assigned an issue but can no longer work on it, unassign yourself
and leave a comment so someone else can pick it up.

---

## 4. Branch Naming

| Prefix     | Pattern                         | When to use                                |
|------------|---------------------------------|--------------------------------------------|
| `feature/` | `feature/<issue-id>-<topic>`    | New cheat sheet section or capability      |
| `fix/`     | `fix/<issue-id>-<topic>`        | Correction to existing content             |
| `chore/`   | `chore/<topic>`                 | Tooling, deps, CI, config updates          |
| `docs/`    | `docs/<topic>`                  | Meta-documentation (README, CONTRIBUTING)  |

Examples:

- `feature/42-networking-private-endpoints`
- `fix/17-storage-redundancy-table`
- `docs/update-contributing-guide`

Always branch from `main`.

---

## 5. Development Setup

You need `node` and `npm` on your PATH, and **Python 3.11+** for script
validation and linting.

Run the one-time setup from the repository root:

```bash
make install
```

This creates a `.venv` virtual environment, installs all Python dev
dependencies (pytest, pytest-cov, ruff, mkdocs-material) declared in
`pyproject.toml` into it, and then runs `npm ci` to install the Node dev
dependencies (`markdownlint-cli2` and `@mermaid-js/mermaid-cli`). The venv
is rebuilt automatically whenever `pyproject.toml` changes.

Install the pre-commit hooks (one-time setup per clone):

```bash
# Option A — lightweight hooks (ruff + markdownlint only, fast):
.venv/bin/pip install pre-commit
.venv/bin/pre-commit install

# Option B — full CI gate (runs `make ci` on every commit, slower but stricter):
cp .git/hooks/pre-commit.sample .git/hooks/pre-commit   # not needed — we ship our own
chmod +x .git/hooks/pre-commit
```

Option A installs the [pre-commit](https://pre-commit.com/) framework hooks
defined in `.pre-commit-config.yaml` (if present).  Those hooks run ruff and
markdownlint only and complete in seconds.

> Note: the ruff revision pinned in `.pre-commit-config.yaml` must track the
> `[project.optional-dependencies] dev` ruff constraint declared in
> `pyproject.toml` (currently `>=0.17.1,<1`). When a change to the pyproject
> ruff version range is merged, update `.pre-commit-config.yaml` to the latest
> compatible release of ruff-pre-commit. This ensures local hooks and CI always
> run the same Ruff version.

The pre-commit `markdownlint-cli2` hook now covers the same Markdown files as
the Makefile `markdownlint` target and both GitHub Actions workflows
(`.github/workflows/pr-gate.yml` and `.github/workflows/release.yml`):
`docs/**/*.md`, `README.md`, `AGENTS.md`, and `CONTRIBUTING.md`.

Option B installs the local `pre-commit` hook shipped in this repository
(`.git/hooks/pre-commit`).  That hook runs the **full** `make ci` pipeline —
markdownlint, Mermaid validation, ruff, pytest, and strict MkDocs build — and
blocks the commit if any step fails.  Use it when you want to guarantee that
every commit would pass CI before you push.

You can install both Option A and Option B at the same time; `pre-commit` runs
first, then the local hook runs `make ci`.  If you only want one, pick the
level of strictness that matches your working style and delete the other.

The local hook is intentionally not installed automatically by `make install`
because `.git/hooks/` is not tracked in version control and developers may
prefer different gate strictness.  See the hook source at
`.git/hooks/pre-commit` for the full list of checks it runs.

---

## 6. Running Checks Locally

The canonical way to run all checks before pushing is:

```bash
make ci
```

This runs the full pipeline in order: markdownlint, Mermaid diagram validation,
ruff lint + format check, pytest with coverage, and a strict MkDocs build that
verifies all snippet references resolve correctly. A failing `make ci` means
the GitHub Actions pipeline will also fail — fix it before opening a PR.

Individual targets are available when you want to run one gate in isolation:

Lint all Markdown files:

```bash
make markdownlint
```

Validate all Mermaid diagrams (snippet refs in cheat sheets + standalone `.mmd` files):

```bash
make mermaid-check
```

Bounded-parallel validation:

`validate_mermaid.py` now validates diagrams concurrently using a bounded
thread pool (see the `MERMYDRID_MAX_WORKERS` / `--max-workers` documentation
above). The duration of `make mermaid-check` is recorded to measure the
performance improvement:

1. Record the baseline before the change: `make mermaid-check` (≈240 s with
   the serial implementation).
2. After the change, record the post-change duration the same way, using the
   same diagram set and environment, and compare the two in the PR description.

Baseline: ≈240 s with the serial implementation (measured before the change).

Record the post-change duration of `make mermaid-check` in the PR description;
the baseline and post-change values are compared there.

`validate_mermaid.py` respects two environment variables:

|| Variable | Default | Purpose |
||----------|---------|---------|
|| `PUPPETEER_CONFIG_FILE` | `<tmp>/puppeteer-config.json` | Path to a Puppeteer config file passed to `mmdc --puppeteerConfigFile` |
|| `MMDC_TIMEOUT_SECONDS` | `60` | Timeout in seconds passed to `subprocess.run()` when invoking `mmdc`. Set higher on slow CI runners where headless Chromium stalls. |

Bounded-parallel worker limit:

`validate_mermaid.py` validates diagrams concurrently using a bounded thread pool.
The pool size is controlled by:

|| Variable / flag | Default | Purpose |
||-----------------|---------|---------|
|| `MERMYDRID_MAX_WORKERS` env var | `4` | Maximum number of concurrent mmdc subprocesses. Set to a higher value on developer machines with many CPU cores, or lower on slow CI runners to avoid OOM. Must be a positive integer; non-integer and values below 1 fall back to the default. |
|| `--max-workers` CLI flag | `None` | Overrides `MERMYDRID_MAX_WORKERS` for one invocation. Must be a positive integer; a non-positive or non-integer value is rejected with exit code 2. |

Validation is performed in three phases — discover/normalise into a flat ordered
work list, validate every work item concurrently with a bounded thread pool, and
render the results back in original (file, diagram) order — so the output stays
deterministic and every failing diagram is reported against its source file.

`validate_mermaid.py` exit codes:

|| Exit code | Meaning |
||-----------|---------|
|| `0` | All diagrams passed validation (or no diagrams found — see note below). |
|| `1` | One or more diagrams failed validation, or any input could not be used (missing, non-regular such as a directory or FIFO, outside the repository root, unstatable such as EACCES/ELOOP/an embedded null byte, or snippet expansion failed). |
|| `2` | `mmdc` is not installed or not on `PATH`. |

Input errors are reported on stderr with a specific message (`file not found: <path>`, `not a regular file: <path>`, `path outside repository root: <path>`, or the underlying stat/read/decode error) and force exit `1` even when other inputs still validate; the summary lists them under "N input error(s):". A path that does not exist is reported as missing rather than out-of-repo.

> **Note:** When no Mermaid blocks are found the script emits a WARNING to
> stderr and exits `0` — it does not treat missing diagrams as an error.

Serve the documentation site locally (requires `mkdocs-material`, installed via `make venv`):

```bash
make docs-serve   # hot-reload at http://127.0.0.1:8000
make docs-build   # build static site into site/ (strict mode)
```

Lint Python scripts:

```bash
make python-lint
```

Auto-fix safe ruff violations:

```bash
make python-lint-fix
```

Run tests with coverage:

```bash
make python-test
```

Audit Python dependencies for known CVEs:

```bash
make python-audit
```

Audit Node dependencies for high and critical vulnerabilities:

```bash
make npm-audit
```

The release workflow runs this audit against the commit being released. Its validation gate blocks release and deployment if the audit fails.

All checks must exit with code `0` before opening a PR.

---

## 7. Commit Message Style

- Use the **imperative mood** in the subject line: "Add", "Fix", "Remove".
- Limit the subject line to **72 characters**.
- Leave one blank line between the subject and body when a body is needed.
- Reference the related issue in the footer with `Closes #<n>`.

Example:

```
Add Azure Private Endpoint decision flowchart

Closes #42
```

---

## 8. Pull Request Process

1. Ensure all local checks pass (see [Section 6](#6-running-checks-locally)).
2. Open the PR against `main`.
3. Use a scoped, descriptive title: `fix: resolve #17 - correct storage redundancy table`.
4. In the PR body:
   - Link the issue: `Closes #<n>`
   - Describe the user-visible change.
   - Include screenshots for diagram or layout changes (where applicable).
5. Request a review. Do not merge your own PR without a review.
6. Address review feedback with follow-up commits — do not force-push a reviewed branch unless asked.

7. The PR Gate now runs a strict MkDocs build check on every pull request
   (`mkdocs build --strict`). The docs-build job installs `requirements-docs.txt`
   and the PR summary fails if the docs-build job fails or is skipped. The same
   strict build also runs in `make ci`.

8. PR Gate workflow permissions are read-only. The PR Gate workflow
   (`.github/workflows/pr-gate.yml`) declares `permissions: contents: read`
   at workflow level, so checkout and validation jobs operate with the
   minimum repository access required. No job in the PR Gate writes to the
   repository; write access is granted only to jobs that push tags or
   create releases (Section 14).

---

## 9. Coding Standards

### Content Style

- Keep explanations concise and comparison-oriented.
- Section headings: top-level domain names in ALL CAPS (`# NETWORKING`).
  Sub-topics as `##`. Do not use Title Case for top-level section headings.
- Prefer tables when comparing Azure services, tiers, or design options.
  Use these column templates:

  Networking / compute services:
  `| Service | Layer | Scope | Use Case | Key Feature |`

  Data / storage services:
  `| Service | Type | Best For | Key Feature |`

  Consistency columns (always present): Service, Key Feature.
  Do not add free-form columns not in the template above.

### Alphabetical Ordering

All top-level sections in both `index.md` and `mkdocs.yml` must be kept in **strict alphabetical order**.
This applies to:

- Top level .e.g. Cloud service providers etc
- Sub section e.g. AWS, Azure
- Domain sections within each provider remain as is as they provide data in a meaningful order with
  sections that should be at the top. This might change in the future. Potentially switching to start
  with a numeric number to indicate order by importance rather then by alphabetical order.

Alphabetical ordering ensures consistency, improves navigation, and simplifies maintenance. When
adding new sections or reorganizing content, verify ordering in both `index.md` and `mkdocs.yml`.

### Python Scripts

- Follow PEP 8. Use `ruff` for linting and formatting.
- Keep scripts small and single-purpose.
- Add or update tests in `tests/` whenever script behaviour changes.

### Shared Test Infrastructure

`tests/conftest.py` is the single shared support module for the pytest suite.
Import shared constants and helpers such as `REPO_ROOT`, `SNIPPET_BASE`, and
`expand_snippets()` from `conftest` instead of redefining them in individual
modules. Suite-wide bootstrap logic that multiple test modules depend on, such
as the `validate_mermaid` import-path setup, also belongs there.

### Section Snippet Files

Each top-level domain section lives in its own standalone snippet file:

Each domain page lives at:

```
docs/azure/files/<section>/<section>.md
```

Examples: `docs/azure/files/networking/networking.md`, `docs/azure/files/security/security.md`.

Domain pages are first-class MkDocs pages listed directly in the nav. All content goes into the
domain page for that section — there are no cheat-sheet wrapper files.

Rules:

- Add content to the domain page file for that section.
- Mermaid diagrams are stored as standalone `.mmd` files and included via `--8<--` directives
  inside fenced blocks in the domain page.
- Do NOT include `> Also relevant for:` callout blocks.

### Diagram Files

Mermaid diagrams live in `docs/azure/diagrams/<section>/<slug>.mmd`.
They are referenced from section snippet files using a PyMdown Snippets
directive inside a fenced code block:

```text
```mermaid
--8<-- "azure/diagrams/<section>/<slug>.mmd"
``` (closing backticks)
```

Rules:

- One diagram per `.mmd` file — do not combine multiple `flowchart`/`graph` blocks.
- File names: `<descriptive-slug>.mmd`. Use lowercase hyphens. No exam prefix.
- Section sub-directories match the top-level cheat-sheet section slugs:
  `networking`, `security`, `storage`, `monitoring`, `compute`, `identity`,
  `ha-dr`, `governance`, `messaging`, `waf`.
- To reuse a diagram in a second cheat sheet, reference the same `.mmd` file from
  the shared section snippet. The `.mmd` source is the single source of truth.
- Run `make mermaid-check` after adding or editing any `.mmd` file`.

### Mermaid Diagrams

#### Directive selection

Choose the Mermaid directive based on the diagram's purpose:

| Purpose                    | Directive       |
|----------------------------|-----------------|
| Decision flows (if/else)   | `flowchart TD`  |
| Hierarchy / ecosystem maps | `graph TD`      |
| Connectivity / network     | `graph LR`      |

#### Heading convention

When a diagram illustrates a decision flow, place the heading `### Decision Flow`
immediately after the relevant table. This keeps the diagram visually anchored to
the decision it supports.

#### Local validation

Before opening a PR, validate your diagram locally:

```bash
python3 scripts/validate_mermaid.py docs/azure/files/networking/networking.md
```

This runs the same `mmdc` rendering check that `make mermaid-check` uses, but
targets a single file. Use it when you want fast feedback on one diagram without
waiting for the full Mermaid check to run across all files.

---

## 10. Deprecation warnings

Use a deprecation callout immediately after the affected table row or section heading when a service
is retired, retiring, or superseded. Format:

> **⚠️ Deprecation warning:** \<Service\> is retired / retiring \<date if known\>. Migrate to
> \<replacement\>. See: [announcement link]

Rules:

- Place the callout directly after the table that contains the deprecated service.
- Always name the recommended replacement.
- Include the retirement date when officially announced.
- Do NOT use the exam-tip format for deprecation notices — they serve different purposes.

---

## 11. Source metadata for volatile cloud facts

Cloud product limits, recovery objectives, performance claims, compatibility statements, and
feature availability change frequently. Unversioned factual claims can become stale while still
passing lint, Mermaid validation, and generic content tests. When a page includes such volatile
facts, add a **Source metadata** callout after the affected table or section.

Format:

> **Source metadata:** \<One or two sentences describing what the facts cover and why they are
> volatile.\>
>
> **Last verified:** \<YYYY-MM-DD\>
> **Primary sources:** \<Link to authoritative vendor documentation, possibly multiple links\>

Rules:

- Place the callout directly after the table or exam-tip block that contains the volatile facts.
- Always include a `Last verified` date in `YYYY-MM-DD` format.
- Always include at least one link to current vendor documentation.
- Qualify claims that depend on region, tier, engine, configuration, or contractual SLA in the
  prose around the table rather than in the source metadata block itself.
- Source metadata is not required for stable language fundamentals, framework concepts, or
  decision-flow structure — only for time-sensitive vendor facts.
- Do not copy-paste vendor marketing claims without qualification. If a figure is a marketing
  claim that varies by workload or configuration, say so.

### When to add source metadata

Add source metadata when a page includes any of the following without a visible source or
verification date:

- Service limits, quotas, or capacity figures
- Recovery time objectives (RTO) or recovery point objectives (RPO)
- Performance claims (e.g. "5x throughput", "single-digit ms latency")
- Compatibility statements that depend on engine version or edition
- Feature availability tied to a specific tier, region, or configuration
- Durability or availability figures expressed in "nines"

### When source metadata is optional

Source metadata is optional but encouraged for:

- Comparison tables where most rows are stable but one or two rows include time-sensitive facts
- Exam tips that reference a specific numeric figure or SLA

---

## 12. Documentation dependency management

The documentation build dependencies are managed through a single locked,
hashed file — `requirements-docs.txt` — which is the authoritative source
consumed by CI and Vercel. The `docs` optional dependency group in
`pyproject.toml` is the human-editable declaration; `requirements-docs.txt`
is generated from it via `uv export`.

### How it works

|| Layer | Purpose |
|-------|--------|
| `pyproject.toml` `[project.optional-dependencies] docs` | Authoritative declaration of direct docs dependencies (editable by contributors) |
| `uv.lock` | Locked resolution of all transitive dependencies with hashes |
| `requirements-docs.txt` | Generated, hashed requirements file consumed by pip in all build environments |

The `[project.optional-dependencies] dev` group also includes the docs
dependencies so `make venv` (which installs `.[dev]`) gives contributors
a working local environment with mkdocs-material and pymdown-extensions
available.

### Adding or updating a documentation dependency

1. Edit `pyproject.toml`, adding or changing the package in the `docs` list
   under `[project.optional-dependencies]`.
2. Run `make update-docs-reqs` to regenerate `requirements-docs.txt` from
   the updated lockfile. This generates into a temporary staging file and
   atomically replaces `requirements-docs.txt` only after `uv export` succeeds,
   preserving the existing file and cleaning up temporary files if export fails.
3. Run `make check-docs-deps` to verify the committed file matches the
   generated output. The check strips comment lines, so only package lines
   and hashes are compared.
4. Run `make ci` to confirm the full pipeline passes.

### Drift detection

A pytest test in `tests/test_docs_deps.py` compares the committed
`requirements-docs.txt` against the gate's exact export command
(`uv export --format requirements.txt --extra docs --no-dev --no-header
--python 3.12`) output line-for-line (normalised). The test skips when
`uv` is not on PATH.
The `make check-docs-deps` target provides the same check without pytest.

CI's `docs-build` job and Vercel's `buildCommand` both install from
`requirements-docs.txt`, so the file must stay in sync with the lockfile
before any PR is merged. The `make ci` target runs `make check-docs-deps`
indirectly through the pytest suite.

### Why not use `uv pip install` directly?

`requirements-docs.txt` is intentionally consumed by `pip install -r ...`
in CI and Vercel because those environments already have pip and do not
require `uv` to be installed. The file is generated by `uv export` so it
carries hashes and pinned transitive versions, but it is installed with pip
for maximum compatibility.

## 13. Dependabot update strategy

Dependabot monitors three ecosystems on a weekly schedule (Mondays at
06:00 UTC) with intentionally independent update groups:

| Ecosystem        | Scope                                      | Grouping |
|-----------------|--------------------------------------------|----------|
| `github-actions` | CI action versions in `.github/workflows/` | Grouped  |
| `npm`            | All npm dev deps (currently `puppeteer`, `markdownlint-cli2`, `@mermaid-js/mermaid-cli`) | Grouped  |
| `uv`             | Python/uv lock (`uv.lock`) and `pyproject.toml` | Grouped  |

The groups are named `github-actions`, `npm-dependencies`, and
`uv-dependencies`. Each uses pattern `"*"`, and different ecosystems
never share a group. This prevents reviewer fatigue from a flood of
individual version-bump PRs.

Each group also sets `applies-to: version-updates`, so security updates
are not folded into version-bump PRs.

There is deliberately no `pip` entry. Dependabot's pip ecosystem also
scans `pyproject.toml`, which the `uv` entry already monitors, so a pip
bump would open a duplicate PR that edits `pyproject.toml` and the
generated `requirements-docs.txt`. `uv.lock` is the single source of
truth, and `requirements-docs.txt` is generated from it by
`make update-docs-reqs` and enforced by the `check-docs-deps` gate, so
it must not be a Dependabot target either. The `uv` entry pins
`directory: /`, which is the directory holding `uv.lock` and
`pyproject.toml`.

The monitored ecosystem list is closed: `github-actions`, `npm`, and `uv`
are the only entries this repository configures. Adding a fourth ecosystem
(for example `docker`) is a policy change, not a routine dependency bump:
it must also extend the policy tables in
`tests/test_workflow_dependency_policy.py` (`REQUIRED_ECOSYSTEMS`,
`REQUIRED_GROUPS`, and `REQUIRED_LABELS`) and this section in the same
change. Until then the gate rejects it with a message that names the
closed list. A `pip` entry remains forbidden for the duplication reason
above.

A Dependabot `uv` PR changes `uv.lock`, but Dependabot cannot run
`make update-docs-reqs`. If the bump touches the `docs` extra or a shared
transitive dependency, `requirements-docs.txt` must be regenerated and
committed in the same PR as the update; otherwise the `check-docs-deps` gate
fails, because it diffs the committed file against the gate's exact export
command, `uv export --format requirements.txt --extra docs --no-dev
--no-header --python 3.12`. Run `make update-docs-reqs` and
`make check-docs-deps` before merging so the regenerated file is committed
in that same PR; use those targets rather than a manual `uv export` with a
different interpreter or flag set.

If a uv PR is merged without the regenerated file, open a follow-up PR that
runs `make update-docs-reqs` and `make check-docs-deps` and commits the
regenerated `requirements-docs.txt`.

Adding a new third-party action to either workflow requires adding its
`owner/repo` name together with its reviewed commit SHA and version to
`REVIEWED_ACTION_RELEASES` in `tests/test_workflow_dependency_policy.py`.
`ALLOWED_ACTIONS` is derived from that map, so an action cannot be
allowlisted without a reviewed release. Bumping an existing action's SHA
or version comment also requires a map update in the same change: the gate
compares every `uses:` pin against the reviewed SHA and `# vX.Y.Z` token,
so a stale commit wearing a refreshed comment fails for every action, not
only `actions/setup-python`. `actions/setup-python` is additionally subject
to the `SETUP_PYTHON_MIN_VERSION` floor, so a downgrade to an older release
cannot be approved by editing the comment alone.

Review the action inventory — every third-party action, its version comment,
its commit SHA, and each `uses:` line — in the pull request description as
the human record of the change; the policy test enforces the reviewed map.

Do not remove the `groups` field from
`.github/dependabot.yml` during maintenance — dropping it reverts to
ungrouped, potentially noisy Dependabot PRs. Every entry pins
`directory: /` so each monitor covers the repository root holding
`uv.lock` and `pyproject.toml`.

Do not add a `target-branch` key to any entry: every entry targets the
repository's default branch (`main`), and the dependency-policy test rejects
that key so an unintended ref cannot be introduced by a Dependabot PR.

## 14. Production releases

Pushes to `main` retain the automatic release path. For a manual
`workflow_dispatch`, select `main`; another ref is rejected before any tag,
GitHub Release, or production deployment is created. The optional `version`
input overrides the computed CalVer. `skip_deploy` skips only the Vercel
production deployment. Override versions must be real calendar dates
(YYYY.MM.DD[.micro], a valid YYYY-MM-DD date) and the optional micro
component must be a non-negative integer. `skip_changelog` uses GitHub-generated release notes
with the latest existing CalVer tag as the baseline for a new release; when
there is no prior tag, GitHub-generated notes are used without an explicit
baseline tag. If a run pushes a CalVer tag but does not create its GitHub
Release, rerunning detects the tag at `HEAD` and creates the missing Release
without recomputing or pushing the tag. Recovery-generated notes use the
immediately preceding CalVer tag as their baseline, or omit the explicit
baseline when none exists. The production deployment depends on successful
release completion and checks out the selected release tag.

The workflow defaults to read-only `contents` permissions. Only the
`version-tag-release` job receives `contents: write`, which it needs to push
the release tag and create the GitHub Release. No job receives GitHub OIDC
permissions; Vercel deployment authenticates with the configured
`VERCEL_TOKEN`.

The CalVer date policy is UTC. `scripts/bump_version.py` computes the default
version date with `datetime.now(timezone.utc)`, and the release workflow derives
its base year/month/day from `date -u` (`BASE_YEAR`, `BASE_MONTH`,
`BASE_DAY`). The two must agree near a UTC/local date boundary, and CalVer
dates must never be computed from the local clock.

### Production site URL

`SITE_URL` is the single overridable input for MkDocs' `site_url`.
`mkdocs.yml` resolves `SITE_URL` and falls back to the production origin
`https://tech-cheat-sheets-and-notes.vercel.app/` when the variable is unset.
Build through `make docs-build` so the recipe handles the variable:

```bash
make docs-build                                        # default production origin
make docs-build SITE_URL="https://preview.example.com/team/"   # preview/custom domain
make docs-build SITE_URL="https://example.com"                  # no port is valid
make docs-build SITE_URL=                              # empty value == unset
```

A non-empty value must be an absolute `http://` or `https://` URL with a host
and, if present, a port in the range 0-65535. A URL without a port such as
`https://example.com` is valid. It must not contain whitespace or control
characters, a backslash, a query string, a fragment, userinfo (credentials
such as `https://user:pass@example.com/`), or an ampersand, a double quote,
`<` or `>` (HTML-significant characters MkDocs emits unescaped in the
canonical attribute); each of those makes MkDocs emit a canonical or sitemap
entry whose origin differs from the value you typed, publishes credentials
into a public artifact, or produces malformed HTML. An empty value is unset and
builds the default production site. Any other invalid value — for example
`ftp://example.com` or `https://` — exits with status 2 before MkDocs starts;
it does not write new build output, but a stale `site/` from an earlier build
is left untouched. The rule lives in `scripts/validate-site-url.sh`, which
`make docs-build` and both release workflow jobs call, so the allowed schemes,
host, optional port range, whitespace, control, backslash, query, fragment and
userinfo rejections, the unset behaviour and the exit code cannot drift
between them.

The recipe captures the command-line value in `SITE_URL_RAW` with `$(value)` so
make does not expand `$` or `$(shell ...)` in it, passes the validated value as
a command-prefix assignment (not an exported `SITE_URL`), and unsets
`SITE_URL` in the fallback branch so an empty value cannot reach MkDocs and
produce an empty sitemap with no canonical link. Docs builds use `.venv-docs`
with the locked `requirements-docs.txt`, matching CI and Vercel; `make venv`
remains the dev environment for tests and lint. A direct `mkdocs build` with
an empty `SITE_URL` in the environment is not guarded.

The PR Gate `docs-build` job asserts the default build, a preview override, the
empty fallback, and the invalid-prefix exit-2 guard against the generated
sitemap and the canonical link in the built `index.html`. It sets up the same
locked `.venv-docs` and runs every build through `make docs-build`, so those
assertions exercise the exact Makefile path, including the unset fallback and
the exit-2 guard, rather than a standalone MkDocs build. The release build job
and the deploy job's own `vercel build --prod` both receive `vars.SITE_URL`.
The deploy job is the build that ships; the build job's `site` artifact is
audit-only and no job downloads it. If `vars.SITE_URL` is not set, set
`SITE_URL` in the Vercel project's production environment as the fallback;
`vercel.json` intentionally has no duplicate default. The deploy assertion
reads the canonical from the built output and, when `vars.SITE_URL` is unset,
accepts `SITE_URL` from the Vercel production environment that `vercel pull`
downloaded, so that documented fallback is not rejected. After a custom-domain
release, load the deployed site and confirm the canonical link and the
`/sitemap.xml` `<loc>` values use the custom origin.

Verify locally:

```bash
make docs-build                                   # default build
make docs-build SITE_URL="https://preview.example.com/team/"
make docs-build SITE_URL=                         # falls back to production
make docs-build SITE_URL=ftp://example.com; echo $?   # expect 2, no build
```

## 15. Lychee version and digest updates

`make link-check` bootstraps Lychee by downloading
`lychee-x86_64-unknown-linux-gnu.tar.gz` from the release tagged
`LYCHEE_VERSION` and installing the binary. The Makefile pins the
SHA-256 digest of that asset in `LYCHEE_SHA256` beside
`LYCHEE_VERSION`.

`LYCHEE_VERSION` and `LYCHEE_SHA256` are a pair and must be bumped
together. The digest identifies the exact bytes of the Linux x86_64
release asset and covers only `lychee-x86_64-unknown-linux-gnu.tar.gz`;
it does not cover any other platform archive. Bumping one value without
the other is a fail-closed error: the target refuses to extract or
install the archive.

### Update the version and digest

1. Choose the new release tag, for example `lychee-v0.25.0`, and keep
   the asset name `lychee-x86_64-unknown-linux-gnu.tar.gz`.
2. Download that exact asset and compute its SHA-256:

   ```bash
   VERSION=lychee-v0.25.0
   curl -fsSL -o lychee.tar.gz \
     "https://github.com/lycheeverse/lychee/releases/download/${VERSION}/lychee-x86_64-unknown-linux-gnu.tar.gz"
   sha256sum lychee.tar.gz
   ```

   The release also publishes a
   `lychee-x86_64-unknown-linux-gnu.tar.gz.sha256` sidecar; comparing
   against it is an equivalent source for the digest.
3. Replace both values in the Makefile configuration block, beside the
   existing `LYCHEE_VERSION` assignment. The digest must be a 64
   character lowercase hexadecimal string:

   ```make
   LYCHEE_VERSION        ?= lychee-v0.25.0
   LYCHEE_SHA256         := <64 lowercase hex characters>
   ```

4. Run `make ci`, and `make ci-full` where network access allows, to
   confirm the new version downloads, verifies, installs, and passes the
   link check.

A digest mismatch fails the `$(LYCHEE_BIN)` target before extraction
and before installation, so no unverified binary is installed or
executed. The temporary download directory is removed on both success
and failure.

## GitHub Actions Pinning Policy

All GitHub Actions referenced in `.github/workflows/pr-gate.yml` and
`.github/workflows/release.yml` must be pinned to a full-length
(40-character hexadecimal) commit SHA with a readable version comment,
for example `actions/checkout@<40-character-sha>  # v7.0.1`. Movable tags
such as `@vX` or `@latest` are prohibited.

For every allowlisted action the commit SHA and `# vX.Y.Z` comment must
match the reviewed pair in `REVIEWED_ACTION_RELEASES`, so a downgraded
commit wearing a refreshed comment is rejected for every action, not just
`actions/setup-python`. The action inventory in the pull request description
is the human record of the change.

Review the action inventory — every third-party action, its version
comment, its commit SHA, and each `uses:` line — in the pull request
description rather than duplicating a volatile version list in this guide.
