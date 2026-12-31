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
# <loc> values are read from the XML document, not grepped out of the raw text,
# so character references such as &amp; are decoded before the origin prefix is
# compared; the raw text would otherwise contain "&amp;" and be reported as a
# foreign origin. The same is true of a root loc carrying a query or fragment
# that the sitemap escaped: only the decoded URL is checked.
#
# Exit codes: 0 when the build matches; 1 on a missing file, missing canonical,
# wrong origin or mixed sitemap; 2 on an invalid expected origin or usage error.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VALIDATOR="$SCRIPT_DIR/validate-site-url.sh"
DEFAULT_ORIGIN="https://tech-cheat-sheets-and-notes.vercel.app/"

PYTHON_BIN=python3
command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN=python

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

# Print the decoded <loc> text of every entry in SITEMAP, one per line.
# Parsing the XML document (instead of grepping the raw text) decodes character
# references such as &amp; so the origin prefix is compared against the URL
# actually emitted by MkDocs.
sitemap_locs() {
  "${PYTHON_BIN}" - "$1" <<'PY'
import sys
import xml.etree.ElementTree as ET

try:
    root = ET.parse(sys.argv[1]).getroot()
except ET.ParseError as exc:
    sys.stderr.write(f"::error::{sys.argv[1]} is not valid XML: {exc}\n")
    sys.exit(1)

for element in root.iter():
    if element.tag.rsplit("}", 1)[-1] == "loc" and element.text:
        print(element.text)
PY
}

# Print the href of the first canonical link in INDEX.
#
# The document is parsed with html.parser rather than a quote-delimited grep:
# a " inside the href would truncate the text match, and character references
# would stay encoded. HTMLParser decodes character references in attribute
# values and handles any attribute order or quoting style.
canonical_href() {
  "${PYTHON_BIN}" - "$1" <<'PY'
import sys
from html.parser import HTMLParser


class _CanonicalLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "link":
            return
        values = {name.lower(): value for name, value in attrs if value is not None}
        rel = values.get("rel", "")
        if "canonical" in {part.strip().lower() for part in rel.split()}:
            href = values.get("href")
            if href is not None:
                self.hrefs.append(href)


parser = _CanonicalLinkParser()
with open(sys.argv[1], encoding="utf-8", errors="replace") as handle:
    parser.feed(handle.read())

if not parser.hrefs:
    sys.exit(1)
print(parser.hrefs[0])
PY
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

# The shared validator enforces the scheme, host and whitespace/control rules
# and prints the value MkDocs should receive with the scheme normalized to
# lowercase. Keep this as the only implementation of those rules: duplicate
# checks here and in resolve-deploy-origin.sh would drift again. Assign the
# validator output back to expected so the built URLs are compared against the
# same value MkDocs used, not the caller's original spelling (an uppercase
# scheme would otherwise never match the lowercase scheme MkDocs emits).
if ! validation="$("$VALIDATOR" "$expected" 2>&1)"; then
  echo "::error::Expected origin is not a valid http(s) URL: $expected" >&2
  printf '%s\n' "$validation" >&2
  exit 2
fi
expected="$validation"
expected="$(normalize_origin "$expected")"

for file in "$sitemap" "$index"; do
  if [ ! -f "$file" ]; then
    echo "::error::Expected build output not found: $file" >&2
    exit 1
  fi
done

actual="$(canonical_href "$index" || true)"
if [ -z "$actual" ]; then
  echo "::error::$index does not contain a canonical link" >&2
  exit 1
fi
if ! url_under_origin "$expected" "$actual"; then
  echo "::error::Built canonical URL $actual is not under expected origin $expected" >&2
  exit 1
fi

if ! locs_text="$(sitemap_locs "$sitemap")"; then
  exit 1
fi
if [ -z "$locs_text" ]; then
  echo "::error::$sitemap contains no <loc> entries" >&2
  exit 1
fi
mapfile -t locs <<< "$locs_text"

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