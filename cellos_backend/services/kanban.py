"""The hospital kanban board. Read-only.

Scope is resolved exactly as the doctor list resolves it: `current_scope()`
then `assert_hospital()`, before any patient is read. A hospital id from the
browser is never trusted.

The board is capped per column and reports the true total alongside, so a
column reading "showing 10 of 34" is honest about what has been withheld. The
old page fetched with `limit: 1000` and rendered the lot.
"""

from __future__ import annotations

from cellos_backend.domain import stages as stage_rules
from cellos_backend.repo import kanban as kanban_repo
from cellos_backend.repo import patients as patients_repo
from cellos_backend.services.scope import (
	assert_hospital,
	clean_optional_id,
	current_scope,
	visible_hospital_names,
)

#: Cards per column before "load more". Small enough that a busy column does
#: not become a wall; the header always names the real total.
DEFAULT_COLUMN_LIMIT = 10
MAX_COLUMN_LIMIT = 100


def _clamp(limit: object) -> int:
	"""A usable cards-per-column figure, whatever arrived.

	Absent means "use the default"; a number means that number, bounded.
	The two are kept apart deliberately - `limit or DEFAULT` would turn an
	explicit 0 into 10, which is a surprising answer to give somebody who
	asked for none.
	"""
	if limit is None or limit == "":
		return DEFAULT_COLUMN_LIMIT
	try:
		value = int(limit)
	except (TypeError, ValueError):
		return DEFAULT_COLUMN_LIMIT
	return max(1, min(value, MAX_COLUMN_LIMIT))


def board(hospital: str | None = None, column_limit: object = DEFAULT_COLUMN_LIMIT) -> dict:
	"""Every patient at one hospital, placed in a column.

	Six bulk reads whatever the cohort size: the patient list, then one per
	source. Nothing is queried per patient.

	Omitting the hospital asks for every hospital in scope. Sending a blank one
	is refused rather than silently taking that path - see `domain.ids`.
	"""
	scope = current_scope()
	hospital = clean_optional_id(hospital, "hospital")

	if hospital is not None:
		assert_hospital(scope, hospital)
		hospitals = None
	else:
		# Everything in scope, which for a restricted caller is their own.
		hospitals = visible_hospital_names(scope)

	limit = _clamp(column_limit)

	rows = patients_repo.list_patients_page(
		hospital=hospital or None,
		doctor=None,
		limit_start=0,
		page_length=0,  # every patient in view; the cap is per column
		hospitals=hospitals,
	)
	patient_ids = [row["name"] for row in rows]

	unreadable = kanban_repo.unreadable_sources()

	leuk = kanban_repo.leukapheresis_done(patient_ids) if "Supply Chain" not in unreadable else set()
	inbound = kanban_repo.inbound_done(patient_ids) if "In - Bound" not in unreadable else set()
	batches = kanban_repo.latest_batch(patient_ids) if "CarT Manufacturing" not in unreadable else {}
	infusion = (
		kanban_repo.infusion_done(patient_ids)
		if "Infusion and Post-Infusion Monitoring" not in unreadable
		else set()
	)
	follow_up = kanban_repo.follow_up_done(patient_ids) if "Follow Up" not in unreadable else set()

	placed: dict[str, list[dict]] = {column: [] for column in stage_rules.COLUMNS}

	for row in rows:
		pid = row["name"]
		batch = batches.get(pid)
		evidence = stage_rules.Evidence(
			leukapheresis=pid in leuk,
			inbound=pid in inbound,
			manufacturing=batch is not None,
			workflow_state=(batch or {}).get("workflow_state"),
			infusion=pid in infusion,
			follow_up=pid in follow_up,
			unreadable=unreadable,
		)
		column = stage_rules.resolve(evidence)
		placed[column].append(
			{
				"name": pid,
				"patient_name": row.get("patient_name"),
				"sex": row.get("sex"),
				"batch": (batch or {}).get("name"),
				"workflow_state": (batch or {}).get("workflow_state"),
				# Caveats that annotate the card without moving it.
				"flags": stage_rules.flags(evidence, column),
			}
		)

	columns = [
		{
			"key": key,
			"label": stage_rules.LABELS[key],
			# The real figure, not len(items): the header must not shrink to
			# the page size, which is the whole point of capping.
			"total": len(placed[key]),
			"items": placed[key][:limit],
			"has_more": len(placed[key]) > limit,
		}
		for key in stage_rules.COLUMNS
	]

	return {
		"hospital": hospital or None,
		"total": len(patient_ids),
		"column_limit": limit,
		# Patients on no hospital at all. Only an unrestricted caller is told,
		# because the figure spans every hospital and would otherwise leak the
		# size of the estate to an account scoped to one site. Absent, not
		# zero, for everyone else - zero would be a claim.
		**(
			{"unassigned": patients_repo.count_unassigned()}
			if not scope.is_restricted
			else {}
		),
		# Named so the screen can say which stages it could not determine,
		# instead of leaving a column of "Stage not available" unexplained.
		"unreadable_sources": sorted(unreadable),
		"columns": columns,
	}
