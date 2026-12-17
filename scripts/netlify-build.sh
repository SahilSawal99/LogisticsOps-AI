#!/usr/bin/env bash
#
# Build the public app and write its routing rules.
#
# The app calls `/api/chat` on its own origin. Nothing routed that anywhere
# until now, so the deployed site answered its own chat requests with the 404
# page — verified with curl against the live site while auditing LOG-002.
#
# The proxy is written to `dist/_redirects` rather than `netlify.toml`:
# Netlify parses the toml before this script runs, and reads `_redirects` from
# the publish directory afterwards, so this is the only one of the two that
# can depend on an environment variable.
#
# A same-origin proxy also means the browser never makes a cross-origin
# request, so no CORS preflight is involved and `CORS_ORIGINS` on the backend
# does not need to list the site at all.
#
# With BACKEND_ORIGIN unset the API rule is omitted. That is deliberate: a
# proxy to a wrong origin yields a confusing 502, whereas no proxy yields the
# behaviour the site already had — "the service could not be reached" — which
# is honest and diagnosable. The build log says which happened.
set -euo pipefail

npm run build

redirects="dist/_redirects"

if [[ -n "${BACKEND_ORIGIN:-}" ]]; then
  origin="${BACKEND_ORIGIN%/}"   # no trailing slash, or the target doubles it
  case "$origin" in
    https://*) ;;
    http://localhost*|http://127.0.0.1*) ;;   # for `netlify dev` only
    *)
      echo "ERROR: BACKEND_ORIGIN must be an https origin; got '$origin'" >&2
      exit 1
      ;;
  esac
  echo "Proxying /api/* to $origin"
  # The API rule first. Netlify takes the first match, so the SPA catch-all
  # below must not be able to swallow it.
  printf '/api/*  %s/api/:splat  200!\n' "$origin" > "$redirects"
else
  echo "WARNING: BACKEND_ORIGIN is not set." >&2
  echo "  /api/* will not be proxied and the chat will report that the service" >&2
  echo "  cannot be reached. Set BACKEND_ORIGIN to the backend's https origin" >&2
  echo "  (no trailing slash) in Netlify's environment variables." >&2
  : > "$redirects"
fi

# The SPA fallback, always last.
printf '/*  /index.html  200\n' >> "$redirects"

echo "--- dist/_redirects ---"
cat "$redirects"
