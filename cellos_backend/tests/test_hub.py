"""Dashboard Hub tests: the pure map, and the service that reads the session.

No bench, no database, no HTTP. `frappe` is imported only for its exception
classes; the session user and `get_roles` are stubbed, which is the whole of
what the service touches.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from cellos_backend.domain import hub
from cellos_backend.services import hub as hub_service

#: The ten roles the reference page mapped, with their routes. Written out
#: again rather than imported from `hub` so a wrong edit to the map fails here
#: instead of being confirmed by itself.
EXPECTED_MAP = {
	"Store Head": ["/supply_chain_logistics", "/in_transit_warehouse"],
	"PMO": ["/pmo-dashboard", "/ctms_dashboard"],
	"QA Lead": ["/qa_dashboard", "/coa-attachment", "/product-information-sheet"],
	"QC lead": ["/qc_board", "/coa-attachment", "/product-information-sheet"],
	"Doctor": ["/hospital_dashboard"],
	"Hospital Admin": ["/hospital_dashboard"],
	"Sales User": ["/sales-dashboard"],
	"Manufacturing User": ["/m_board", "/coa-attachment", "/product-information-sheet"],
	"Manufacturing Manager": ["/m_board", "/coa-attachment", "/product-information-sheet"],
	"Medical Affairs": ["/pharmacovigelence-dashboard", "/medical-affairs"],
}


class FakeFrappe:
	"""Just enough frappe for the hub service, with the real exceptions."""

	AuthenticationError = frappe.AuthenticationError

	def __init__(self, user, roles):
		self.session = SimpleNamespace(user=user)
		self._roles = list(roles)

	def get_roles(self, user=None):
		return list(self._roles)


def _call(user, roles):
	"""Run the service as `user` holding `roles`."""
	with mock.patch.object(hub_service, "frappe", FakeFrappe(user, roles)):
		return hub_service.cards()


def _routes(payload):
	"""Every route in a grouped payload, in the order it would render."""
	return [card["route"] for category in payload["categories"] for card in category["cards"]]


class CardCatalogueTest(unittest.TestCase):
	def test_the_cellos_card_is_not_offered(self):
		"""We are already inside CellOS, so the tile pointing back is dropped."""
		self.assertNotIn("/cellos-home-page", hub.ROUTES)

	def test_every_card_route_is_unique(self):
		routes = [card.route for card in hub.CARDS]
		self.assertEqual(len(routes), len(set(routes)))

	def test_every_card_sits_in_a_declared_category(self):
		known = {category.key for category in hub.CATEGORIES}
		self.assertEqual({card.category for card in hub.CARDS} - known, set())

	def test_every_card_carries_its_copy(self):
		for card in hub.CARDS:
			self.assertTrue(card.title, card.route)
			self.assertTrue(card.description, card.route)
			self.assertTrue(card.badge, card.route)

	def test_thirteen_cards_across_three_categories(self):
		self.assertEqual(len(hub.CARDS), 13)
		self.assertEqual([c.key for c in hub.CATEGORIES], ["operations", "quality", "business"])


class RoleMapTest(unittest.TestCase):
	def test_the_map_is_the_reference_map(self):
		self.assertEqual({role: list(routes) for role, routes in hub.ROLE_ROUTES.items()}, EXPECTED_MAP)

	def test_qc_lead_is_spelled_as_the_role_is_named(self):
		"""Frappe matches role names exactly; "QC Lead" would reach nobody."""
		self.assertIn("QC lead", hub.ROLE_ROUTES)
		self.assertNotIn("QC Lead", hub.ROLE_ROUTES)

	def test_every_mapped_route_has_a_card(self):
		"""A typo in a path would otherwise silently grant nothing."""
		for role, routes in hub.ROLE_ROUTES.items():
			for route in routes:
				self.assertIn(route, hub.ROUTES, "%s -> %s" % (role, route))

	def test_near_miss_roles_are_not_mapped(self):
		"""These exist on the site and must not pick up access by accident."""
		for role in ("QC Lead", "MFG-QC Lead", "Plasmid-QC lead", "QA Head", "QA Team",
					 "Sales Manager", "Sales Master Manager", "Store User"):
			self.assertNotIn(role, hub.ROLE_ROUTES)


class CardsForTest(unittest.TestCase):
	def test_administrator_sees_every_card(self):
		self.assertEqual(hub.cards_for("Administrator", []), list(hub.CARDS))

	def test_system_manager_sees_every_card(self):
		self.assertEqual(hub.cards_for("sm@example.com", ["System Manager"]), list(hub.CARDS))

	def test_a_single_role_gets_only_its_own_cards(self):
		cards = hub.cards_for("store@example.com", ["Store Head"])
		self.assertEqual(
			[card.route for card in cards],
			["/supply_chain_logistics", "/in_transit_warehouse"],
		)

	def test_several_roles_get_the_union(self):
		cards = hub.cards_for("both@example.com", ["Store Head", "Sales User"])
		self.assertEqual(
			[card.route for card in cards],
			["/supply_chain_logistics", "/in_transit_warehouse", "/sales-dashboard"],
		)

	def test_shared_cards_appear_once(self):
		"""QA Lead and QC lead both reach COA and the information sheet."""
		routes = [card.route for card in hub.cards_for("q@example.com", ["QA Lead", "QC lead"])]
		self.assertEqual(len(routes), len(set(routes)))
		self.assertEqual(routes.count("/coa-attachment"), 1)
		self.assertEqual(routes.count("/product-information-sheet"), 1)
		self.assertEqual(
			sorted(routes),
			sorted(["/qc_board", "/qa_dashboard", "/product-information-sheet", "/coa-attachment"]),
		)

	def test_order_does_not_depend_on_the_order_roles_arrive_in(self):
		forwards = hub.cards_for("u@example.com", ["Sales User", "Store Head"])
		backwards = hub.cards_for("u@example.com", ["Store Head", "Sales User"])
		self.assertEqual(forwards, backwards)

	def test_no_matching_role_gets_nothing(self):
		self.assertEqual(hub.cards_for("nobody@example.com", ["Blogger", "All"]), [])

	def test_no_roles_at_all_gets_nothing(self):
		self.assertEqual(hub.cards_for("nobody@example.com", []), [])
		self.assertEqual(hub.cards_for("nobody@example.com", None), [])


class GroupingTest(unittest.TestCase):
	def test_empty_categories_are_dropped(self):
		grouped = hub.group_by_category(hub.cards_for("s@example.com", ["Sales User"]))
		self.assertEqual([block["key"] for block in grouped], ["business"])

	def test_a_category_carries_no_count(self):
		"""The screen derives it; the old page typed 5 over four tiles."""
		for block in hub.group_by_category(hub.CARDS):
			self.assertNotIn("count", block)

	def test_categories_keep_their_declared_order(self):
		grouped = hub.group_by_category(hub.CARDS)
		self.assertEqual([block["key"] for block in grouped], ["operations", "quality", "business"])

	def test_nothing_in_means_nothing_out(self):
		self.assertEqual(hub.group_by_category([]), [])


class HubServiceTest(unittest.TestCase):
	def test_a_guest_is_refused(self):
		with self.assertRaises(frappe.AuthenticationError):
			_call("Guest", ["Store Head"])

	def test_a_missing_session_user_is_refused(self):
		for user in (None, ""):
			with self.assertRaises(frappe.AuthenticationError):
				_call(user, ["Store Head"])

	def test_administrator_gets_the_whole_board(self):
		payload = _call("Administrator", ["Administrator", "System Manager"])
		self.assertEqual(payload["access"], "all")
		self.assertEqual(payload["total"], len(hub.CARDS))
		self.assertEqual(len(payload["categories"]), 3)

	def test_a_single_role_gets_its_own_cards(self):
		payload = _call("qc@example.com", ["QC lead", "All"])
		self.assertEqual(payload["access"], "roles")
		self.assertEqual(payload["total"], 3)
		self.assertEqual(
			_routes(payload),
			["/qc_board", "/product-information-sheet", "/coa-attachment"],
		)

	def test_several_roles_get_a_deduplicated_union(self):
		payload = _call("multi@example.com", ["Manufacturing User", "QA Lead", "Store Head"])
		routes = _routes(payload)
		self.assertEqual(len(routes), len(set(routes)))
		self.assertEqual(payload["total"], len(routes))
		self.assertEqual(
			routes,
			[
				"/supply_chain_logistics",
				"/m_board",
				"/in_transit_warehouse",
				"/qa_dashboard",
				"/product-information-sheet",
				"/coa-attachment",
			],
		)

	def test_a_signed_in_user_with_no_mapped_role_gets_an_empty_list(self):
		"""Not a 403: they are who they say they are, they just have nothing."""
		payload = _call("nobody@example.com", ["Blogger", "All"])
		self.assertEqual(payload["categories"], [])
		self.assertEqual(payload["total"], 0)
		self.assertEqual(payload["access"], "roles")

	def test_the_user_comes_from_the_session(self):
		payload = _call("someone@example.com", ["Doctor"])
		self.assertEqual(payload["user"], "someone@example.com")

	def test_roles_are_read_for_the_session_user(self):
		fake = FakeFrappe("doc@example.com", ["Doctor"])
		with mock.patch.object(hub_service, "frappe", fake):
			with mock.patch.object(fake, "get_roles", wraps=fake.get_roles) as spy:
				hub_service.cards()
		spy.assert_called_once_with("doc@example.com")


class EndpointSignatureTest(unittest.TestCase):
	def test_the_endpoint_accepts_no_arguments(self):
		"""So no caller can name a user or hand in a role list."""
		import inspect

		from cellos_backend.api.v1 import hub as hub_api

		self.assertEqual(list(inspect.signature(hub_api.cards.__wrapped__).parameters), [])


if __name__ == "__main__":
	unittest.main()
