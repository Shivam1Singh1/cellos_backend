"""Absent and blank are different answers.

The rule itself is pure, so most of this needs no site and no mocks. The last
class checks the translation into `frappe.ValidationError`, because a rule that
is right in `domain` and lost on the way to the endpoint is no use.
"""

from __future__ import annotations

import unittest

import frappe

from cellos_backend.domain.ids import BlankIdentifier, optional_id, required_id
from cellos_backend.services.scope import clean_optional_id, clean_required_id


class OptionalIdTest(unittest.TestCase):
	"""`None` is an instruction; `""` is a malformed request."""

	def test_absent_is_none(self):
		self.assertIsNone(optional_id(None))

	def test_a_real_id_comes_back_stripped(self):
		self.assertEqual(optional_id("  H-1  "), "H-1")

	def test_an_empty_string_is_refused(self):
		with self.assertRaises(BlankIdentifier):
			optional_id("")

	def test_whitespace_only_is_refused(self):
		"""The bug a bare `not value` check lets through."""
		for spelling in (" ", "   ", "\t", "\n", " \t\n "):
			with self.subTest(spelling=repr(spelling)):
				with self.assertRaises(BlankIdentifier):
					optional_id(spelling)

	def test_the_message_names_the_field(self):
		with self.assertRaises(BlankIdentifier) as caught:
			optional_id("", "hospital")
		self.assertIn("hospital", str(caught.exception))

	def test_a_number_is_coerced_not_refused(self):
		"""A JSON body can hand over an int; it is still a usable key."""
		self.assertEqual(optional_id(0), "0")
		self.assertEqual(optional_id(12), "12")

	def test_zero_is_not_absent(self):
		"""`0` is falsy and would have taken the old `if value:` else-branch."""
		self.assertIsNotNone(optional_id(0))

	def test_false_is_not_absent_either(self):
		self.assertEqual(optional_id(False), "False")

	def test_an_empty_list_is_blank(self):
		"""`str([])` strips to "[]", which is not blank - assert what it does."""
		self.assertEqual(optional_id([]), "[]")


class RequiredIdTest(unittest.TestCase):
	"""There is no sensible default for "which patient"."""

	def test_absent_is_refused(self):
		with self.assertRaises(BlankIdentifier):
			required_id(None)

	def test_blank_is_refused(self):
		for spelling in ("", " ", "   ", "\t"):
			with self.subTest(spelling=repr(spelling)):
				with self.assertRaises(BlankIdentifier):
					required_id(spelling)

	def test_a_real_id_comes_back_stripped(self):
		self.assertEqual(required_id(" DOC-001 "), "DOC-001")

	def test_the_message_names_the_field(self):
		with self.assertRaises(BlankIdentifier) as caught:
			required_id(None, "patient")
		self.assertIn("patient", str(caught.exception))


class TranslationTest(unittest.TestCase):
	"""`BlankIdentifier` has to reach the endpoint as a 400, not a 500.

	`api.v1.endpoint` maps `frappe.ValidationError` to `invalid_request` / 400
	and anything unrecognised to `internal_error` / 500. A domain `ValueError`
	escaping untranslated would therefore be reported as a server fault for
	what is plainly a bad request, so the mapping is asserted rather than
	assumed.
	"""

	def test_required_blank_becomes_a_validation_error(self):
		with self.assertRaises(frappe.ValidationError):
			clean_required_id("", "hospital")

	def test_optional_blank_becomes_a_validation_error(self):
		with self.assertRaises(frappe.ValidationError):
			clean_optional_id("  ", "hospital")

	def test_optional_absent_passes_through(self):
		self.assertIsNone(clean_optional_id(None, "hospital"))

	def test_a_validation_error_is_not_a_permission_error(self):
		"""Blank is about the request shape, so it must not read as "not yours"."""
		with self.assertRaises(frappe.ValidationError) as caught:
			clean_required_id("", "hospital")
		self.assertNotIsInstance(caught.exception, frappe.PermissionError)


if __name__ == "__main__":
	unittest.main()
