"""Where a patient has reached. One resolver, shared.

Pure Python: no frappe, no database, no request. Callers hand over evidence
already read from the database and get back a stage.

This replaces a lookup keyed on a field that does not exist. The previous
version mapped manufacturing statuses said to live on `CarT Manufacturing`;
that doctype has no `status` column at all, and the eight strings it matched
are not valid options of `Patient.status` either. Every patient therefore fell
to the default, and the old board put all of them in one column.

The rule now is **evidence, not a status field**: a stage counts as reached
when a record proving it exists. The current stage is the furthest reached.
That is deliberately hard to get wrong, because it does not depend on anybody
keeping a status field in step with reality.

Two outcomes are explicit rather than hidden:

* `NOT_STARTED` - no evidence of anything. Not the same as leukapheresis.
* `UNMAPPED` - a workflow state nobody has taught this module about. Shown in
  its own column so a new state is visible the day it appears, instead of
  being quietly absorbed into whatever stage happens to be nearest.

`STAGE_NOT_AVAILABLE` is a third, different answer: the caller may not read a
source, so the stage cannot be computed. It is never reported as an earlier
stage, because "we cannot see" and "they have not got there" are not the same
claim about a patient.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

# --- the eight columns, in pipeline order ----------------------------------

LEUKAPHERESIS = "leukapheresis"
LSM_RECEIVED = "lsm_received"
MANUFACTURING = "cart_manufacture"
QC = "qc"
QA = "qa"
READY_DISPATCH = "ready_dispatch"
INFUSION = "infusion"
FOLLOW_UP = "follow_up"

#: Declaration order is pipeline order, and also render order.
STAGES: tuple[str, ...] = (
	LEUKAPHERESIS,
	LSM_RECEIVED,
	MANUFACTURING,
	QC,
	QA,
	READY_DISPATCH,
	INFUSION,
	FOLLOW_UP,
)

#: Shown alongside the eight. Neither is a pipeline stage.
NOT_STARTED = "not_started"
UNMAPPED = "unmapped"
STAGE_NOT_AVAILABLE = "not_available"

#: Every column the board can draw, in order.
COLUMNS: tuple[str, ...] = (NOT_STARTED, *STAGES, UNMAPPED, STAGE_NOT_AVAILABLE)

LABELS: dict[str, str] = {
	NOT_STARTED: "Not started",
	LEUKAPHERESIS: "Leukapheresis",
	LSM_RECEIVED: "LSM Received",
	MANUFACTURING: "Manufacturing",
	QC: "QC",
	QA: "QA",
	READY_DISPATCH: "Ready For Dispatch",
	INFUSION: "Infusion",
	FOLLOW_UP: "Follow Up",
	UNMAPPED: "Unmapped",
	STAGE_NOT_AVAILABLE: "Stage not available",
}

_ORDER = {stage: index for index, stage in enumerate(STAGES)}


# --- workflow states --------------------------------------------------------

#: `CarT Manufacturing.workflow_state` -> the stage it proves.
#:
#: Read off the live "CarT workflow" on site_local, not invented. Only the
#: three that advance past Manufacturing are listed; everything else leaves
#: the patient at Manufacturing, which the existence of the record already
#: proved.
WORKFLOW_STAGE: dict[str, str] = {
	"Send to QC": QC,
	"Send to QA": QA,
	# QA Head review is part of QA, not a step back to Manufacturing.
	#
	# The live workflow neither confirms nor denies this: "Send to QA Head" is
	# an orphan state with no incoming transition, so no batch can reach it by
	# following the workflow, and none has. The only evidence is the edit
	# permissions, which run QC lead -> QA Team -> QA Head, i.e. QA Head sits
	# after QA rather than before it. Mapped to QA on that basis.
	"Send to QA Head": QA,
	"Ready To Dispatch": READY_DISPATCH,
}

#: States that exist on the workflow but prove no progress beyond the batch
#: itself. Listed explicitly so they are not mistaken for drift and reported
#: as Unmapped.
#:
#: The two rejections are here for a reason rather than by omission: a batch
#: sent back by QC or QA has not reached QC or QA as an achievement, and
#: counting it as progress would overstate where a patient is.
KNOWN_NO_PROGRESS: frozenset[str] = frozenset(
	{
		"Draft",
		"Send to Manufacturing",
		"Send Back for change",
		"Rejected By QC Lead",
		"Rejected By QA Head",
	}
)

#: States that mean a batch was turned back.
REJECTED: frozenset[str] = frozenset({"Rejected By QC Lead", "Rejected By QA Head"})

#: Sent back for change: not a rejection, but not progress either.
RETURNED: frozenset[str] = frozenset({"Send Back for change"})

# --- card flags -------------------------------------------------------------
#
# Flags annotate a card without moving it. A rejected batch still sits where it
# got to - hiding that it was turned back would be worse than showing it in a
# column it has genuinely reached - so the column is the stage and the flag is
# the caveat.

FLAG_REJECTED = "rejected"
FLAG_RETURNED = "returned"
FLAG_MISSING_EARLIER = "missing_earlier"

FLAG_LABELS: dict[str, str] = {
	FLAG_REJECTED: "Rejected",
	FLAG_RETURNED: "Returned",
	FLAG_MISSING_EARLIER: "Missing earlier record",
}


def is_known_state(state: str | None) -> bool:
	"""Whether this module has been taught what a workflow state means."""
	if state is None or not str(state).strip():
		# Blank is known: a batch that has not entered the workflow yet.
		return True
	value = str(state).strip()
	return value in WORKFLOW_STAGE or value in KNOWN_NO_PROGRESS


def stage_for_workflow_state(state: str | None) -> str | None:
	"""The stage a workflow state proves, or None if it proves nothing extra."""
	if state is None:
		return None
	return WORKFLOW_STAGE.get(str(state).strip())


# --- evidence ---------------------------------------------------------------


@dataclass(frozen=True)
class Evidence:
	"""What is known about one patient, already read and filtered by the repo.

	Each flag means "a record proving this exists, is not cancelled, and is
	within this caller's scope". Deciding that is the repo's job; weighing it
	is this module's.
	"""

	#: Supply Chain carries a leukapheresis_date that has actually passed.
	leukapheresis: bool = False
	#: An In - Bound record exists.
	inbound: bool = False
	#: A CarT Manufacturing record exists.
	manufacturing: bool = False
	#: workflow_state of the batch chosen by the repo, if any.
	workflow_state: str | None = None
	#: An Infusion and Post-Infusion Monitoring record exists. Never an
	#: infusion_intimation, which is a plan rather than an event.
	infusion: bool = False
	#: A Follow Up record exists.
	follow_up: bool = False
	#: Sources the caller may not read, by doctype name.
	unreadable: frozenset[str] = field(default_factory=frozenset)


#: Which source proves which stage, for the readability check below.
SOURCE_FOR_STAGE: dict[str, str] = {
	LEUKAPHERESIS: "Supply Chain",
	LSM_RECEIVED: "In - Bound",
	MANUFACTURING: "CarT Manufacturing",
	QC: "CarT Manufacturing",
	QA: "CarT Manufacturing",
	READY_DISPATCH: "CarT Manufacturing",
	INFUSION: "Infusion and Post-Infusion Monitoring",
	FOLLOW_UP: "Follow Up",
}


def reached(evidence: Evidence) -> list[str]:
	"""Every stage the evidence proves, in pipeline order."""
	out: list[str] = []
	if evidence.leukapheresis:
		out.append(LEUKAPHERESIS)
	if evidence.inbound:
		out.append(LSM_RECEIVED)
	if evidence.manufacturing:
		out.append(MANUFACTURING)
		extra = stage_for_workflow_state(evidence.workflow_state)
		if extra:
			# The workflow is a chain - Draft, QC, QA, Ready To Dispatch - so a
			# batch at one state has passed every state before it. Filling them
			# in is what stops a finished batch being flagged as missing the QC
			# and QA records it demonstrably went through.
			for stage in STAGES[_ORDER[MANUFACTURING] + 1 : _ORDER[extra] + 1]:
				out.append(stage)
	if evidence.infusion:
		out.append(INFUSION)
	if evidence.follow_up:
		out.append(FOLLOW_UP)
	return out


def resolve(evidence: Evidence) -> str:
	"""The column this patient belongs in.

	Furthest reached wins, so a patient with a Follow Up record is at Follow Up
	even if an earlier record is missing - records go astray, and the later one
	is the stronger claim.
	"""
	# Drift first: a state nobody has mapped must be visible, not absorbed.
	if evidence.manufacturing and not is_known_state(evidence.workflow_state):
		return UNMAPPED

	stages = reached(evidence)

	if not stages:
		# Nothing proved. Before calling it "not started", check whether that
		# is actually knowable - an unreadable source is not an absence.
		if _blocked_below(evidence, INFUSION):
			return STAGE_NOT_AVAILABLE
		return NOT_STARTED

	furthest = max(stages, key=lambda s: _ORDER[s])

	# A readable late stage settles it: nothing hidden could be further on.
	if _ORDER[furthest] >= _ORDER[INFUSION]:
		return furthest

	# Otherwise an unreadable source between here and the end means the real
	# stage could be further than what we can see. Say so rather than guess low.
	if _blocked_above(evidence, furthest):
		return STAGE_NOT_AVAILABLE

	return furthest


def _blocked_above(evidence: Evidence, furthest: str) -> bool:
	"""Is any source for a *later* stage unreadable?"""
	cutoff = _ORDER[furthest]
	for stage in STAGES:
		if _ORDER[stage] <= cutoff:
			continue
		if SOURCE_FOR_STAGE[stage] in evidence.unreadable:
			return True
	return False


def _blocked_below(evidence: Evidence, limit: str) -> bool:
	"""Is any source up to `limit` unreadable?"""
	cutoff = _ORDER[limit]
	for stage in STAGES:
		if _ORDER[stage] > cutoff:
			continue
		if SOURCE_FOR_STAGE[stage] in evidence.unreadable:
			return True
	return False


def tally(stages: Iterable[str]) -> dict[str, int]:
	"""Count per column, every column present even at zero.

	A board that silently omits an empty column makes a missing stage look
	like a rendering choice rather than a fact.
	"""
	counts = {column: 0 for column in COLUMNS}
	for stage in stages:
		counts[stage] = counts.get(stage, 0) + 1
	return counts


def flags(evidence: Evidence, stage: str) -> list[str]:
	"""Caveats to show on the card, without moving it out of its column.

	`missing_earlier` is the one worth explaining. A patient in Follow Up with
	no infusion on file has reached Follow Up - the later record is the
	stronger claim - but something earlier was never recorded. Two patients at
	BAN-UAT-01 are in exactly that position. Flagging it keeps the board honest
	without inventing or amending any data.
	"""
	out: list[str] = []

	state = (evidence.workflow_state or "").strip()
	if state in REJECTED:
		out.append(FLAG_REJECTED)
	elif state in RETURNED:
		out.append(FLAG_RETURNED)

	if stage in _ORDER and _missing_before(evidence, stage):
		out.append(FLAG_MISSING_EARLIER)

	return out


def _missing_before(evidence: Evidence, stage: str) -> bool:
	"""Is any stage earlier than `stage` unproved, though its source is readable?

	An unreadable source is not a gap in the record, so it never raises this.
	"""
	proved = set(reached(evidence))
	cutoff = _ORDER[stage]
	for earlier in STAGES:
		if _ORDER[earlier] >= cutoff:
			continue
		if SOURCE_FOR_STAGE[earlier] in evidence.unreadable:
			continue
		if earlier not in proved:
			return True
	return False
