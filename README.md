# Tech Cheat Sheets And Notes

[![PR Gate](https://github.com/DewaldOosthuizen/tech-cheat-sheets-and-notes/actions/workflows/pr-gate.yml/badge.svg?event=pull_request)](https://github.com/DewaldOosthuizen/tech-cheat-sheets-and-notes/actions/workflows/pr-gate.yml)
[![Donate](https://img.shields.io/badge/Donate-PayPal-green.svg)](https://www.paypal.com/paypalme/DewaldOosthuizen1)

A growing collection of technology cheat sheets — quick-reference study notes organised by topic
and certification track. Covers Microsoft Azure, Amazon Web Services, Google Cloud, and Java and Python,
with comparisons between services, decision flows, and Mermaid diagrams that answer "which one
and why?" — not step-by-step tutorials or portal walkthroughs.

## Current Content

| Topic |
| ---- |
| [Microsoft Azure](docs/azure/index.md) |
| [Amazon Web Services](docs/aws/index.md) |
| [Google Cloud](docs/google/index.md) |
| [Programming (Java)](docs/programming/java/index.md) |
| [Programming (Python)](docs/programming/python/index.md) |

More topics (other cloud providers, DevOps tooling, architecture patterns) will be added over time.
Each new topic lives under its own subdirectory inside `docs/`.

## Repository Structure

```
docs/
  azure/
    index.md                     — Azure overview (domain index)
    files/
      <domain>/<domain>.md       — One page per domain (networking, security, …)
    diagrams/<section>/         — standalone Mermaid diagram sources (one per file)
      <slug>.mmd                — exam-agnostic slug
  aws/
    index.md                     — AWS overview (domain index)
    files/
      <domain>/<domain>.md       — One page per domain (compute, networking, …)
    diagrams/<section>/
      <slug>.mmd
  google/
    index.md                     — Google Cloud overview (domain index)
    files/
      <domain>/<domain>.md       — One page per domain (compute, networking, …)
    diagrams/<section>/
      <slug>.mmd
  programming/
    java/
      index.md                   — Java overview (topic index)
      files/
        <domain>/<domain>.md     — One page per topic
    python/
      index.md                   — Python overview (topic index)
      files/
        <domain>/<domain>.md     — One page per topic
  index.md                      — MkDocs site home page
mkdocs.yml                      — MkDocs Material site configuration
```

## Local Setup

Requirements: Python 3.11+, Node.js >= 20 (Node 20 LTS), and npm on PATH.

Supported Python versions: 3.11, 3.12, 3.13, and 3.14; required PR and release
validation run the test suite on all four versions.

Supported Node.js version: 20 (LTS); required PR validation runs the test suite
on Node 20.

```bash
# One-time per clone: creates .venv, installs Python + Node deps
make install

# Install pre-commit hooks (optional but recommended)
.venv/bin/pip install pre-commit
.venv/bin/pre-commit install
```

## Viewing the Documentation Site

Serve it locally with hot-reload:

```bash
make start   # opens http://127.0.0.1:8000
```

Build a static copy:

```bash
make docs-build   # output in site/
```

GitHub also renders Mermaid natively in Markdown files. VS Code users can
install `Markdown Preview Mermaid Support` to render diagrams in the editor
preview.

## Site URL Configuration

MkDocs derives canonical links and sitemap `<loc>` entries from `site_url`.
`mkdocs.yml` defaults to the production origin:

```
https://tech-cheat-sheets-and-notes.vercel.app/
```

Override it for previews or custom domains with `SITE_URL`:

```bash
make docs-build SITE_URL="https://preview.example.com/team/"
```

A non-empty value must be an absolute `http://` or `https://` URL with a host
and, if present, a port in the range 0-65535. A URL without a port such as
`https://example.com` is valid, and so is one with a port such as
`https://example.com:8443/`. It must not contain whitespace or control
characters, a backslash, a query string, a fragment, userinfo (credentials
such as `https://user:pass@example.com/`), or an ampersand, a double quote,
`<` or `>` (HTML-significant characters MkDocs emits unescaped in the
canonical attribute): each of those makes MkDocs emit a canonical or sitemap
entry whose origin differs from the value you typed, publishes credentials
into a public artifact, or produces malformed HTML. An empty value
(`make docs-build SITE_URL=`) is treated as unset and builds the default
production site. Any other invalid value — for example `ftp://example.com` or
`https://` — exits with status 2 before MkDocs starts. The full rule lives in
`scripts/validate-site-url.sh`, which `make docs-build` and both release
workflow jobs call; read that script rather than relying on this summary.
Always build through `make docs-build`; a direct `mkdocs build` with an empty
`SITE_URL` in the environment is not guarded.

CI builds the default and a preview override in the PR Gate `docs-build` job and
asserts the generated `sitemap.xml` and the canonical link in the built
`index.html`. The same job runs the real Makefile target with `SITE_URL=` and an
invalid prefix to verify the fallback and the exit-2 guard.

Release builds pass `vars.SITE_URL` to both the validation build and the deploy
job's `vercel build --prod`; the deploy job is the build that ships. If
`vars.SITE_URL` is not set, set `SITE_URL` in the Vercel project's production
environment variables as the fallback. `vercel.json` intentionally has no
duplicate default so there is one source of truth.

## Running CI Locally

```bash
make ci
```

Runs in order: markdownlint, npm-audit, Mermaid validation, ruff lint + format check,
pytest with coverage, python-audit, and a strict MkDocs build. A failing `make ci` means
the GitHub Actions pipeline will also fail — fix it before opening a PR.

For dead-link checking, run:

```bash
make link-check
```

`make link-check` bootstraps a pinned Lychee binary into `.tools/` on first
use, so no global Lychee installation is required.

## Contributing

Contributions are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) for
the full workflow: picking up an issue, branch naming, content style, coding
standards, and the pull request process.

## License

This project is licensed under the [`GPL-3.0`](LICENSE).
