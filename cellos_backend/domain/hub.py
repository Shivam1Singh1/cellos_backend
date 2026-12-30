"""Dashboard Hub: the card list, and which role reaches which card.

Pure data and pure functions - no frappe, no database, no request - like the
rest of this package. The copy (titles, descriptions, badges, categories) is
lifted from the `dashboard` Web Page so the rebuilt screen reads identically,
and the role map is the same `ROLE_PERMISSIONS` that page carried.

Keeping it here rather than in the browser is the whole point. On the old page
the map shipped inside a script block, so every account could read the full
list of dashboards and who reaches them. Worse, the gate failed open: the
`get_current_user_info` it called is whitelisted without `allow_guest`, so for
a signed-out visitor the fetch answered 403, the exception escaped
`applyRoleBasedAccess`, and no tile was ever hidden. Deciding from the verified
session on the server removes both problems.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

OPERATIONS = "operations"
QUALITY = "quality"
BUSINESS = "business"

#: Returned as `access` so a reader can tell "everything" from "by role"
#: without re-deriving it from the card count.
ACCESS_ALL = "all"
ACCESS_ROLES = "roles"


@dataclass(frozen=True)
class Category:
	"""One titled block of cards.

	`icon` names a glyph rather than carrying markup: the three SVGs belong in
	the component that draws them, and a key survives a redesign of them.
	"""

	key: str
	title: str
	icon: str


@dataclass(frozen=True)
class Card:
	"""One tile.

	`route` is the path on the Frappe server still hosting the page, and it is
	also the identity of the card: the role map is keyed on it, so renaming a
	title can never silently detach a card from its permission entry.
	"""

	route: str
	title: str
	description: str
	badge: str
	category: str


#: Declaration order is render order.
CATEGORIES: tuple[Category, ...] = (
	Category(OPERATIONS, "Operations", "grid"),
	Category(QUALITY, "Quality & Compliance", "shield"),
	Category(BUSINESS, "Business & Reference", "chart"),
)

#: Declaration order is render order within a category.
#:
#: The old page's CellOs tile (/cellos-home-page) is deliberately absent: it
#: pointed back at this application, and the hub now lives inside it.
#:
#: That tile is also why the old Operations heading read "5 dashboards" over
#: four tiles - the number was typed in by hand and never matched. Nothing here
#: carries a count; it is derived from the cards.
CARDS: tuple[Card, ...] = (
	Card(
		"/supply_chain_logistics",
		"Supply Chain & Logistics",
		"Inventory and distribution tracking",
		"SC",
		OPERATIONS,
	),
	Card("/m_board", "Manufacturing Board", "CAR-T Dashboard", "MB", OPERATIONS),
	Card(
		"/in_transit_warehouse",
		"In Transit Warehouse",
		"Shipments currently in transit",
		"IT",
		OPERATIONS,
	),
	Card("/qc_board", "QC Dashboard", "Quality control monitoring", "QC", QUALITY),
	Card("/qa_dashboard", "QA Dashboard", "Quality assurance metrics", "QA", QUALITY),
	Card(
		"/product-information-sheet",
		"Product Information Sheet",
		"Specifications and usage reference",
		"PI",
		QUALITY,
	),
	Card("/coa-attachment", "COA Attachment", "Certificate of analysis records", "CA", QUALITY),
	Card("/pmo-dashboard", "PMO Dashboard", "Project portfolio overview", "PM", BUSINESS),
	Card("/sales-dashboard", "Sales Dashboard", "Revenue and pipeline tracking", "SA", BUSINESS),
	Card("/hospital_dashboard", "Hospital Dashboard", "Client facility overview", "HD", BUSINESS),
	Card("/ctms_dashboard", "Master Dashboard", "Clinical management", "CT", BUSINESS),
	Card(
		"/pharmacovigelence-dashboard",
		"Pharmacovigilance Dashboard",
		"Drug safety and adverse event tracking",
		"PV",
		BUSINESS,
	),
	Card(
		"/medical-affairs",
		"Medical Affairs",
		"Medical affairs overview and insights",
		"MA",
		BUSINESS,
	),
)

#: Every route a card is declared at. Tests assert the role map stays inside it,
#: which is what catches a typo in a path that would otherwise go unseen.
ROUTES: frozenset[str] = frozenset(card.route for card in CARDS)

#: Role name to the routes it reaches, exactly as the role is stored in
#: `Has Role`. Frappe matches role names case-sensitively, which is why
#: "QC lead" is spelled with a lower-case l here: that is how the Role is named
#: on the site, and "QC Lead" would match nobody.
#:
#: Roles that look like near misses are absent on purpose - `MFG-QC Lead`,
#: `Plasmid-QC lead`, `QA Head`, `QA Team`, `Sales Manager`,
#: `Sales Master Manager` and `Store User` all exist on this site and reach
#: nothing here.
ROLE_ROUTES: dict[str, tuple[str, ...]] = {
	"Store Head": ("/supply_chain_logistics", "/in_transit_warehouse"),
	"PMO": ("/pmo-dashboard", "/ctms_dashboard"),
	"QA Lead": ("/qa_dashboard", "/coa-attachment", "/product-information-sheet"),
	"QC lead": ("/qc_board", "/coa-attachment", "/product-information-sheet"),
	"Doctor": ("/hospital_dashboard",),
	"Hospital Admin": ("/hospital_dashboard",),
	"Sales User": ("/sales-dashboard",),
	"Manufacturing User": ("/m_board", "/coa-attachment", "/product-information-sheet"),
	"Manufacturing Manager": ("/m_board", "/coa-attachment", "/product-information-sheet"),
	"Medical Affairs": ("/pharmacovigelence-dashboard", "/medical-affairs"),
}

#: Roles that see every card.
#:
#: Narrower than `access.UNRESTRICTED_ROLES`, which also holds PMO: being
#: unrestricted over *hospital data* is not the same as reaching every
#: dashboard, and PMO is mapped to its own two cards above.
ALL_CARDS_ROLES = frozenset({"Administrator", "System Manager"})

#: Accounts that see every card whatever roles they carry.
ALL_CARDS_USERS = frozenset({"Administrator"})


def is_unrestricted(user: str | None, roles: Iterable[str] | None) -> bool:
	"""Whether this caller sees the whole board.

	`Administrator` is checked as a user as well as a role. It appears in
	`frappe.get_roles("Administrator")` so the role test alone would do, but
	naming the account too means this does not quietly depend on that.
	"""
	return user in ALL_CARDS_USERS or bool(set(roles or ()) & ALL_CARDS_ROLES)


def routes_for_roles(roles: Iterable[str] | None) -> set[str]:
	"""Union of the routes the held roles reach.

	A set, so holding several roles that share a card - QA Lead and QC lead
	both reach /coa-attachment - contributes it once. An unmapped role simply
	has no entry and adds nothing.
	"""
	allowed: set[str] = set()
	for role in roles or ():
		allowed.update(ROLE_ROUTES.get(role, ()))
	return allowed


def cards_for(user: str | None, roles: Iterable[str] | None) -> list[Card]:
	"""Cards this caller may see, in declaration order.

	Built by filtering `CARDS` rather than by walking the roles and collecting
	their routes, so duplicates cannot arise however many mapped roles an
	account holds, and the order never depends on which role happened to be
	listed first.

	A caller whose roles match nothing gets an empty list. That is the
	fail-closed half of the rule: no match means no cards, not every card.
	"""
	if is_unrestricted(user, roles):
		return list(CARDS)

	allowed = routes_for_roles(roles)
	return [card for card in CARDS if card.route in allowed]


def group_by_category(cards: Iterable[Card]) -> list[dict]:
	"""Cards grouped into `CATEGORIES` order, empty categories dropped.

	No count is emitted. The screen derives it from the cards it was handed,
	which is the fix for the old page's hand-typed heading.
	"""
	by_key: dict[str, list[Card]] = {category.key: [] for category in CATEGORIES}
	for card in cards:
		by_key[card.category].append(card)

	return [
		{
			"key": category.key,
			"title": category.title,
			"icon": category.icon,
			"cards": [
				{
					"route": card.route,
					"title": card.title,
					"description": card.description,
					"badge": card.badge,
				}
				for card in by_key[category.key]
			],
		}
		for category in CATEGORIES
		if by_key[category.key]
	]
