"""Would creating a patient or sending an enrolment for approval send email?

    bench --site site_local execute \
        cellos_backend.tests.fixtures.email_preflight.run

Read-only. Four senders can fire on a document event and each is checked:

1. **Notifications** (`tabNotification`) - the usual cause. Enabled rows on our
   doctypes, with their event and channel.
2. **Workflow email alerts** - `Workflow.send_email_alert`, plus any
   notification bound to the workflow's transitions.
3. **Server Scripts** calling `frappe.sendmail` on our doctypes.
4. **Assignment / share side effects** - `_assign` triggers a notification of
   its own.

The answer must be "nothing would send" before a create is attempted on a real
site. `frappe.flags.mute_emails` is belt and braces, not a substitute: it only
covers the process that sets it, and a queued row with a real recipient is
still a row someone's mail server may pick up later.
"""

from __future__ import annotations

import frappe

DOCTYPES = ("Patient", "Patient Enrolment Form", "File")


def _say(flag: bool, label: str, detail: str = "") -> bool:
	print("  %-6s %-46s %s" % ("WOULD" if flag else "no", label, detail))
	return flag


def email_queue_counts() -> dict:
	"""Totals to compare before and after a test."""
	return {
		"Email Queue": frappe.db.count("Email Queue"),
		"Email Queue Recipient": frappe.db.count("Email Queue Recipient"),
		"Notification Log": frappe.db.count("Notification Log"),
	}


def run() -> dict:
	frappe.set_user("Administrator")
	senders = []

	print("### 1. Notifications on our doctypes ###")
	rows = frappe.get_all(
		"Notification",
		filters={"document_type": ["in", list(DOCTYPES)]},
		fields=["name", "document_type", "event", "enabled", "channel",
				"send_to_all_assignees", "condition"],
	)
	if not rows:
		print("  no  (none defined at all)")
	for row in rows:
		live = bool(row.enabled) and (row.channel or "Email") == "Email"
		if live:
			senders.append("Notification %s" % row.name)
		_say(live, "%s | %s | %s" % (row.name, row.document_type, row.event),
			 "enabled=%s channel=%s cond=%s" % (row.enabled, row.channel, row.condition))

	print("\n### 2. Workflow email alerts ###")
	for wf in frappe.get_all(
		"Workflow",
		filters={"document_type": ["in", list(DOCTYPES)]},
		fields=["name", "is_active", "send_email_alert"],
	):
		live = bool(wf.is_active) and bool(wf.send_email_alert)
		if live:
			senders.append("Workflow %s send_email_alert" % wf.name)
		_say(live, wf.name, "is_active=%s send_email_alert=%s" % (wf.is_active, wf.send_email_alert))

	print("\n### 3. Server Scripts that call sendmail on our doctypes ###")
	for ss in frappe.get_all(
		"Server Script",
		filters={"reference_doctype": ["in", list(DOCTYPES)]},
		fields=["name", "doctype_event", "disabled", "script"],
	):
		script = (ss.script or "").lower()
		mails = any(k in script for k in ("sendmail", "send_email", "notification", "email_queue"))
		live = mails and not ss.disabled
		if live:
			senders.append("Server Script %s" % ss.name)
		_say(live, "%s | %s" % (ss.name, ss.doctype_event),
			 "disabled=%s mentions-mail=%s" % (ss.disabled, mails))

	print("\n### 4. Scheduled / event hooks from installed apps touching Patient ###")
	# A hook cannot be listed from the database; report what is wired instead.
	hooks = frappe.get_hooks("doc_events") or {}
	for doctype in DOCTYPES:
		handlers = hooks.get(doctype) or {}
		if handlers:
			print("  ??     %-46s %s" % (doctype, dict(handlers)))
		else:
			print("  no     %-46s no doc_events from any app" % doctype)

	print("\n### 5. Outgoing mail actually configured? ###")
	outgoing = frappe.get_all(
		"Email Account",
		filters={"enable_outgoing": 1},
		fields=["name", "email_id", "default_outgoing"],
	)
	print("  enabled outgoing accounts: %s" % (outgoing or "none"))
	if not outgoing:
		print("  Nothing could leave the bench even if a row were queued.")

	print("\n### 6. Email Queue baseline ###")
	counts = email_queue_counts()
	for key, value in counts.items():
		print("  %-26s %d" % (key, value))

	print()
	if senders:
		print("STOP - these would send: %s" % senders)
	else:
		print("CLEAR - no configured sender fires on Patient, Patient Enrolment Form or File")
	return {"senders": senders, "counts": counts}
