# CellOS FastAPI service

Login module only. Runs beside the Frappe bench, in its own virtualenv.

## Layout

```
app/main.py                          app factory
app/core/                            config, database, security, exceptions
app/api/deps.py                      shared dependencies
app/api/v1/                          router, auth, health
app/schemas/                         request and response models
app/models/                          empty; no ORM models are defined
app/repositories/                    empty; nothing reads the database yet
app/services/auth.py                 login orchestration
app/integrations/frappe_client.py    all Frappe HTTP calls
tests/
```

## Endpoints

| Method | Path | Auth |
| --- | --- | --- |
| GET | `/api/v1/health` | open |
| POST | `/api/v1/auth/login` | open |
| GET | `/api/v1/auth/me` | session cookie |
| POST | `/api/v1/auth/logout` | session cookie + CSRF header |
| POST | `/api/v1/auth/forgot-password` | open, rate limited by Frappe |

Every response uses one shape: `{"ok": true, "data": {...}}` or
`{"ok": false, "error": {"code": "...", "message": "..."}}`.

Error codes: `not_authenticated`, `invalid_credentials`, `user_not_found`,
`invalid_password`, `forbidden`, `invalid_request`, `rate_limited`,
`upstream_unavailable`, `not_found`, `internal_error`.

## Why a failed sign-in names the reason

`/auth/login` answers `user_not_found` or `invalid_password` rather than one
message for both. Frappe cannot tell them apart in its response -- it returns
"Invalid login credentials" for an unknown user and a wrong password alike
(`frappe/auth.py:260` and `:271`) -- so after a rejected attempt the service
asks `cellos_backend.api.v1.auth.identifier_exists` which it was.

This is a product decision, made knowingly. It does mean the form can be used
to test whether an account exists. What bounds it:

- the lookup is never reached without a real sign-in attempt first, and is not
  exposed anywhere on `/api/v1`;
- it is rate limited to 5 requests per minute per IP on the Frappe side, on top
  of this service's own per-caller login limit;
- if the lookup is unavailable or rate limited, the answer falls back to
  `invalid_credentials` / "Invalid username or password.", which names neither.

`/auth/forgot-password` is **not** subject to this and still answers identically
for every address.

## Session and CSRF

Sign-in forwards the credentials to Frappe's own `/api/method/login`. Frappe
verifies them and returns its `sid`; this service stores that `sid` in an
HttpOnly cookie (`cellos_session`) that JavaScript cannot read, and issues a
separate readable `cellos_csrf` cookie. State-changing requests must echo that
value in the `X-CSRF-Token` header, which is checked with a constant-time
compare. Nothing is written to localStorage or sessionStorage.

Passwords are never stored, hashed, verified or logged here. They are forwarded
once to Frappe and held only as a `SecretStr` in between.

`/auth/login` and `/auth/forgot-password` are exempt from the CSRF check because
no session exists yet to protect; both rely on `SameSite=Lax` plus Frappe's own
rate limiting.

## Database

Nothing in the login module reads MariaDB. `app/core/database.py` builds a
read-only SQLAlchemy engine lazily and raises if `CELLOS_READ_DB_URL` is unset,
which it is: no read-only database user has been created. No DocType, table or
field is created or altered by this service.

## Running

```
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
./.venv/bin/python -m uvicorn app.main:app --reload --port 8001
```

Tests:

```
./.venv/bin/python -m pytest tests -q
```

## Not implemented

A forced password reset is reported as `password_reset_required` with the
Frappe reset URL; completing the reset still happens on Frappe's own page.

Two-factor sign-in is prompted for rather than refused: Frappe answers 200 with
`tmp_id` + `verification` and no session, which the service returns as
`two_factor_required` so the caller can collect the code and re-submit it with
the original credentials. It is disabled on this site, so the path is wired but
not exercised against a live second factor.
