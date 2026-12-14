# Copyright (c) EmiraIT. MIT License, see LICENSE.
"""
Tests of the Frappe-free API client and helpers. Run without a bench, from the repository's root:

    python -m unittest emirait_uae_einvoice.tests.test_emirait_api
"""

import json
import unittest

from emirait_uae_einvoice import __version__
from emirait_uae_einvoice import emirait_api as api


class FakeResponse:
	def __init__(self, status, body):
		self.status_code = status
		self._body = body

	def json(self):
		if isinstance(self._body, Exception):
			raise self._body
		return self._body


class FakeSession:
	def __init__(self, response=None, error=None):
		self.response = response
		self.error = error
		self.calls = []

	def request(self, method, url, **kwargs):
		self.calls.append((method, url, kwargs))
		if self.error:
			raise self.error
		return self.response


class TestHelpers(unittest.TestCase):
	def test_trn_of_reads_a_typed_tax_id(self):
		self.assertEqual(api.trn_of("AE 100-123-456-700-003"), "100123456700003")
		self.assertIsNone(api.trn_of("1234"))
		self.assertIsNone(api.trn_of(None))

	def test_a_uae_trn_is_not_a_saudi_vat_number(self):
		self.assertEqual(api.uae_trn_of("100123456700003"), "100123456700003")
		self.assertIsNone(api.uae_trn_of("300123456700003"))

	def test_idempotency_key_changes_only_with_the_content(self):
		invoice = {"number": "INV-1", "lines": [{"quantity": 1}]}
		same = api.idempotency_key("erp.example.com", "INV-1", dict(invoice))
		self.assertEqual(api.idempotency_key("erp.example.com", "INV-1", invoice), same)
		self.assertTrue(same.startswith("erpnext-"))
		self.assertNotEqual(api.idempotency_key("other.example.com", "INV-1", invoice), same)
		changed = api.idempotency_key("erp.example.com", "N" * 140, {**invoice, "number": "INV-2"})
		self.assertNotEqual(changed[-12:], same[-12:])
		self.assertLessEqual(len(changed), 100)  # the gateway cuts longer keys

	def test_units_choices_and_empty_values(self):
		self.assertEqual(
			[api.unit_code(u) for u in ("Nos", "Kg", "Hour", "Box", "Pallet", None)],
			["C62", "KGM", "HUR", "XBX", "C62", "C62"],
		)
		self.assertEqual(api.code_of(api.select_value(api.CREDIT_REASONS, "VD")), "VD")
		self.assertIsNone(api.code_of(""))
		self.assertEqual(
			api.clean({"a": 0, "b": "", "c": None, "d": {"e": ""}, "f": [{"g": 0.0, "h": None}]}),
			{"a": 0, "f": [{"g": 0.0}]},
		)


class TestClient(unittest.TestCase):
	def test_sends_the_key_user_agent_and_idempotency_key(self):
		session = FakeSession(
			FakeResponse(201, {"ok": True, "code": "SUBMITTED", "message": "queued", "data": {"uuid": "u-1"}})
		)
		client = api.EmiraitClient(
			"eim_test_" + "a" * 40, base_url="https://api.test/", erp_version="16.0", session=session
		)

		res = client.send({"number": "INV/1"}, "erpnext-k-1")

		method, url, kwargs = session.calls[0]
		self.assertEqual((method, url), ("POST", "https://api.test/v1/invoices/simple"))
		self.assertEqual(kwargs["headers"]["Authorization"], "Bearer eim_test_" + "a" * 40)
		self.assertEqual(kwargs["headers"]["Idempotency-Key"], "erpnext-k-1")
		self.assertEqual(kwargs["headers"]["User-Agent"], "EmiraIT-ERPNext/%s (ERPNext 16.0)" % __version__)
		self.assertEqual(json.loads(kwargs["data"]), {"number": "INV/1"})
		self.assertTrue(res.ok)
		self.assertEqual(res.data["uuid"], "u-1")
		self.assertEqual(client.environment, "sandbox")

	def test_lists_field_errors_and_validation_rules(self):
		session = FakeSession(
			FakeResponse(
				422,
				{
					"ok": False,
					"code": "INVALID_FIELDS",
					"message": "2 fields are missing or wrong.",
					"data": {
						"errors": {"seller.address.emirate": ["The seller's emirate must be one of AUH, DXB."]},
						"validation_results": [{"flag": "fatal", "text": "[ibr-127-ae]-Due date missing"}],
					},
				},
			)
		)
		res = api.EmiraitClient("eim_test_x", session=session).validate({})

		self.assertFalse(res.ok)
		self.assertFalse(res.retryable)
		self.assertIn("seller.address.emirate: The seller's emirate must be one of AUH, DXB.", res.explain())
		self.assertIn("[ibr-127-ae]-Due date missing", res.explain())

	def test_account_problems_get_a_plain_message(self):
		session = FakeSession(
			FakeResponse(402, {"ok": False, "code": "SUBSCRIPTION_REQUIRED", "message": "raw", "data": {}})
		)
		res = api.EmiraitClient("eim_live_x", session=session).send({}, "k")
		self.assertIn("sandbox", res.explain())

	def test_network_errors_and_outages_are_retried_later(self):
		down = api.EmiraitClient(
			"eim_test_x", session=FakeSession(error=api.requests.ConnectionError("refused"))
		).account()
		self.assertEqual(down.code, "NETWORK_ERROR")
		self.assertTrue(down.retryable)

		busy = api.EmiraitClient(
			"eim_test_x", session=FakeSession(FakeResponse(503, {"ok": False, "code": "MAINTENANCE"}))
		).account()
		self.assertTrue(busy.retryable)

		html = api.EmiraitClient("eim_test_x", session=FakeSession(FakeResponse(502, ValueError("not json")))).account()
		self.assertEqual(html.code, "BAD_RESPONSE")
		self.assertTrue(html.retryable)


if __name__ == "__main__":
	unittest.main()
