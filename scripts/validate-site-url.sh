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
# — and exits 0. A non-empty value that does not start with http:// or https://
# prints the reason to stderr and exits 2, so the caller can abort before MkDocs
# starts. The caller assigns the output and passes it as a command-prefix
# assignment (or unsets it) so the value reaches only the build process.
#
# This is the single implementation of the rule: the Makefile docs-build target
# and both release workflow jobs call it, so the allowed schemes, the unset
# behaviour and the exit code cannot drift between them.
set -euo pipefail

if [ "$#" -gt 0 ]; then
  value="$1"
else
  value="${SITE_URL:-}"
fi

if [ -n "$value" ]; then
  case "$value" in
    https://*|http://*) ;;
    *)
      echo "SITE_URL must start with http:// or https://" >&2
      exit 2
      ;;
  esac
fi

printf '%s' "$value"