#!/bin/sh
# Disposable Docker volume only. The fixture never binds the checkout or host data.
set -eu
cd "$(dirname "$0")/.."
image=python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
volume=$(docker volume create)
trap 'docker volume rm "$volume" >/dev/null' EXIT
docker run --rm --network none --read-only --cap-drop ALL --cap-add CHOWN \
    --mount "type=volume,source=$volume,target=/writer" "$image" chown 12345:12345 /writer
COPYFILE_DISABLE=1 tar --format=ustar -cf - deploy/check.py scripts/check_linux_wal.py \
    task_manager/__init__.py task_manager/config.py task_manager/database.py \
    task_manager/accounts/__init__.py task_manager/accounts/sessions.py |
docker run -i --rm --network none --read-only --user 12345:12345 \
    --cap-drop ALL --security-opt no-new-privileges --tmpfs /code:mode=0700,uid=12345,gid=12345 \
    --mount "type=volume,source=$volume,target=/writer" \
    --mount "type=volume,source=$volume,target=/reader,readonly" "$image" \
    sh -ec 'cd /code && tar -xf - && python -B -m scripts.check_linux_wal /writer /reader'
