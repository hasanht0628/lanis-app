"""Who is calling the API.

tokens.py     issue (dev only) and verify bearer tokens: dev = HS256 with AUTH_DEV_SIGNING_KEY,
              oidc = the identity provider's signed tokens checked against its JWKS
principal.py  the signed-in staff member (`Principal`) resolved from a verified token
permissions.py  role sets for what each part of the API allows

Authorization is layered: the API checks roles here; the workflow and the database still check
them again for decisions (approvals trigger, release roles, resume roles).
"""
