#!/usr/bin/env bash
# Resolve and validate the SITE_URL override used by MkDocs builds.
#
# Usage:
#   scripts/validate-site-url.sh [VALUE]
#
# With no argument, reads SITE_URL from the environment. With an argument, uses
# that value (an empty argument is treated as unset).
#
# Prints the value MkDocs should receive — empty when SITE_URL is unset or empty
# — and exits 0. A non-empty value must be an absolute http(s) URL with a host
# and must not contain whitespace or control characters; otherwise it prints
# the reason to stderr and exits 2, so the caller can abort before MkDocs
# starts. The caller assigns the output and passes it as a command-prefix
# assignment (or unsets it) so the value reaches only the build process.
#
# The value is parsed with urllib.parse rather than by stripping a scheme
# string: the scheme must be http or https case-insensitively and exactly
# once, and the authority must be a non-empty host with an optional valid
# port. A two-step "strip http:// then https://" would accept a malformed
# second scheme such as http://https://example.com as the host example.com.
#
# This is the single implementation of the rule: the Makefile docs-build target
# and both release workflow jobs call it, so the allowed schemes, the host
# requirement, the whitespace/control rejection, the unset behaviour and the
# exit code cannot drift between them.
set -euo pipefail

if [ "$#" -gt 0 ]; then
  value="$1"
else
  value="${SITE_URL:-}"
fi

if [ -n "$value" ]; then
  case "$value" in
    *[[:space:][:cntrl:]]*)
      echo "SITE_URL must not contain whitespace or control characters" >&2
      exit 2
      ;;
  esac

  PYTHON_BIN=python3
  command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN=python
  "$PYTHON_BIN" - "$value" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit

value = sys.argv[1]


def fail(message: str) -> None:
    sys.stderr.write(f"SITE_URL {message}\n")
    sys.exit(2)


try:
    parts = urlsplit(value)
except ValueError as exc:
    fail(f"is not a valid URL ({exc})")

scheme = parts.scheme.lower()
if scheme not in ("http", "https"):
    fail("must start with http:// or https://")

if not parts.netloc:
    fail("must include a host after http:// or https://")

# urlsplit splits the authority at the first '/', '?' or '#'. Validate the
# authority itself so a second scheme smuggled into it
# (http://https://example.com) is rejected instead of being read as a host.
hostport = parts.netloc.rpartition("@")[2]
if hostport.startswith("["):
    end = hostport.find("]")
    if end == -1:
        fail("must include a valid host and port after http:// or https://")
    remainder = hostport[end + 1 :]
    if remainder and (not remainder.startswith(":") or not remainder[1:].isdigit()):
        fail("must include a valid host and port after http:// or https://")
elif ":" in hostport:
    host, _, port = hostport.rpartition(":")
    if not host or ":" in host or not port.isdigit():
        fail("must include a valid host and port after http:// or https://")

# Normalize the scheme to lowercase. MkDocs canonicalizes it, but the deploy
# assertion compares the emitted origin with the built sitemap, so the
# validator must not hand back a mixed-case scheme.
print(urlunsplit((scheme, parts.netloc, parts.path, parts.query, parts.fragment)), end="")
PY
fi