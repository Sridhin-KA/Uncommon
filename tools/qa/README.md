# Local SQLite QA

Run these from the `uncommon/` Django project directory, with the repository's `.venv` at its parent. The settings module requires `UNCOMMEN_QA_DB`, uses SQLite, disables dotenv loading, removes `DATABASE_URL` before importing project settings, and disables migration modules. Django's test runner creates its temporary test database by synchronizing model tables; no migrations are applied.

Full discovered suite:

```sh
env -u DATABASE_URL PYTHONPATH=../tools/qa DJANGO_SETTINGS_MODULE=sqlite_settings UNCOMMEN_QA_DB=/tmp/uncommen-seo-release.sqlite3 ../.venv/bin/python manage.py test --noinput
```

SEO URL and metadata tests, including the Contact Organization JSON-LD check:

```sh
env -u DATABASE_URL PYTHONPATH=../tools/qa DJANGO_SETTINGS_MODULE=sqlite_settings UNCOMMEN_QA_DB=/tmp/uncommen-seo-release.sqlite3 ../.venv/bin/python manage.py test customer.test_seo_review --noinput
```
