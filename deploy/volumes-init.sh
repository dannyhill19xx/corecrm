#!/bin/sh
# Gives every declared volume of the Core CRM delivery to the process that writes it
# (criterion 9 of ROADMAP Phase 12.1, D-10-38, plan 12.1-21). ASCII only, POSIX sh.
#
# A fresh named volume is created by Docker as root:root 0755, while the backend
# processes run as the image user (uid 10001, `useradd` in deploy/Dockerfile.backend).
# Whoever mounted the volume first decided whether uploads worked at all: measured by
# plan 10-27, POST /api/imports/staging answered 503 on every file.
#
# This script is the entrypoint of the one-shot compose service `volumes` (backend
# image, user 0:0, no network, no secrets, no dependencies). Every writer of a named
# volume -- api, ari, sweep, importparse and `migrate`, which the wrapper's one-shot
# verbs (restore, storage relayout, tenant delete) run with the volume mounted
# read-write -- waits for it with `condition: service_completed_successfully`. The
# runtime processes stay non-root (criterion 22): this is the only root step, and it
# touches only the volumes named below.
#
# Per volume:
#   * the root is given to the image user when its owner differs, mode 0755;
#   * `_staging` (the store's temporary directory), when present, the same;
#   * read bits, ONLY where missing (`find -perm`, no blanket chown -R / chmod -R):
#     every file a+r, every directory a+rx. The worker (uid 10002) reads what api,
#     ari and importparse (uid 10001) wrote; the store laid files 0600 before 12.1-21
#     (D-12.1-33), and an upgrade must make those readable too, not only new ones.
#     `_staging` is skipped: unfinished uploads are nobody's to read.
#
# Idempotent: a repeat finds nothing to change and says `kept` and `0`.
#
# The `give` lines below are the census of the volumes: every named volume a writer
# mounts read-write appears here once, and backend/tests/boundary/test_volume_writers.py
# holds compose.yaml and this file equal. Measured in a built image by
# backend/tests/integration/test_volume_ownership.py.
set -eu

user=corecrm
uid=$(id -u "$user")
gid=$(id -g "$user")

give() {
    name=$1
    root=$2
    if [ -L "$root" ] || [ ! -d "$root" ]; then
        echo "volumes: $name: no directory at $root -- the volume is not mounted" >&2
        exit 78
    fi
    state=kept
    if [ "$(stat -c %u:%g "$root")" != "$uid:$gid" ]; then
        chown "$uid:$gid" "$root"
        state=given
    fi
    chmod 0755 "$root"
    staging=$root/_staging
    if [ -d "$staging" ] && [ ! -L "$staging" ]; then
        if [ "$(stat -c %u:%g "$staging")" != "$uid:$gid" ]; then
            chown "$uid:$gid" "$staging"
        fi
        chmod 0755 "$staging"
    fi
    # Two walks: the count goes through a pipe (its status is the status of `wc`), the
    # change does not -- a chmod that fails stops the script under `set -e`, and the
    # writers never start on a half-opened volume.
    opened=$(find "$root" -path "$staging" -prune -o \
        \( -type f ! -perm -0444 -print \) -o \( -type d ! -perm -0555 -print \) | wc -l)
    find "$root" -path "$staging" -prune -o \
        \( -type f ! -perm -0444 -exec chmod a+r {} + \) -o \
        \( -type d ! -perm -0555 -exec chmod a+rx {} + \)
    echo "volumes: $name $root $state to $user ($uid:$gid, 0755), made readable: $opened"
}

give documents /var/lib/corecrm/documents
