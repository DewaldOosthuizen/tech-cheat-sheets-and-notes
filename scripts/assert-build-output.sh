#!/usr/bin/env bash
# Assert that a built MkDocs site uses one origin everywhere.
#
# Usage: scripts/assert-build-output.sh [--expected ORIGIN] [--sitemap FILE] [--index FILE]
#
# The canonical link in INDEX and every <loc> in SITEMAP must live under
# EXPECTED_ORIGIN (default: the mkdocs.yml production origin). A trailing slash
# on EXPECTED_ORIGIN is optional because MkDocs normalizes it. A sitemap that
# mixes the expected origin with another origin is rejected, so a preview
# build cannot slip through a canonical-only check.
#
# Exit codes: 0 when the build matches; 1 on a missing file, missing canonical,
# wrong origin or mixed sitemap; 2 on an invalid expected origin or usage error.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VALIDATOR="$SCRIPT_DIR/validate-site-url.sh"
DEFAULT_ORIGIN="https://tech-cheat-sheets-and-notes.vercel.app/"

expected="$DEFAULT_ORIGIN"
sitemap=".vercel/output/static/sitemap.xml"
index=".vercel/output/static/index.html"

usage() {
  cat <<'EOF'
Usage: assert-build-output.sh [--expected ORIGIN] [--sitemap FILE] [--index FILE]

Assert that a built MkDocs site uses one origin: the canonical link in INDEX
and every <loc> in SITEMAP must live under EXPECTED_ORIGIN (default: the
mkdocs.yml production origin). A trailing slash on EXPECTED_ORIGIN is optional
because MkDocs normalizes it.

Exit codes: 0 when the build matches; 1 on a missing file, missing canonical,
wrong origin or mixed sitemap; 2 on an invalid expected origin or usage error.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --expected)
      [ "$#" -ge 2 ] || { echo "error: --expected requires a value" >&2; exit 2; }
      expected="$2"
      shift 2
      ;;
    --sitemap)
      [ "$#" -ge 2 ] || { echo "error: --sitemap requires a value" >&2; exit 2; }
      sitemap="$2"
      shift 2
      ;;
    --index)
      [ "$#" -ge 2 ] || { echo "error: --index requires a value" >&2; exit 2; }
      index="$2"
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

normalize_origin() {
  case "$1" in
    */) printf '%s' "$1" ;;
    *) printf '%s/' "$1" ;;
  esac
}

case "$expected" in
  *[[:space:]]*)
    echo "::error::Expected origin must not contain whitespace: $expected" >&2
    exit 2
    ;;
esac

if ! validation="$("$VALIDATOR" "$expected" 2>&1)"; then
  echo "::error::Expected origin is not a valid http(s) URL: $expected" >&2
  printf '%s\n' "$validation" >&2
  exit 2
fi
expected="$(normalize_origin "$expected")"

for file in "$sitemap" "$index"; do
  if [ ! -f "$file" ]; then
    echo "::error::Expected build output not found: $file" >&2
    exit 1
  fi
done

actual="$(grep -oP '<link rel="canonical" href="\K[^"]+' "$index" | head -n 1 || true)"
if [ -z "$actual" ]; then
  echo "::error::$index does not contain a canonical link" >&2
  exit 1
fi
actual="$(normalize_origin "$actual")"
if [ "$actual" != "$expected" ]; then
  echo "::error::Built canonical origin is $actual, expected $expected" >&2
  exit 1
fi

mapfile -t locs < <(grep -oP '<loc>\K[^<]+' "$sitemap" || true)
if [ "${#locs[@]}" -eq 0 ]; then
  echo "::error::$sitemap contains no <loc> entries" >&2
  exit 1
fi

bad=()
for loc in "${locs[@]}"; do
  case "$loc" in
    "$expected" | "$expected"*) ;;
    *) bad+=("$loc") ;;
  esac
done
if [ "${#bad[@]}" -gt 0 ]; then
  echo "::error::$sitemap contains URLs outside the expected origin $expected:" >&2
  printf '  %s\n' "${bad[@]}" >&2
  exit 1
fi
if ! grep -Fq "<loc>$expected</loc>" "$sitemap"; then
  echo "::error::$sitemap has no entry for the expected origin $expected" >&2
  exit 1
fi

printf 'Build output uses the expected origin: %s\n' "$expected"