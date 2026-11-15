#!/usr/bin/env bash
set -euo pipefail

test_container=$(docker run --rm -d -p 127.0.0.1::5432 \
    -e POSTGRES_USER=buddy_test -e POSTGRES_PASSWORD=buddy_test \
    -e POSTGRES_DB=buddy_isolated_test pgvector/pgvector:0.8.7-pg17)
trap 'docker stop "$test_container" >/dev/null' EXIT
for ((attempt = 1; attempt <= 30; attempt++)); do
    if docker exec "$test_container" pg_isready -h 127.0.0.1 -U buddy_test -d buddy_isolated_test >/dev/null; then
        break
    fi
    if ((attempt == 30)); then
        docker logs "$test_container" >&2
        exit 1
    fi
    sleep 1
done

test_port=$(docker port "$test_container" 5432/tcp)
export TEST_DATABASE_URL="postgresql+psycopg://buddy_test:buddy_test@${test_port}/buddy_isolated_test"
"$@"
