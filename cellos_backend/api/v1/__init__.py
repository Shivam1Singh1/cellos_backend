import functools
import inspect

import frappe
from frappe import _
from frappe.exceptions import RateLimitExceededError


def success(data=None):
	return {"ok": True, "data": {} if data is None else data}


def failure(code, message, status):
	frappe.local.response["http_status_code"] = status
	return {"ok": False, "error": {"code": code, "message": message}}


def endpoint(fn):
	signature = inspect.signature(fn)

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		try:
			signature.bind(*args, **kwargs)
		except TypeError:
			frappe.clear_messages()
			return failure("invalid_request", _("Unexpected parameters."), 400)

		try:
			return success(fn(*args, **kwargs))
		except frappe.AuthenticationError:
			frappe.clear_messages()
			return failure("not_authenticated", _("Authentication required."), 401)
		except frappe.PermissionError:
			frappe.clear_messages()
			return failure("forbidden", _("Not permitted."), 403)
		except RateLimitExceededError:
			frappe.clear_messages()
			return failure("rate_limited", _("Too many requests. Try again later."), 429)
		except frappe.ValidationError as exc:
			frappe.clear_messages()
			# StaleRecord subclasses ValidationError, so it is separated here
			# rather than in its own clause - a sibling `except` would never be
			# reached. A conflict is not a bad request: the input was fine, the
			# record moved underneath it, and the fix is to reload rather than
			# to retype. Matched by name so this module imports no service.
			if type(exc).__name__ == "StaleRecord":
				return failure("conflict", str(exc), 409)
			return failure("invalid_request", str(exc) or _("Invalid request."), 400)
		except Exception:
			frappe.clear_messages()
			frappe.log_error(title="cellos_backend unhandled error")
			return failure("internal_error", _("Something went wrong."), 500)

	return wrapper
