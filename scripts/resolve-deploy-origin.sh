#!/usr/bin/env bash
# Resolve the site origin a release must deploy.
#
# Usage: scripts/resolve-deploy-origin.sh [SITE_URL] [VERCEL_ENV_FILE]
#
# Precedence: the GitHub variable SITE_URL (first argument) wins when non-empty;
# otherwise SITE_URL from the Vercel production environment file (second
# argument, normally .vercel/.env.production.local written by `vercel pull`)
# wins; otherwise the mkdocs.yml production default is used. The chosen value
# is validated by scripts/validate-site-url.sh, so a non-http(s) scheme exits 2
# before `vercel build` runs and cannot be used for the deployment payload.
#
# Prints the resolved origin on stdout and exits 0. An invalid value prints the
# reason to stderr and exits 2; a missing Vercel env file or an empty SITE_URL
# there is treated as unset and falls through to the default.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VALIDATOR="$SCRIPT_DIR/validate-site-url.sh"
DEFAULT_ORIGIN="https://tech-cheat-sheets-and-notes.vercel.app/"

site_url="${1:-}"
env_file="${2:-}"

validate_origin() {
  local value="$1"
  # A literal whitespace character in a URL is invalid, and rejecting it also
  # keeps the value safe to pass through $GITHUB_OUTPUT / $GITHUB_ENV.
  case "$value" in
    *[[:space:]]*)
      echo "::error::SITE_URL must not contain whitespace: $value" >&2
      return 2
      ;;
  esac
  "$VALIDATOR" "$value"
}

read_vercel_site_url() {
  local file="$1" value
  [ -n "$file" ] && [ -r "$file" ] && [ ! -d "$file" ] || return 1
  value="$(grep -E '^[[:space:]]*(export[[:space:]]+)?SITE_URL=' "$file" | tail -n 1 | cut -d= -f2- || true)"
  [ -n "$value" ] || return 1
  value="${value%\"}"
  value="${value#\"}"
  value="${value%\'}"
  value="${value#\'}"
  printf '%s' "$value"
}

if [ -n "$site_url" ]; then
  if ! resolved="$(validate_origin "$site_url")"; then
    echo "::error::vars.SITE_URL is invalid: $site_url" >&2
    exit 2
  fi
  printf '%s' "$resolved"
  exit 0
fi

if vercel_value="$(read_vercel_site_url "$env_file")"; then
  if ! resolved="$(validate_origin "$vercel_value")"; then
    echo "::error::SITE_URL in ${env_file:-the Vercel production environment} is invalid: $vercel_value" >&2
    exit 2
  fi
  printf '%s' "$resolved"
  exit 0
fi

resolved="$(validate_origin "$DEFAULT_ORIGIN")"
printf '%s' "$resolved"