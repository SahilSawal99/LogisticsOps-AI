#!/bin/sh
# Bring the schema up to date, then start the app.
#
# This exists because the alternative bit: `create_all` creates missing tables
# but never ALTERs an existing one, so adding a column left a deployed
# container crash-looping on "column tickets.external_id does not exist" while
# the code and the database disagreed.
#
# Migrations run before the app, not inside it, so a failed migration stops
# the deploy with a clear error instead of a half-started service. With more
# than one replica this belongs in an init container or a release job so it
# runs once rather than per pod; at one replica, here is correct and honest.
set -e

echo "Running database migrations..."
alembic upgrade head

echo "Starting the API..."
exec "$@"
