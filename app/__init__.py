# app/__init__.py
# Makes `app/` a Python package so modules can import each other with:
#   from app.config import COMPLIANCE_CONFIG
#   from app.models import FlaggedTransaction
# Without this file, Python does not recognise the folder as a package.
