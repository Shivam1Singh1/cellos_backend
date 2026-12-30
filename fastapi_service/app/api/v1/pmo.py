"""PMO dashboard endpoints.

Forwards to `cellos_backend.api.v1.pmo` with the callers own Frappe session.
Who may use these screens is decided there, by role, not here.
"""

from typing import Any

import httpx
from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from fastapi.responses import Response

from app.api.deps import ClientIpDep, CsrfGuard, FrappeClientDep, SessionIdDep, SettingsDep
from app.core.exceptions import (
	ApiError,
	Forbidden,
	NotAuthenticated,
	NotFound,
	UpstreamUnavailable,
	ok,
)

router = APIRouter(prefix="/pmo", tags=["pmo"])


def _require_session(sid: str | None) -> str:
	if not sid:
		raise NotAuthenticated()
	return sid


@router.get("/portfolio")
async def portfolio(client: FrappeClientDep, sid: SessionIdDep, ip: ClientIpDep) -> dict:
	"""Hospital portfolio grid plus the two header figures."""
	data = await client.dashboard(
		"portfolio", _require_session(sid), client_ip=ip, module="pmo"
	)
	return ok(data)


@router.get("/hospital-search")
async def hospital_search(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	patient_id: str | None = Query(None, max_length=140),
	doctor: str | None = Query(None, max_length=140),
) -> dict:
	"""Hospital ids matching a patient id and/or a doctor name.

	Bounded here as well as upstream, so an over-long term is refused with a
	422 before any call is made. Only the terms that were given are forwarded,
	which keeps the upstream signature check meaningful.
	"""
	params = {k: v for k, v in (("patient_id", patient_id), ("doctor", doctor)) if v}
	data = await client.dashboard(
		"hospital_search", _require_session(sid), params=params, client_ip=ip, module="pmo"
	)
	return ok(data)


