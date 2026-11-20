"""Document templates: the firm's letter and court-form library (document_templates/).

library.py   reads the package from disk and turns it into versionable parts
validation.py  checks a whole package before it is loaded (manifest, schema, every render)
render.py    fills one template with case data -> HTML (sandboxed Jinja2, strict)
pdf.py       HTML -> PDF through Gotenberg (headless Chromium)
repository.py  loads parts into `document_templates` as versions and reads the current ones
"""
