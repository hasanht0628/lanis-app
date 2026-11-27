"""Read models for the staff UI: database rows -> the shapes each screen shows.

Read-only (no writes, no workflow calls). One module per screen area: approvals, cases, agents
(agent runs), attention (escalations, failures), documents; `common` has the shared pieces.
Consumer details are shown to staff in full EXCEPT the SSN, which never leaves the database.
"""
