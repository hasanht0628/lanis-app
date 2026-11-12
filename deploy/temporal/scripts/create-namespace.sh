#!/bin/sh
# Waits for the Temporal server, then creates the namespace if it does not exist. Safe to re-run.
set -eu

NAMESPACE="${DEFAULT_NAMESPACE:-default}"
ADDRESS="${TEMPORAL_ADDRESS:-temporal:7233}"
RETENTION="${NAMESPACE_RETENTION:-168h}"
MAX_ATTEMPTS=30

attempt=1
until temporal operator cluster health --address "$ADDRESS" >/dev/null 2>&1; do
  if [ "$attempt" -ge "$MAX_ATTEMPTS" ]; then
    echo "Temporal server at $ADDRESS did not become healthy"
    exit 1
  fi
  echo "Waiting for Temporal server (attempt $attempt/$MAX_ATTEMPTS)..."
  attempt=$((attempt + 1))
  sleep 2
done

if temporal operator namespace describe -n "$NAMESPACE" --address "$ADDRESS" >/dev/null 2>&1; then
  echo "Namespace '$NAMESPACE' already exists"
else
  temporal operator namespace create -n "$NAMESPACE" --retention "$RETENTION" --address "$ADDRESS"
  echo "Namespace '$NAMESPACE' created (retention $RETENTION)"
fi
