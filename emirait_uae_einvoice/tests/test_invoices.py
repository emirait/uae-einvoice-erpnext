# Copyright (c) EmiraIT. MIT License, see LICENSE.
"""
ERPNext tests. Run with:

    bench --site test_site run-tests --app emirait_uae_einvoice

The API is mocked: these tests check what the app sends and how it stores each answer. What the gateway makes of the
simple JSON is tested in the gateway.
"""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_to_date, flt, now_datetime, today

from emirait_uae_einvoice import received, sales_invoice
from emirait_uae_einvoice.emirait_api import (
	CREDIT_REASONS,
	EXEMPTION_CODES,
	EmiraitClient,
	EmiraitResponse,
	select_value,
)

try:
	from frappe.tests import IntegrationTestCase as TestCase
except ImportError:  # version 15
	from frappe.tests.utils import FrappeTestCase as TestCase

COMPANY = "EIM Test Trading LLC"
SELLER_TRN = "104325221000003"
BUYER_TRN = "100987654300003"


def answer(status, code, data=None, message=""):
	return EmiraitResponse(status, 200 <= status < 300, code, message, data or {})


def api(reply):
	"""Every API call answered by reply(method, path, body, headers), or by one fixed answer."""

	def request(client, method, path, body=None, params=None, headers=None):
		return reply(method, path, body, headers or {}) if callable(reply) else reply

	return patch.object(EmiraitClient, "request", request)


def ensure(doctype, filters, **values):
	name = frappe.db.get_value(doctype, filters)
	return name or frappe.get_doc({"doctype": doctype, **filters, **values}).insert(ignore_permissions=True).name


def address(title, link_doctype, link_name, street, city):
	return ensure(
		"Address",
		{"address_title": title},
		address_type="Billing",
		address_line1=street,
		city=city,
		state=city,
		emirate=city,
		country="United Arab Emirates",
		is_primary_address=1,
		links=[{"link_doctype": link_doctype, "link_name": link_name}],
	)


