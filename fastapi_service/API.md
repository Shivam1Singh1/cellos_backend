# CellOS API — v1

Base path: `/api/v1`. The Vue app calls only this service; only this service
calls Frappe.

## Envelope

Every response, success or failure, has the same shape.

```jsonc
// success
{ "ok": true,  "data": { ... } }
// failure — HTTP status matches the error
{ "ok": false, "error": { "code": "invalid_credentials", "message": "Invalid username or password." } }
```

| code                   | HTTP | When                                                      |
| ---------------------- | ---- | --------------------------------------------------------- |
| `missing_credentials`  | 400  | Username or password blank (or whitespace only).            |
| `invalid_credentials`  | 401  | Unknown account **or** wrong password. Identical for both.  |
| `password_expired`     | 401  | Frappe forced a reset and offered no link to do it.         |
| `account_disabled`     | 403  | Password verified, but the account is switched off.         |
| `forbidden`            | 403  | CSRF token missing/wrong, or password sign-in is disabled.  |
| `not_authenticated`    | 401  | No session, or the session is no longer accepted.           |
| `invalid_request`      | 400  | Body failed validation, including unknown fields.           |
| `rate_limited`         | 429  | Per-caller limit hit, or Frappe's own limit.                |
| `two_factor_required`  | 501  | Reached a 2FA path this API cannot complete.                |
| `upstream_unavailable` | 503  | Frappe unreachable.                                         |
| `internal_error`       | 500  | Anything else.                                              |

### Why `invalid_credentials` covers two different causes

An unknown account and a wrong password return a byte-identical body, so the
form cannot be used to discover which addresses are registered.

`account_disabled` is named explicitly and that is safe. Frappe only reports it
*after* the password has verified: `find_by_credentials()` returns disabled
users too (`user.py:743`), and `authenticate()` checks `not user.is_authenticated`
first, reaching the disabled branch only on the `elif` (`auth.py:268-274`). So a
caller who sees it already knew the password.

## Session and CSRF

Sign-in sets two cookies. Frappe's own `sid` never reaches the browser.

| Cookie           | Flags                       | Purpose                              |
| ---------------- | --------------------------- | ------------------------------------ |
| `cellos_session` | HttpOnly, SameSite=Lax      | Opaque handle; the service maps it to the Frappe session. |
| `cellos_csrf`    | readable by script, Lax     | Echo it back in `X-CSRF-Token` on writes. |

Unsafe methods (`POST`/`PUT`/`PATCH`/`DELETE`) require `X-CSRF-Token` to equal
the `cellos_csrf` cookie. Only same-origin script can read that cookie, so a
cross-site form cannot satisfy both.

## Rate limits

Keyed on the caller's address. `X-Forwarded-For` is trusted only from a peer in
`CELLOS_TRUSTED_PROXIES`, so callers cannot choose their own bucket. The same
address is passed to Frappe so its own limits key on the real client rather than
on this service.

| Endpoint                   | Limit         |
| -------------------------- | ------------- |
| `POST /auth/login`           | 10 per minute |
| `POST /auth/forgot-password` | 3 per hour    |

---

## `GET /api/v1/health`

Open. `200` → `{"ok":true,"data":{"status":"ok","service":"CellOS API"}}`

## `POST /api/v1/auth/login`

Body: `{ "usr": string, "pwd": string, "otp"?: string, "tmp_id"?: string }`.
Unknown fields are rejected. `usr` takes an email or a username.

**200 does not mean signed in.** Three outcomes share it:

```jsonc
{ "ok": true, "data": { "status": "authenticated", "user": "...", "full_name": "...",
                        "roles": ["..."], "csrf_token": "..." } }   // cookies set

{ "ok": true, "data": { "status": "password_reset_required", "reset_url": "/update-password?key=..." },
  "message": "Password Reset", "redirect_to": "/update-password?key=..." }  // no cookies

{ "ok": true, "data": { "status": "two_factor_required", "tmp_id": "...", "prompt": "..." } }
// no cookies; resubmit usr + pwd together with otp + tmp_id
```

Failure: `401 invalid_credentials`. An unknown account and a wrong password give
a byte-identical response on purpose — see the note at the end.

## `GET /api/v1/auth/me`

Requires `cellos_session`. `200` → `{"user","full_name","roles","csrf_token"}`.
`401 not_authenticated` when there is no usable session; the Vue app treats that
as "show the login screen", not as an error.

Roles come from Frappe for the signed-in user only. There is no way to ask about
another user: the identity is taken from the cookie, never from the request.

## `POST /api/v1/auth/logout`

Requires `cellos_session` and a valid `X-CSRF-Token`. Ends the Frappe session and
clears both cookies. Cookies are cleared even if the upstream call fails, so a
failure cannot strand someone half signed-in.

## `POST /api/v1/auth/forgot-password`

Body: `{ "user": string }`. Always `200` with the same sentence whatever the
input, so the endpoint cannot be used to discover which addresses are
registered. Only a rate limit (`429`) is reported differently. The emailed link
is built by Frappe and points at its own `/update-password` page.

---

## Why failures are deliberately vague

Frappe answers "Invalid login credentials" for an unknown user and for a wrong
password alike (`frappe/auth.py:260` and `:271`). An earlier version of this
service asked a second endpoint which of the two it was, so the screen could say
"No account found" or "Incorrect password". That endpoint has been removed: it
let anyone with access to the login form test whether an address is registered.

One residual remains. Frappe only hashes a password when the account exists, so
a failed sign-in against a real account takes slightly longer — around 30 ms on
this bench, which is within normal network noise but is a real signal in bulk.
Closing it would mean a constant-time path on the Frappe side.
