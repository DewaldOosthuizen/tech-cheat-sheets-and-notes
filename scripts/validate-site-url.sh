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

  case "$value" in
    https://*|http://*) ;;
    *)
      echo "SITE_URL must start with http:// or https://" >&2
      exit 2
      ;;
  esac

  # The authority is everything between the scheme and the first /, ? or #.
  # Requiring it to be non-empty rejects a bare "https://" and empty authorities
  # such as "https:///path" or "https://?q=1".
  remainder="${value#http://}"
  remainder="${remainder#https://}"
  authority="${remainder%%[/?#]*}"
  case "$authority" in
    "")
      echo "SITE_URL must include a host after http:// or https://" >&2
      exit 2
      ;;
  esac
fi

printf '%s' "$value"