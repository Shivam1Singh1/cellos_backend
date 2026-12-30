"""Dashboard read endpoints.

Each one forwards to the matching whitelisted method in
`cellos_backend.api.v1.dashboard`, carrying the callers own Frappe session
cookie. Scope is decided in Frappe, not here: this layer validates paging,
requires a session, and passes the answer straight back.

401 and 403 are distinct on purpose. 401 means the session has gone and the
frontend should sign in again; 403 means the hospital or doctor is outside the
callers scope and signing in again will not help.
"""

from fastapi import APIRouter, Path, Query

from app.api.deps import ClientIpDep, CsrfGuard, FrappeClientDep, SessionIdDep
from app.core.exceptions import NotAuthenticated, ok
from app.schemas.hospital import NewHospital

router = APIRouter(tags=["dashboard"])

MAX_PAGE_SIZE = 100


def _require_session(sid: str | None) -> str:
	if not sid:
		raise NotAuthenticated()
	return sid


@router.get("/hospitals")
async def hospitals(client: FrappeClientDep, sid: SessionIdDep, ip: ClientIpDep) -> dict:
	"""Hospitals the signed-in user may see."""
	data = await client.dashboard("hospitals", _require_session(sid), client_ip=ip)
	return ok(data)


@router.get("/hospitals/metrics")
async def all_hospital_metrics(client: FrappeClientDep, sid: SessionIdDep, ip: ClientIpDep) -> dict:
	"""Figures across every hospital in the caller's scope.

	Declared above the `{hospital_id}` routes on purpose: FastAPI matches in
	declaration order, so a literal "metrics" would otherwise be captured as a
	hospital id and the request would 403 against a hospital called "metrics".
	"""
	data = await client.dashboard("hospital_metrics", _require_session(sid), client_ip=ip)
	return ok(data)


@router.get("/hospitals/doctors")
async def all_hospital_doctors(client: FrappeClientDep, sid: SessionIdDep, ip: ClientIpDep) -> dict:
	"""Doctors across every hospital in the caller's scope."""
	data = await client.dashboard("doctors", _require_session(sid), client_ip=ip)
	return ok(data)


@router.get("/hospitals/kanban")
async def all_hospital_kanban(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	column_limit: int = Query(10, ge=1, le=100),
) -> dict:
	"""The board across every hospital in the caller's scope."""
	data = await client.dashboard(
		"kanban",
		_require_session(sid),
		params={"column_limit": column_limit},
		client_ip=ip,
	)
	return ok(data)


@router.get("/hospitals/{hospital_id}/metrics")
async def hospital_metrics(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1),
) -> dict:
	"""Patient, leukapheresis and infusion counts for one hospital."""
	data = await client.dashboard(
		"hospital_metrics",
		_require_session(sid),
		params={"hospital": hospital_id},
		client_ip=ip,
	)
	return ok(data)


@router.get("/hospitals/{hospital_id}/doctors")
async def hospital_doctors(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1),
) -> dict:
	"""Doctors at one hospital, with their counts already attributed."""
	data = await client.dashboard(
		"doctors",
		_require_session(sid),
		params={"hospital": hospital_id},
		client_ip=ip,
	)
	return ok(data)


@router.get("/doctors/{doctor_id}/patients")
async def doctor_patients(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	doctor_id: str = Path(min_length=1),
	# Bounded here as well as in Frappe. FastAPI rejects an out-of-range value
	# with a 422 before any call is made, which keeps a typo in the query
	# string from reaching the bench at all.
	page: int = Query(1, ge=1),
	page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
) -> dict:
	"""One page of a doctor patients, pipeline resolved server-side."""
	data = await client.dashboard(
		"patients",
		_require_session(sid),
		params={"doctor": doctor_id, "page": page, "page_size": page_size},
		client_ip=ip,
	)
	return ok(data)


@router.post("/hospitals", dependencies=[CsrfGuard])
async def create_hospital(
	payload: NewHospital,
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
) -> dict:
	"""Create a hospital.

	The only write in this router, so it carries the CSRF guard the reads do
	not need. Whether the caller may actually create a Customer is Frappe
	permission, answered upstream: Hospital Admin has read only and gets a 403.
	"""
	data = await client.dashboard_post(
		"create_hospital",
		_require_session(sid),
		payload=payload.model_dump(exclude_none=True),
		client_ip=ip,
	)
	return ok(data)


@router.get("/hospitals/{hospital_id}/kanban")
async def hospital_kanban(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	hospital_id: str = Path(min_length=1),
	# Bounded here as well as in Frappe, so an out-of-range value is a 422
	# before any call is made.
	column_limit: int = Query(10, ge=1, le=100),
) -> dict:
	"""Patients at one hospital, placed in pipeline columns. Read-only."""
	data = await client.dashboard(
		"kanban",
		_require_session(sid),
		params={"hospital": hospital_id, "column_limit": column_limit},
		client_ip=ip,
	)
	return ok(data)


@router.get("/patients/{patient_id}/journey")
async def patient_journey(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	patient_id: str = Path(min_length=1),
) -> dict:
	"""One patient's path through the pipeline, with dates. Read-only.

	The id is forwarded as-is and resolved upstream against the caller's own
	hospitals, so a patient at another hospital is refused there rather than
	being filtered out here.
	"""
	data = await client.dashboard(
		"journey",
		_require_session(sid),
		params={"patient": patient_id},
		client_ip=ip,
	)
	return ok(data)


@router.get("/patients/{patient_id}/follow-ups")
async def patient_follow_ups(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	patient_id: str = Path(min_length=1),
	page: int = Query(1, ge=1),
	page_size: int = Query(20, ge=1, le=100),
) -> dict:
	"""Follow-ups for one patient. Read-only."""
	data = await client.dashboard(
		"follow_ups",
		_require_session(sid),
		params={"patient": patient_id, "page": page, "page_size": page_size},
		client_ip=ip,
	)
	return ok(data)


@router.get("/follow-ups/{name}")
async def follow_up_detail(
	client: FrappeClientDep,
	sid: SessionIdDep,
	ip: ClientIpDep,
	name: str = Path(min_length=1),
) -> dict:
	"""One follow-up. The id decides the patient, and the patient the scope."""
	data = await client.dashboard(
		"follow_up",
		_require_session(sid),
		params={"name": name},
		client_ip=ip,
	)
	return ok(data)
