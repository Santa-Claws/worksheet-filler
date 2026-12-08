#!/bin/sh
# Opt-in only: creates fresh documents in the server browser account.
set -eu
cd "$(dirname "$0")/.."
exec node scripts/google_docs_e2e.mjs "$@"