class TestInvoices(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		ensure(
			"Company",
			{"company_name": COMPANY},
			abbr="EIM",
			country="United Arab Emirates",
			default_currency="AED",
			tax_id=SELLER_TRN,
		)
		address("EIM Seller", "Company", COMPANY, "Bay Square, Building 5", "Dubai")

		group = {"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}), "territory": "All Territories"}
		cls.buyer = ensure("Customer", {"customer_name": "EIM Buyer LLC"}, tax_id=BUYER_TRN, customer_type="Company", **group)
		address("EIM Buyer", "Customer", cls.buyer, "Corniche Road", "Abu Dhabi")
		cls.consumer = ensure("Customer", {"customer_name": "EIM Walk-in"}, customer_type="Individual", **group)

		cls.vat = frappe.db.get_value("Account", {"company": COMPANY, "account_name": ("like", "VAT 5%"), "is_group": 0})
		cls.exempt = ensure(
			"Item Tax Template",
			{"title": "EIM Exempt supplies", "company": COMPANY},
			taxes=[{"tax_type": cls.vat, "tax_rate": 0}],
			emirait_category="E - Exempt",
			emirait_exemption_code=select_value(EXEMPTION_CODES, "DL8.46.2"),
		)
		item_group = frappe.db.get_value("Item Group", {"is_group": 0})
		for code in ("EIM-CHAIR", "EIM-INSTALL", "EIM-RENT"):
			ensure("Item", {"item_code": code}, item_name=code.title(), item_group=item_group, stock_uom="Nos", is_stock_item=0)
		# A purchase tax template with one 5% row, as the UAE setup makes.
		cls.purchase_tax = ensure(
			"Purchase Taxes and Charges Template",
			{"title": "EIM Purchase VAT 5%", "company": COMPANY},
			taxes=[{"category": "Total", "add_deduct_tax": "Add", "charge_type": "On Net Total", "account_head": cls.vat,
				"rate": 5, "description": "VAT 5%"}],
		)

	def setUp(self):
		self.settings(auto_send=0)

	def settings(self, **values):
		doc = frappe.get_doc("UAE E-Invoicing Settings")
		doc.update({"api_key": "eim_test_" + "a" * 40, "receive_documents": 1, **values})
		doc.save()
		self.assertEqual(doc.environment, "Sandbox")

	def invoice(self, customer=None, items=None, submit=True, vat=5, **values):
		doc = frappe.new_doc("Sales Invoice")
		doc.update({"company": COMPANY, "customer": customer or self.buyer, "currency": "AED", "conversion_rate": 1,
			"due_date": add_days(today(), 30), "po_no": "PO-4521", **values})
		for item in items or [
			{"item_code": "EIM-CHAIR", "qty": 10, "rate": 100},
			{"item_code": "EIM-INSTALL", "qty": 2, "rate": 135, "price_list_rate": 150, "discount_percentage": 10},
		]:
			doc.append("items", item)
		doc.append("taxes", {"charge_type": "On Net Total", "account_head": self.vat, "rate": vat, "description": "VAT"})
		doc.insert()
		if submit:
			doc.submit()
		return doc

	def credit(self, invoice):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		return make_sales_return(invoice.name)

	def state(self, doc):
		return frappe.db.get_value("Sales Invoice", doc.name, ["emirait_state", "emirait_uuid", "emirait_message"])

	# ------------------------------------------------------------------

	def test_payload_is_the_simple_invoice_the_gateway_expects(self):
		doc = self.invoice()
		payload = sales_invoice.build_payload(doc)

		self.assertEqual((payload["type"], payload["number"], payload["currency"]), ("invoice", doc.name, "AED"))
		self.assertEqual((payload["issue_date"], payload["due_date"]), (today(), add_days(today(), 30)))
		self.assertEqual((payload["buyer_reference"], payload["payment_means_code"]), ("PO-4521", "1"))
		self.assertEqual(payload["seller"], {"trn": SELLER_TRN, "name": COMPANY, "address": {
			"street": "Bay Square, Building 5", "city": "Dubai", "emirate": "Dubai"}})
		self.assertEqual(payload["buyer"], {"trn": BUYER_TRN, "name": "EIM Buyer LLC", "address": {
			"street": "Corniche Road", "city": "Abu Dhabi", "emirate": "Abu Dhabi", "country": "AE"}})
		chair, installation = payload["lines"]
		self.assertEqual((chair["quantity"], chair["net_amount"], chair["tax_category"], chair["tax_percent"], chair["unit_code"]),
			(10, 1000, "S", 5, "C62"))
		self.assertEqual(installation["net_amount"], 270)  # 300 less 10%
		self.assertNotIn("exchange_rate", payload)
		self.assertAlmostEqual(payload["total"], 1333.5, delta=0.5)  # ERPNext may round to a whole dirham

	def test_prices_with_vat_included_a_document_discount_and_a_foreign_currency(self):
		doc = self.invoice(submit=False, items=[{"item_code": "EIM-CHAIR", "qty": 1, "rate": 105}])
		doc.taxes[0].included_in_print_rate = 1
		doc.save()
		self.assertEqual(sales_invoice.build_payload(doc)["lines"][0]["net_amount"], 100)

		doc = self.invoice(submit=False, apply_discount_on="Net Total", additional_discount_percentage=10)
		payload = sales_invoice.build_payload(doc)
		self.assertEqual(sum(line["net_amount"] for line in payload["lines"]), 1143)

		doc = self.invoice(submit=False)
		doc.currency, doc.conversion_rate = "USD", 3.6725
		self.assertEqual(sales_invoice.build_payload(doc)["exchange_rate"], 3.6725)

	def test_zero_rate_lines_take_the_category_of_their_template_item_or_invoice(self):
		doc = self.invoice(items=[
			{"item_code": "EIM-RENT", "qty": 1, "rate": 5000, "item_tax_template": self.exempt},
			{"item_code": "EIM-CHAIR", "qty": 1, "rate": 100},
		])
		rent, chair = sales_invoice.build_payload(doc)["lines"]
		self.assertEqual((rent["tax_category"], rent["tax_percent"], rent["exemption_reason_code"]), ("E", 0, "DL8.46.2"))
		self.assertEqual((chair["tax_category"], chair["tax_percent"]), ("S", 5))
		self.assertNotIn("exemption_reason_code", chair)

		doc = self.invoice(vat=0, items=[{"item_code": "EIM-CHAIR", "qty": 1, "rate": 100}])
		self.assertEqual(sales_invoice.build_payload(doc)["lines"][0]["tax_category"], "Z")

		item = frappe.get_doc("Item", "EIM-INSTALL")
		item.update({"emirait_category": "O - Out of scope", "emirait_exemption_reason": "Disbursement"})
		item.save()
		doc = self.invoice(vat=0, items=[{"item_code": "EIM-INSTALL", "qty": 1, "rate": 100}])
		line = sales_invoice.build_payload(doc)["lines"][0]
		self.assertEqual((line["tax_category"], line["exemption_reason"]), ("O", "Disbursement"))

	def test_a_credit_note_is_positive_and_names_its_invoice(self):
		invoice = self.invoice()
		credit = self.credit(invoice)
		credit.emirait_credit_reason = select_value(CREDIT_REASONS, "DL8.61.1.D")
		credit.insert()
		credit.submit()
		payload = sales_invoice.build_payload(credit)
		self.assertEqual((payload["type"], payload["credit_reason_code"]), ("credit_note", "DL8.61.1.D"))
		self.assertEqual(payload["billing_reference"], {"number": invoice.name, "issue_date": today()})
		self.assertEqual([(line["quantity"], line["net_amount"]) for line in payload["lines"]], [(10, 1000), (2, 270)])
		self.assertGreater(payload["total"], 0)
		self.assertNotIn("due_date", payload)

		credit.emirait_credit_reason = select_value(CREDIT_REASONS, "VD")  # refers to no single invoice
		self.assertNotIn("billing_reference", sales_invoice.build_payload(credit))

	def test_auto_send_on_submit_then_the_scheduler_follows_the_status(self):
		self.settings(auto_send=1)
		sent = {}

		def reply(method, path, body, headers):
			if path == "/v1/invoices/simple":
				sent[body["number"]] = headers["Idempotency-Key"]
				return answer(201, "SUBMITTED", {"uuid": "u-" + body["number"]}, "Queued for delivery")
			return answer(200, "OK", {"uuid": path.rsplit("/", 1)[1], "status": "success", "print_url": "https://pdf.test/1"})

		with api(reply):
			doc, b2c = self.invoice(), self.invoice(customer=self.consumer)
			self.assertEqual(self.state(doc)[0], "To Send")
			self.assertFalse(self.state(b2c)[0], "A customer with no TRN or Peppol address is not e-invoiced")
			sales_invoice.process()
			self.assertEqual(self.state(doc)[:2], ("Accepted", "u-" + doc.name))
			self.assertTrue(sent[doc.name].startswith("erpnext-"))

			sent.clear()
			self.assertTrue(sales_invoice.send_invoice(doc.name)["ok"])
			self.assertEqual(sent, {}, "An accepted invoice is never sent again")
			self.assertEqual(sales_invoice.document_link(doc.name), {"ok": True, "url": "https://pdf.test/1"})

		doc.reload()
		self.assertRaises(frappe.ValidationError, doc.cancel)

	def test_rejections_account_problems_and_outages(self):
		doc = self.invoice()
		with api(answer(422, "INVALID_FIELDS", {"errors": {"buyer.address.emirate": ["Must be one of AUH, DXB."]}}, "Wrong.")):
			self.assertFalse(sales_invoice.send_invoice(doc.name)["ok"])
		self.assertEqual(self.state(doc)[0], "Rejected")
		self.assertIn("buyer.address.emirate", self.state(doc)[2])

		with api(answer(402, "SUBSCRIPTION_REQUIRED", message="raw")):
			sales_invoice.send_invoice(doc.name)
		self.assertFalse(self.state(doc)[0])
		self.assertIn("sandbox", self.state(doc)[2])

		for busy in (answer(502, "UPSTREAM_UNAVAILABLE"), answer(409, "IN_PROGRESS")):
			with api(busy):
				sales_invoice.send_invoice(doc.name)
			self.assertEqual(self.state(doc)[0], "To Send")

		with api(answer(409, "DUPLICATE_INVOICE", {"existing": {"uuid": "u-first"}})):
			sales_invoice.send_queued(doc.name)
		self.assertEqual(self.state(doc)[:2], ("Submitted", "u-first"))

	def test_taxes_that_are_not_vat_are_never_sent_as_vat(self):
		excise = frappe.db.get_value("Account", {"company": COMPANY, "account_name": ("like", "Excise%"), "is_group": 0})
		freight = self.invoice(submit=False)
		freight.append("taxes", {"charge_type": "Actual", "account_head": excise, "tax_amount": 50, "description": "Freight"})
		drinks = self.invoice(submit=False)
		drinks.append("taxes", {"charge_type": "On Net Total", "account_head": excise, "rate": 50, "description": "Excise"})
		self.settings(auto_send=1)
		for doc, reason in ((freight, "Add it as an item"), (drinks, "add up to 55%")):
			doc.save()
			doc.submit()
			self.assertEqual(self.state(doc)[0], "Rejected")
			self.assertIn(reason, self.state(doc)[2])
			self.assertRaises(frappe.ValidationError, sales_invoice.send_invoice, doc.name)

	def test_a_queued_invoice_gets_its_network_id_and_a_silent_one_is_given_up(self):
		doc = self.invoice()
		with api(answer(202, "QUEUED", {"queue_id": "q-1"})):
			sales_invoice.send_invoice(doc.name)
		self.assertEqual(self.state(doc)[:2], ("Queued", "q-1"))
		with api(answer(404, "NOT_FOUND")):
			sales_invoice.refresh_status(doc.name)
		self.assertEqual(self.state(doc)[0], "Queued")
		with api(answer(200, "OK", {"uuid": "u-9", "status": "submitted"})):
			sales_invoice.refresh_status(doc.name)
			self.assertEqual(self.state(doc)[:2], ("Submitted", "u-9"))
			doc.db_set("emirait_sent_at", add_to_date(now_datetime(), days=-8))
			sales_invoice.refresh_status(doc.name)
		self.assertEqual(self.state(doc)[0], "No Final Answer")

	def test_a_corrected_customer_trn_is_used_and_a_saudi_number_is_not_a_trn(self):
		doc = self.invoice(customer=self.consumer)
		self.assertIn("no TRN", sales_invoice.why_not_sendable(doc))
		frappe.db.set_value("Customer", self.consumer, "tax_id", "300123456700003")
		self.assertIn("no TRN", sales_invoice.why_not_sendable(doc))
		frappe.db.set_value("Customer", self.consumer, "tax_id", "100 1234 5670 0003")
		self.assertIsNone(sales_invoice.why_not_sendable(doc))
		frappe.db.set_value("Customer", self.consumer, "tax_id", None)

	# ------------------------------------------------------------------

	def receive(self, uuid, **payload):
		detail = {"requestPayload": {
			"Invoice": {"InvoiceNumber": "SUP-" + uuid, "IssueDate": today(), "InvoiceTypeCode": "380", "DocumentCurrencyCode": "AED"},
			"AccountingSupplierParty": {"PartyName": "EIM Supplier LLC", "PartyTaxCompanyID": "100555666700003"},
			**payload}}
		listed = {"items": [
			{"uuid": uuid, "trn": SELLER_TRN, "direction": "in"},
			{"uuid": uuid + "-other", "trn": "100000000000003", "direction": "in"},  # another company's
		]}
		with api(lambda method, path, body, headers: answer(200, "OK", listed if path == "/v1/invoices" else detail)):
			return received.import_received()

	def bill(self, uuid):
		name = frappe.db.get_value("UAE Received E-Invoice", uuid, "purchase_invoice")
		return frappe.get_doc("Purchase Invoice", name)

	def test_a_received_e_invoice_becomes_one_draft_bill(self):
		uuid = frappe.generate_hash(length=10)
		# "5." is how the API writes rates.
		line = {"InvoicedQuantity": "4.000000", "LineExtensionAmount": "200.000", "Price": {"PriceAmount": "50.000000"},
			"Item": {"Name": "Printer paper", "TaxCategoryID": "S", "TaxCategoryPercent": "5."}}
		self.assertEqual(self.receive(uuid, InvoiceLine=[line]), 1)
		self.assertEqual(self.receive(uuid, InvoiceLine=[line]), 0)

		bill = self.bill(uuid)
		self.assertEqual((bill.docstatus, bill.bill_no, bill.supplier_name), (0, "SUP-" + uuid, "EIM Supplier LLC"))
		self.assertEqual((bill.items[0].item_name, bill.items[0].qty, bill.items[0].rate), ("Printer paper", 4, 50))
		self.assertEqual((bill.taxes[0].charge_type, bill.grand_total), ("On Net Total", 210))
		self.assertTrue(frappe.db.exists("File", {"attached_to_name": bill.name, "is_private": 1}))
		self.assertFalse(frappe.db.exists("UAE Received E-Invoice", uuid + "-other"))

		bill.delete()  # A draft the bookkeeper deletes does not come back.
		self.assertEqual(self.receive(uuid, InvoiceLine=[line]), 0)

	def test_a_bill_with_several_rates_a_discount_and_a_fraction_keeps_the_exact_total(self):
		uuid = frappe.generate_hash(length=10)
		self.receive(uuid, InvoiceLine=[
			{"InvoicedQuantity": "2.5", "LineExtensionAmount": "200", "Item": {"Name": "Cable", "TaxCategoryPercent": "5."}},
			{"InvoicedQuantity": "1", "LineExtensionAmount": "1000", "Item": {"Name": "Rent", "ClassifiedTaxCategory": {"ID": "E"}}},
		], TotalAllowance=[{"AmountValue": "20.000", "TaxCategoryPercent": "5.00", "AllowanceReason": "Loyalty"}])
		bill = self.bill(uuid)
		self.assertEqual((flt(bill.net_total), flt(bill.grand_total)), (1180, 1189))
		self.assertIn("2.5 x 80", bill.items[0].description)

	def test_a_received_credit_note_is_a_draft_debit_note(self):
		uuid = frappe.generate_hash(length=10)
		self.receive(uuid, Invoice={"InvoiceNumber": "CN-" + uuid, "IssueDate": today(), "InvoiceTypeCode": "381"},
			InvoiceLine=[{"InvoicedQuantity": "1", "LineExtensionAmount": "100", "Item": {"Name": "Paper", "TaxCategoryPercent": "5"}}])
		bill = self.bill(uuid)
		self.assertEqual((bill.is_return, bill.docstatus, bill.grand_total), (1, 0, -105))

	def test_a_failed_import_is_logged_and_tried_again(self):
		uuid = frappe.generate_hash(length=10)
		self.assertEqual(self.receive(uuid, InvoiceLine=[]), 0)
		self.assertEqual(frappe.db.get_value("UAE Received E-Invoice", uuid, ["status", "error"]),
			("Failed", "The e-invoice has no lines."))
		self.assertEqual(self.receive(uuid, InvoiceLine=[{"LineExtensionAmount": "10", "Item": {"Name": "Pen"}}]), 1)
		self.assertEqual(frappe.db.get_value("UAE Received E-Invoice", uuid, "status"), "Imported")
