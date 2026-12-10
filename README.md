# Kadabu Central Log — API

Flask + PostgreSQL backend for the Kadabu Central Log PWA. The specification is the
*Kadabu Central Log — Backend Build Guide* (revised after the production-readiness audit).

## Run it locally (Mac or Windows)

You need Python 3.12+ and PostgreSQL 13+ (16 is what CI uses). Redis is optional on your own
computer: leave `REDIS_URL` empty and rate limits are kept in memory. Staging and production need it.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env               # then edit DATABASE_URL if needed
createdb kadabu
flask db upgrade                   # create the tables
flask seed                         # demo data (development only)
flask run                          # http://localhost:5000/health
```

Tests need an empty database called `kadabu_test` (or set `TEST_DATABASE_URL`):

```bash
createdb kadabu_test
pytest
ruff check .
```

Sign-in is by WhatsApp (`SIGNIN_CHANNEL=whatsapp`): the app shows a code to send to the business
number. In development there is no Meta connection, so `POST /api/v1/dev/whatsapp
{"from": "<phone>", "text": "KADABU 123456"}` (or the "pretend I sent it" button in the app) stands
in for the message. With `SIGNIN_CHANNEL=sms` the text is printed in the server log and the code in
`OTP_DEV_CODE` also works. The app refuses to start in staging or production if `OTP_DEV_CODE` is set.

## Production notes

- Set `APP_ENV=production`, a 32+ character `SECRET_KEY`, `REDIS_URL`, an https `APP_ORIGIN`,
  the WhatsApp settings (docs/GO_LIVE.md section 2a), and `TRUSTED_PROXIES` to the exact number of proxies in front of the app.
- Create the two database users with `scripts/db_roles.sql`. Migrations run as
  `kadabu_migrate` (`DATABASE_MIGRATE_URL`); the API runs as `kadabu_app` (`DATABASE_URL`).
- Start: `gunicorn -w 3 wsgi:app` and `rq worker`.
