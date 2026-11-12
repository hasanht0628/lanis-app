"""Pydantic payload models shared by workflows, activities and the API.

Kept separate from workflow modules so the Temporal sandbox can import them as
pass-through modules (one class identity inside and outside the sandbox).
"""
