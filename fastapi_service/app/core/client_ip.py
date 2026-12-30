"""Work out who is actually calling.

Only consulted for rate-limit keys and for the X-Forwarded-For this service
passes to Frappe. A client can spoof the header, so this trusts it only when
the connecting peer is a configured proxy; otherwise it uses the socket address.
"""

from __future__ import annotations

from fastapi import Request

FALLBACK_IP = "0.0.0.0"


def client_ip(request: Request, trusted_proxies: set[str]) -> str:
	peer = request.client.host if request.client else None

	if peer and peer in trusted_proxies:
		forwarded = request.headers.get("x-forwarded-for")
		if forwarded:
			first = forwarded.split(",", 1)[0].strip()
			if first:
				return first

	return peer or FALLBACK_IP