@router.get("/hospitals/{hospital_id}/detail")
async def hospital_detail(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Facility tags and gap summary for one hospital."""
	data = await client.dashboard(
		"hospital_detail", _require_session(sid),
		params={"hospital": hospital_id}, client_ip=ip, module="pmo",
	)
	return ok(data)


@router.get("/hospitals/{hospital_id}/doctors")
async def hospital_doctors(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Doctors at one hospital, counts only."""
	data = await client.dashboard(
		"doctors", _require_session(sid),
		params={"hospital": hospital_id}, client_ip=ip, module="pmo",
	)
	return ok(data)


#: Frappe's own PDF route. Never handed to the browser - this service calls it
#: with the caller's session and returns the bytes, so there is no URL a client
#: could keep, share, or replay outside an authorised session.
PRINT_PDF_PATH = "/api/method/frappe.utils.print_format.download_pdf"
ACCREDITATION_FORMAT = "Accreditation letter"


@router.get("/hospitals/{hospital_id}/accreditation-letter")
async def accreditation_letter(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	settings: SettingsDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> Response:
	"""The accreditation letter as a PDF, streamed through this service.

	Two gates before a byte is rendered: the upstream method refuses anyone who
	is not PMO or System Manager, and it also refuses a hospital with no
	accreditation recorded. Only then is the print engine asked for the file.

	Deliberately not a redirect. Handing back Frappe's `download_pdf` URL would
	put a working document link in the browser's history and in any shared
	screenshot; proxying keeps the document behind this session.
	"""
	session = _require_session(sid)

	meta = await client.dashboard(
		"accreditation_letter_meta", session,
		params={"hospital": hospital_id}, client_ip=ip, module="pmo",
	)
	if not meta.get("available"):
		# Not a refusal: this caller may ask, there is simply no letter to give.
		raise NotFound(
			"No accreditation letter is recorded for %s. An accrediting body must be "
			"set on its Hospital Facility first." % (meta.get("name") or "this hospital")
		)

	params = {
		"doctype": "Customer",
		"name": hospital_id,
		"format": ACCREDITATION_FORMAT,
		"no_letterhead": "0",
		"_lang": "en",
	}
	try:
		async with client._client(session, client_ip=ip) as http:
			upstream = await http.get(PRINT_PDF_PATH, params=params)
	except httpx.HTTPError as exc:
		raise UpstreamUnavailable() from exc

	if upstream.status_code == 401:
		raise NotAuthenticated()
	if upstream.status_code == 403:
		raise Forbidden()
	if upstream.status_code != 200:
		raise ApiError("The accreditation letter could not be produced.")

	filename = meta.get("filename") or "Accreditation_Letter.pdf"
	return Response(
		content=upstream.content,
		media_type="application/pdf",
		headers={
			"Content-Disposition": 'inline; filename="%s"' % filename,
			# The document is per-session; a shared cache must not keep it.
			"Cache-Control": "no-store, private",
		},
	)


# --- writes -----------------------------------------------------------------
#
# Every route below carries CsrfGuard. The reads above do not need it; a write
# driven from another origin does, and the double-submit cookie is what stops
# one. Field validation and the stale check both happen upstream, in Frappe,
# so this layer stays a relay.


class HospitalEdit(BaseModel):
	model_config = ConfigDict(extra="forbid")

	#: Free-form by design: the allow-list lives upstream, in domain.pmo, so
	#: there is one place that decides what may be written. A field outside it
	#: comes back as 400 naming the field, which is more useful than a schema
	#: error that names nothing.
	values: dict[str, Any] = Field(default_factory=dict)
	#: The version the form was built from. Absent is refused upstream.
	modified: str | None = None


class AddressCreate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	values: dict[str, Any] = Field(default_factory=dict)
	#: One id per form submission. A create has no `modified` to collide on,
	#: so this is what stops a double click making two records.
	request_id: str | None = Field(default=None, max_length=64)


class DoctorCreate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	values: dict[str, Any] = Field(default_factory=dict)
	#: Set once the server has named an existing doctor with the same name.
	confirm_duplicate: bool = False
	request_id: str | None = Field(default=None, max_length=64)


class AddressEdit(BaseModel):
	model_config = ConfigDict(extra="forbid")

	values: dict[str, Any] = Field(default_factory=dict)
	modified: str | None = None
	#: Set once the person has seen the "also linked to..." warning.
	confirm_shared: bool = False


@router.get("/hospitals/{hospital_id}/edit")
async def hospital_for_edit(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Form values plus a `modified` stamp per record."""
	data = await client.dashboard(
		"hospital_for_edit", _require_session(sid),
		params={"hospital": hospital_id}, client_ip=ip, module="pmo",
	)
	return ok(data)


@router.post("/hospitals/{hospital_id}", dependencies=[CsrfGuard])
async def update_hospital(
	payload: HospitalEdit,
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Write the hospital basic-info form."""
	data = await client.dashboard_post(
		"update_hospital", _require_session(sid),
		payload={"hospital": hospital_id, "values": payload.values,
				 "modified": payload.modified},
		client_ip=ip, module="pmo",
	)
	return ok(data)


@router.post("/hospitals/{hospital_id}/addresses", dependencies=[CsrfGuard])
async def create_hospital_address(
	payload: AddressCreate,
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Add an address to a hospital."""
	data = await client.dashboard_post(
		"create_hospital_address", _require_session(sid),
		payload={"hospital": hospital_id, "values": payload.values,
				 "request_id": payload.request_id},
		client_ip=ip, module="pmo",
	)
	return ok(data)


@router.post("/hospitals/{hospital_id}/addresses/{address_id}", dependencies=[CsrfGuard])
async def update_hospital_address(
	payload: AddressEdit,
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
	address_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Edit an address that belongs to a hospital."""
	data = await client.dashboard_post(
		"update_hospital_address", _require_session(sid),
		payload={"hospital": hospital_id, "address": address_id,
				 "values": payload.values, "modified": payload.modified,
				 "confirm_shared": 1 if payload.confirm_shared else 0},
		client_ip=ip, module="pmo",
	)
	return ok(data)


@router.post("/hospitals/{hospital_id}/doctors", dependencies=[CsrfGuard])
async def create_doctor(
	payload: DoctorCreate,
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1, max_length=140),
) -> dict:
	"""Add a doctor to a hospital, as a draft.

	The hospital comes from the path and is verified upstream; `user` is not
	in the allow-list and arrives as a 400 naming the field.
	"""
	data = await client.dashboard_post(
		"create_doctor", _require_session(sid),
		payload={
			"hospital": hospital_id,
			"values": payload.values,
			"confirm_duplicate": 1 if payload.confirm_duplicate else 0,
			"request_id": payload.request_id,
		},
		client_ip=ip, module="pmo",
	)
	return ok(data)
