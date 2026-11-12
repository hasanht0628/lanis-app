"""Temporal SDK glue: client connection, worker bootstrap, registry, interceptors.

This package knows *where* Temporal is (from config); it does not contain the Temporal server.
Moving from local dev to the self-hosted AWS server only changes TEMPORAL_* env vars.
"""
