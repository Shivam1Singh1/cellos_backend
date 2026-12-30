# Which `cellos_backend` doc_events fire on mycart saves

**Nothing in this document has been changed. It is a report, as asked.**

Date: 2026-12-30 · Audited against `site_local` · mycart HEAD `884b93e`, clean.

---

## The short answer

**Both of them, on every save, from every UI — including mycart's.**

`doc_events` is a site-wide hook, not an app-scoped one. Frappe loads the hooks
of every installed app and fires them on any save of the named DocType, whoever
saved it and from wherever. `cellos_backend` is installed on `site_local`:

```
$ bench --site site_local list-apps
mycart                     0.0.1    main
cellos_backend             0.0.1    develop
```

So these are live right now, on the site mycart serves:

| DocType | Events hooked | Handler |
|---|---|---|
| `Healthcare Professional Profile` | `validate`, `before_submit`, `on_update_after_submit` | `services.guard.guard_profile` |
| `Hospital Facility` | `validate`, `before_submit`, `on_update_after_submit` | `services.guard.guard_facility` |

Source: [`cellos_backend/hooks.py:252-266`](cellos_backend/hooks.py).

mycart's own `doc_events` covers only `Supply Chain`
(`mycart/hooks.py` → `before_save` → `set_added_on_dates`). **There is no
collision between the two hook tables** — the overlap is not app-to-app, it is
that my handlers sit in front of writes mycart performs.

---

## Who is affected

| Principal | `guard_*` applies? | Also held to the scope rule? |
|---|---|---|
| `Administrator` | **No** — `EXEMPT_USERS` | No |
| Any `System Manager` | **No** — `EXEMPT_ROLES` | No |
| `Hospital Admin` | Yes | **Yes** (`SCOPED_LEVELS`) |
| `Doctor` | Yes | **Yes** (`SCOPED_LEVELS`) |
| `PMO`, `Projects Manager` | Yes — self-link rules only | No |
| `Sales User`, everyone else | Yes — self-link rules only | No |

Constants: [`domain/selflink.py:36-42`](cellos_backend/domain/selflink.py).

Two different rules, often confused:

1. **Self-link** (`profile_link_is_new`, `facility_adds_self_contact`,
   `facility_names_caller`, `facility_moves_caller_hospital`) — applies to
   *everyone* non-exempt, whatever their role.
2. **Scope-bound linking** (`link_is_outside_scope`) — applies *only* to
   `hospital_admin` and `doctor`. PMO and Sales User are deliberately
   unrestricted here, pending your decision.

---

## The 21 mycart write sites these hooks now sit in front of

Found by scanning every `.js`/`.py`/`.html` in mycart for
`frappe.client.{insert,save,submit,set_value,delete}` and
`frappe.model.workflow.apply_workflow` within 12 lines of either DocType name.

### `Hospital Facility` — 6 sites

| File | Line | Call |
|---|---|---|
| `mycart/public/js/hospital-facility.js` | 443 | `frappe.client.save` |
| `mycart/public/js/hospital-facility.js` | 446 | `frappe.client.insert` |
| `mycart/public/js/hospital-facility.js` | 483 | `frappe.client.insert` |
| `mycart/public/js/hospital-facility.js` | 489 | `frappe.client.save` |
| `mycart/public/js/hospital-facility.js` | **492** | `frappe.client.submit` |
| `mycart/public/js/hospital_dashboard.js` | 3181 | `frappe.client.insert` |

### `Healthcare Professional Profile` — 15 sites

| File | Line | Call |
|---|---|---|
| `mycart/public/js/hospital_dashboard.js` | **3275** | `frappe.client.insert` |
| `mycart/public/js/hospital_dashboard.js` | 3317 | `frappe.client.insert` |
| `mycart/public/js/hospital_dashboard.js` | 3428 | `frappe.client.set_value` |
| `mycart/public/js/pmo_dashboard.js` | 1278 | `frappe.client.set_value` |
| `mycart/public/js/pmo_dashboard.js` | 1864 | `frappe.client.insert` |
| `mycart/public/js/sales_dashboard.js` | 1244 | `frappe.client.set_value` |
| `mycart/public/js/sales_dashboard.js` | 1720 | `frappe.client.insert` |
| `mycart/public/js/referral-sales-dashboard.js` | 1034 | `frappe.client.set_value` |
| `mycart/public/js/referral-sales-dashboard.js` | 1450 | `frappe.client.insert` |
| `mycart/public/js/medical-affairs.js` | 1211 | `frappe.client.set_value` |
| `mycart/public/js/medical-affairs.js` | 1620 | `frappe.client.insert` |
| `mycart/public/js/pharmacovigelence-dashboard.js` | 1211 | `frappe.client.set_value` |
| `mycart/public/js/pharmacovigelence-dashboard.js` | 1620 | `frappe.client.insert` |
| `mycart/public/js/coe.js` | 1245 | `frappe.client.set_value` |
| `mycart/public/js/coe.js` | 1649 | `frappe.client.insert` |

Not in the table, but equally affected: **the Frappe desk form** for either
DocType (`/app/hospital-facility`, `/app/healthcare-professional-profile`), and
any Server Script or data import that saves them. The hook does not care which
client sent the request.

---

## Where mycart's behaviour has actually changed

Two flows are refused today that mycart allowed before. Both refusals are the
guard working as designed; I am listing them because they are **behaviour
changes to a running app**, which is your call and not mine.

### 1. Filling in your own contact details on the Hospital Facility page

`mycart/public/js/hospital-facility.js:492` submits the facility. If the
document names the saver's own email in the row titled *"Name of the
Administration Point of Contact"*, `guard_facility` throws
`FACILITY_SUBMIT_SELF` on `before_submit`.

This is the page where a hospital admin would naturally type their own details,
so it is the most likely flow to be hit in practice. The person sees:

> You cannot submit a facility that names your own email as the administration
> point of contact. Ask a System Manager to submit it.

A `System Manager` or `Administrator` doing the same thing is unaffected, which
is how the two existing draft facilities (`09m6os6g3q`, `fat1jf8ell`) were
created in the first place.

### 2. Add Doctor, by a Hospital Admin with no scope of their own

`mycart/public/js/hospital_dashboard.js:3275` inserts a profile with
`user: ''` and `customer` from the dropdown. The empty `user` means this is not
a self-link, so rule 1 passes. But `link_is_outside_scope` refuses a
`hospital_admin` or `doctor` placing anyone at a hospital they do not hold —
and an empty scope holds nothing.

mycart's own dropdown is already filtered to linked hospitals in browser JS, so
a *linked* admin sees no change. An **unlinked** Hospital Admin could add
doctors anywhere before and now cannot add them at all. Given that only two
accounts on this site currently resolve to any scope, that is most Hospital
Admin accounts.

---

## What I have not done

- Not changed `hooks.py`, `guard.py` or `selflink.py`.
- Not narrowed the hooks to requests originating from CellOS. It is possible —
  the handler could check a flag the CellOS services set — but it would mean
  mycart keeps a hole this app exists to close, so it is a product decision.

## Decisions I need from you

1. **Keep the guards site-wide?** They currently protect mycart too, at the
   cost of refusing flow 1 above. Yes / no.
2. **Flow 2** — should an unlinked Hospital Admin be able to add doctors at all?
   Today: no.
3. **PMO and Sales User** are exempt from the scope rule but not the self-link
   rule. Still correct?
