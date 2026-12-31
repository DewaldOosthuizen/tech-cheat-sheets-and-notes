#!/usr/bin/env bash
# Assert that a built MkDocs site uses one origin everywhere.
#
# Usage: scripts/assert-build-output.sh [--expected ORIGIN] [--sitemap FILE] [--index FILE]
#
# The canonical link in INDEX and every <loc> in SITEMAP must live under
# EXPECTED_ORIGIN (default: the mkdocs.yml production origin). Comparison is by
# scheme and host, plus the expected path prefix when EXPECTED_ORIGIN carries a
# path. A canonical or sitemap loc may therefore carry a path suffix — for
# example /index.html when use_directory_urls is false — and a sitemap may use
# that form instead of a bare root loc. A trailing slash on EXPECTED_ORIGIN is
# optional because MkDocs normalizes it. A sitemap that mixes the expected
# origin with another origin is rejected, so a preview build cannot slip through
# a canonical-only check.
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
mkdocs.yml production origin). Comparison is by scheme and host plus the
expected path prefix, so /index.html suffixes from use_directory_urls: false
are accepted. A trailing slash on EXPECTED_ORIGIN is optional because MkDocs
normalizes it.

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

# Split an absolute URL into scheme, host and path. Prints a tab-separated
# triple; a URL without a path is reported with "/" so the bare origin and the
# root page compare equal.
url_parts() {
  local url="$1"
  if [[ "$url" =~ ^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]+)(.*)$ ]]; then
    printf '%s\t%s\t%s\n' \
      "${BASH_REMATCH[1]}" \
      "${BASH_REMATCH[2]}" \
      "${BASH_REMATCH[3]:-/}"
  else
    return 1
  fi
}

# Return 0 when ACTUAL is under EXPECTED: same scheme and host, and when
# EXPECTED has a path, ACTUAL's path starts with it. EXPECTED is normalized to
# end with "/", so a path prefix always has a "/" boundary — /team/ matches
# /team/index.html but not /team-evil/index.html.
url_under_origin() {
  local expected="$1" actual="$2"
  local expected_scheme expected_host expected_path
  local actual_scheme actual_host actual_path

  IFS=$'\t' read -r expected_scheme expected_host expected_path \
    < <(url_parts "$expected") || return 1
  IFS=$'\t' read -r actual_scheme actual_host actual_path \
    < <(url_parts "$actual") || return 1

  [ "$expected_scheme" = "$actual_scheme" ] || return 1
  [ "$expected_host" = "$actual_host" ] || return 1
  case "$actual_path" in
    "$expected_path"*) return 0 ;;
    *) return 1 ;;
  esac
}

# The shared validator enforces the scheme, host and whitespace/control rules.
# Keep this as the only implementation of those rules: duplicate checks here
# and in resolve-deploy-origin.sh would drift again.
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
if ! url_under_origin "$expected" "$actual"; then
  echo "::error::Built canonical URL $actual is not under expected origin $expected" >&2
  exit 1
fi

mapfile -t locs < <(grep -oP '<loc>\K[^<]+' "$sitemap" || true)
if [ "${#locs[@]}" -eq 0 ]; then
  echo "::error::$sitemap contains no <loc> entries" >&2
  exit 1
fi

bad=()
for loc in "${locs[@]}"; do
  if ! url_under_origin "$expected" "$loc"; then
    bad+=("$loc")
  fi
done
if [ "${#bad[@]}" -gt 0 ]; then
  echo "::error::$sitemap contains URLs outside the expected origin $expected:" >&2
  printf '  %s\n' "${bad[@]}" >&2
  exit 1
fi

printf 'Build output uses the expected origin: %s\n' "$expected"