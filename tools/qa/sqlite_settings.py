"""Development-only Django settings for throwaway SQLite QA runs."""

import os

# Prevent settings.py's dotenv loader from importing any local DATABASE_URL.
os.environ.pop("DATABASE_URL", None)
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from uncommon.settings import *  # noqa: E402,F403


qa_database_path = os.environ.get("UNCOMMEN_QA_DB")
if not qa_database_path:
    raise RuntimeError("Set UNCOMMEN_QA_DB to a throwaway SQLite file path.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": qa_database_path,
        "OPTIONS": {"timeout": 20},
    }
}
DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1", "uncommen.in", "www.uncommen.in"]
MIGRATION_MODULES = {
    "admin": None,
    "auth": None,
    "contenttypes": None,
    "sessions": None,
    "sites": None,
    "account": None,
    "socialaccount": None,
    "admin_panel": None,
    "customer": None,
}
