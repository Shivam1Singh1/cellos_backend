"""One patient's journey through the pipeline. Read-only.

The stage itself is `domain.stages` and nothing else - the same module the
kanban uses - so the two screens cannot disagree about where a patient is.
This layer adds only *when* each stage was reached and *which record* says so.

The old modal decided the stage from `patient.status`, a field whose options do
not include six of the eight values it tested for, so every patient drew the
same picture. It also read the infusion date from `Supply Chain
.infusion_intimation`, which is a plan rather than an event.
"""

from __future__ import annotations

from cellos_backend.domain import stages as stage_rules
from cellos_backend.repo import journey as journey_repo
from cellos_backend.repo import kanban as kanban_repo
from cellos_backend.services.scope import assert_patient, current_scope


def _date_of(record: dict | None, *fields: str) -> str | None:
	"""First present date on a record, as a string. None when absent."""
	if not record:
		return None
	for field in fields:
		value = record.get(field)
		if value:
			return str(value)
	return None


def journey(patient: str) -> dict:
	"""Every stage, whether it was reached, when, and on what evidence."""
	scope = current_scope()
	# Refuses before a single clinical field is read, and refuses a patient at
	# another hospital the same way it refuses one that does not exist.
	assert_patient(scope, patient)

	header = journey_repo.patient_header(patient)
	unreadable = kanban_repo.unreadable_sources()

	leuk = journey_repo.leukapheresis(patient) if "Supply Chain" not in unreadable else None
	inb = journey_repo.inbound(patient) if "In - Bound" not in unreadable else None
	batch = journey_repo.manufacturing(patient) if "CarT Manufacturing" not in unreadable else None
	inf = (
		journey_repo.infusion(patient)
		if "Infusion and Post-Infusion Monitoring" not in unreadable
		else None
	)
	fup = journey_repo.follow_up(patient) if "Follow Up" not in unreadable else None

	evidence = stage_rules.Evidence(
		leukapheresis=bool(leuk),
		inbound=bool(inb),
		manufacturing=bool(batch),
		workflow_state=(batch or {}).get("workflow_state"),
		infusion=bool(inf),
		follow_up=bool(fup),
		unreadable=unreadable,
	)

	current = stage_rules.resolve(evidence)
	reached = set(stage_rules.reached(evidence))

	# The workflow records one timestamp for the batch, so QC, QA and Ready
	# share it. Said plainly in `source` rather than implied by repetition.
	batch_modified = _date_of(batch, "modified")

	DATES: dict[str, tuple[str | None, str | None, str]] = {
		stage_rules.LEUKAPHERESIS: (
			_date_of(leuk, "leukapheresis_date"),
			(leuk or {}).get("name"),
			"Supply Chain",
		),
		stage_rules.LSM_RECEIVED: (
			_date_of(inb, "creation"),
			(inb or {}).get("name"),
			"In - Bound",
		),
		stage_rules.MANUFACTURING: (
			_date_of(batch, "creation"),
			(batch or {}).get("name"),
			"CarT Manufacturing",
		),
		stage_rules.QC: (batch_modified, (batch or {}).get("name"), "CarT Manufacturing"),
		stage_rules.QA: (batch_modified, (batch or {}).get("name"), "CarT Manufacturing"),
		stage_rules.READY_DISPATCH: (
			batch_modified,
			(batch or {}).get("name"),
			"CarT Manufacturing",
		),
		stage_rules.INFUSION: (
			_date_of(inf, "creation"),
			(inf or {}).get("name"),
			"Infusion and Post-Infusion Monitoring",
		),
		stage_rules.FOLLOW_UP: (
			_date_of(fup, "creation"),
			(fup or {}).get("name"),
			"Follow Up",
		),
	}

	# Furthest stage actually proved, so an unproved stage behind it can be
	# told apart from one simply not started yet.
	order = {stage: i for i, stage in enumerate(stage_rules.STAGES)}
	furthest = max((order[s] for s in reached), default=-1)

	steps = []
	missing: list[str] = []
	for stage in stage_rules.STAGES:
		date, record, source = DATES[stage]
		is_reached = stage in reached
		# Past this point but nothing on file. Not "not yet" - the patient has
		# demonstrably moved beyond it - and not "done" either, because no
		# record says it happened.
		is_gap = (
			not is_reached
			and order[stage] < furthest
			and source not in unreadable
		)
		if is_gap:
			missing.append(stage_rules.LABELS[stage])
		steps.append(
			{
				"key": stage,
				"label": stage_rules.LABELS[stage],
				"reached": is_reached,
				"gap": is_gap,
				"current": stage == current,
				# A date is only reported for a stage actually reached. The
				# batch timestamp exists whatever state it is in, and printing
				# it against QA for a batch still at QC would invent a fact.
				"date": date if is_reached else None,
				"source": source,
				"record": record if is_reached else None,
				# Named so the screen can say why a stage is blank rather than
				# leaving the reader to assume it never happened.
				"unavailable": source in unreadable,
			}
		)

	return {
		"patient": header or {"name": patient, "patient_name": None, "sex": None},
		# Named, so the screen can say WHICH step has nothing on file rather
		# than only that something does.
		"missing_stages": missing,
		"current_stage": current,
		"current_label": stage_rules.LABELS[current],
		"flags": stage_rules.flags(evidence, current),
		"flag_labels": {f: stage_rules.FLAG_LABELS[f] for f in stage_rules.flags(evidence, current)},
		"workflow_state": (batch or {}).get("workflow_state"),
		"follow_up_count": journey_repo.follow_up_count(patient)
		if "Follow Up" not in unreadable
		else 0,
		"unreadable_sources": sorted(unreadable),
		"steps": steps,
	}
