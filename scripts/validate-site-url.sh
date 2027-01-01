#!/usr/bin/env bash
# Resolve and validate the SITE_URL override used by MkDocs builds.
#
# Usage:
#   scripts/validate-site-url.sh [VALUE]
#
# With no argument, reads SITE_URL from the environment. With an argument, uses
# that value (an empty argument is treated as unset).
#
# Prints the value MkDocs should receive — empty when SITE_URL is unset or
# empty — and exits 0. A non-empty value must be an absolute http(s) URL with
# a host and, if present, a port in range 0-65535. It must not contain
# whitespace, control characters, backslashes, a query string, a fragment,
# userinfo (credentials such as "https://user:pass@example.com/") or an
# ampersand, a double quote, "<" or ">". Each is
# rejected because MkDocs canonicalizes and sitemap-encodes such input
# inconsistently: a query or fragment on site_url produces a root <loc> that
# does not match its children, a backslash is normalized by browsers to "/" so
# the emitted origin would differ from the one the operator typed, userinfo
# is easy to miss in logs or in the value that lands in sitemap.xml and the
# canonical link, leaking credentials into a public artifact, and an
# ampersand, double quote or angle brackets can make the canonical href parse
# differently from the URL text or produce invalid HTML; the sitemap XML
# escapes its text separately. A reason is
# printed to stderr and the exit status is 2, so the caller can abort before
# MkDocs starts. The caller assigns the output and passes it as a
# command-prefix assignment (or unsets it) so the value reaches only the build
# process.
#
# The value is parsed with urllib.parse rather than by stripping a scheme
# string: the scheme must be http or https case-insensitively and exactly
# once, and the authority must be a non-empty host with an optional valid
# port. A two-step "strip http:// then https://" would accept a malformed
# second scheme such as http://https://example.com as the host example.com.
#
# This is the single implementation of the rule: the Makefile docs-build target
# and both release workflow jobs call it, so the allowed schemes, the host
# requirement, the optional port range, the whitespace/control/query/fragment/
# backslash rejection, the userinfo rejection, the unset behaviour and the exit
# code cannot drift between them.
set -euo pipefail

if [ "$#" -gt 0 ]; then
  value="$1"
else
  value="${SITE_URL:-}"
fi

if [ -n "$value" ]; then
  PYTHON_BIN=python3
  command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN=python
  "$PYTHON_BIN" - "$value" <<'PY'
import sys
from urllib.parse import urlsplit, urlunsplit

value = sys.argv[1]


def fail(message: str) -> None:
    sys.stderr.write(f"SITE_URL {message}\n")
    sys.exit(2)


def valid_port(text: str) -> bool:
    """Return True when TEXT is a decimal ASCII port in the 0-65535 range."""
    if not text.isascii() or not text.isdigit():
        return False
    return 0 <= int(text) <= 65535


# Reject whitespace and control characters with explicit codepoint checks so
# the rule is identical under every locale. A bash [[:space:]] pre-check is
# locale-dependent and accepts NBSP (U+00A0) and other Unicode spaces under
# LC_ALL=C, which would make the same SITE_URL validate in one environment
# and be rejected in another.
if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
    fail("must not contain whitespace or control characters")


try:
    parts = urlsplit(value)
except ValueError as exc:
    fail(f"is not a valid URL ({exc})")

scheme = parts.scheme.lower()
if scheme not in ("http", "https"):
    fail("must start with http:// or https://")

# A backslash is not a URL delimiter, but browsers normalize it to "/" before
# resolving the request. Accepting it would print a value whose origin differs
# from the origin MkDocs emits, so reject it outright.
if "\\" in value:
    fail("must not contain a backslash")

if not parts.netloc:
    fail("must include a host after http:// or https://")

# Userinfo (a "user:pass@" authority, or an ambiguous "***@evil.com" form) is
# not a valid site base: MkDocs would publish the credentials verbatim into
# sitemap.xml and the canonical link, where they leak into a public artifact.
# Reject it before the host/port check so the authority is unambiguous.
if "@" in parts.netloc:
    fail("must not include userinfo or credentials in the authority")

# A query or fragment makes MkDocs emit a root <loc> that only carries them,
# while child URLs do not, so the sitemap mixes origins/paths and the build
# assertion rejects it. Neither belongs in a base URL.
if parts.query or parts.fragment:
    fail("must not include a query string or fragment")

# A double quote would terminate the double-quoted canonical attribute early,
# and "<" / ">" are invalid in an attribute value. A raw "&" can also start a
# character reference (MkDocs does not escape it in the canonical, though it
# does in the sitemap), so all four are rejected: the build must not contain
# malformed HTML or a canonical that a browser decodes differently. This runs
# after the query/fragment check so a value with both is reported for the
# query first, which is the more specific rule.
if "&" in value or '"' in value or "<" in value or ">" in value:
    fail(
        "must not contain HTML-significant characters (&, double quote, < or >) "
        "that MkDocs emits unescaped in HTML attributes or XML text"
    )

# urlsplit splits the authority at the first '/', '?' or '#'. Validate the
# authority itself so a second scheme smuggled into it
# (http://https://example.com) is rejected instead of being read as a host.
hostport = parts.netloc.rpartition("@")[2]
if hostport.startswith("["):
    end = hostport.find("]")
    if end == -1:
        fail("must include a valid host after http:// or https://")
    remainder = hostport[end + 1 :]
    if remainder and (not remainder.startswith(":") or not valid_port(remainder[1:])):
        fail(
            "must include a valid host after http:// or https:// "
            "(port, when present, must be between 0 and 65535)"
        )
elif ":" in hostport:
    host, _, port = hostport.rpartition(":")
    if not host or ":" in host or not valid_port(port):
        fail(
            "must include a valid host after http:// or https:// "
            "(port, when present, must be between 0 and 65535)"
        )

# Normalize the scheme to lowercase. MkDocs canonicalizes it, but the deploy
# assertion compares the emitted origin with the built sitemap, so the
# validator must not hand back a mixed-case scheme.
print(urlunsplit((scheme, parts.netloc, parts.path, parts.query, parts.fragment)), end="")
PY
fi