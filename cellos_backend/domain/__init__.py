"""CellOS domain rules.

Pure Python. Nothing in this package imports frappe or FastAPI, opens a
database connection, or reads configuration, so the business rules can be
exercised in isolation and reused behind any transport.
"""

from __future__ import annotations

from cellos_backend.domain.access import (
	ACCESS_ALL,
	PMO_ROLES,
	UNRESTRICTED_ROLES,
	ACCESS_DOCTOR,
	ACCESS_HOSPITAL_ADMIN,
	ACCESS_NONE,
	is_pmo,
	resolve_access,
)
from cellos_backend.domain.forms import BY_DOCTYPE, FORMS, Form
from cellos_backend.domain.hub import (
	CARDS,
	CATEGORIES,
	ROLE_ROUTES,
	ROUTES,
	Card,
	Category,
	cards_for,
	group_by_category,
	is_unrestricted,
	routes_for_roles,
)
from cellos_backend.domain.pipeline import (
	STATE_ADD,
	STATE_DRAFT,
	STATE_LOCKED,
	STATE_SUBMITTED,
	missing_prerequisite,
	resolve_pipeline,
)
from cellos_backend.domain.stages import (
	COLUMNS,
	LABELS,
	NOT_STARTED,
	STAGES,
	STAGE_NOT_AVAILABLE,
	UNMAPPED,
	Evidence,
	resolve,
)

__all__ = [
	"ACCESS_ALL",
	"PMO_ROLES",
	"ROLE_ROUTES",
	"ROUTES",
	"UNRESTRICTED_ROLES",
	"ACCESS_DOCTOR",
	"ACCESS_HOSPITAL_ADMIN",
	"ACCESS_NONE",
	"BY_DOCTYPE",
	"CARDS",
	"CATEGORIES",
	"Card",
	"Category",
	"FORMS",
	"Form",
	"STAGES",
	"STATE_ADD",
	"STATE_DRAFT",
	"STATE_LOCKED",
	"STATE_SUBMITTED",
	"cards_for",
	"COLUMNS",
	"LABELS",
	"NOT_STARTED",
	"STAGE_NOT_AVAILABLE",
	"UNMAPPED",
	"Evidence",
	"resolve",
	"group_by_category",
	"is_pmo",
	"is_unrestricted",
	"missing_prerequisite",
	"resolve_access",
	"resolve_pipeline",
	"routes_for_roles",
]
