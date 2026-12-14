# Copyright (c) EmiraIT. MIT License, see LICENSE.
"""E-invoices received by the company's TRN become draft Purchase Invoices. They are never submitted."""
import json
import time

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, getdate, today

from emirait_uae_einvoice.emirait_api import trn_of
from emirait_uae_einvoice.sales_invoice import TIME_BUDGET, UAE
from emirait_uae_einvoice.uae_e_invoicing.doctype.uae_e_invoicing_settings.uae_e_invoicing_settings import (
	get_client,
	is_ready,
)

LOG = "UAE Received E-Invoice"
CREDIT_TYPE_CODES = ("381", "81", "261")
MAX_PAGES = 20


def import_received():
	"""Scheduler job: imports every received e-invoice that is not in the log yet. Returns how many it imported."""
	if not is_ready() or not cint(frappe.get_cached_doc("UAE E-Invoicing Settings").receive_documents):
		return 0
	companies = {}
	for company in frappe.get_all("Company", {"country": UAE}, ["name", "tax_id"], order_by="creation"):
		trn = trn_of(company.tax_id)
		if trn:
			companies.setdefault(trn, company.name)
	if not companies:
		return 0

	client = get_client()
	stop_at = time.monotonic() + TIME_BUDGET
	imported = 0
	# Oldest first, so that a run that stops early leaves only newer ones, which the next run still finds as new.
	for item in reversed(_new_items(client, companies)):
		if time.monotonic() > stop_at:
			break
		if import_one(client, companies[item["trn"]], item["uuid"]):
			imported += 1
	return imported


def _new_items(client, companies):
	"""The received e-invoices not imported yet, newest first. Stops at the first page that holds nothing new."""
	found = []
	for page in range(1, MAX_PAGES + 1):
		res = client.received_list(page=page)
		if not res.ok:
			break
		listed = res.data.get("items") or []
		items = [i for i in listed if i.get("uuid") and i.get("trn") in companies]
		done = set(
			frappe.get_all(LOG, {"name": ("in", [i["uuid"] for i in items] or [""]), "status": "Imported"}, pluck="name")
		)
		new = [i for i in items if i["uuid"] not in done]
		found += new
		if len(listed) < 50 or (items and not new):
			break
	return found


def import_one(client, company, uuid):
	"""Imports one document and commits. A failure is logged on its entry and tried again by the next run."""
	frappe.db.savepoint("emirait_received")
	try:
		res = client.received(uuid)
		payload = res.data.get("requestPayload") if res.ok else None
		if not isinstance(payload, dict):
			raise ValueError(res.explain() or "The document has no content.")
		bill, linked = create_bill(company, uuid, payload, res.data)
		_log(uuid, company, payload, status="Imported", purchase_invoice=bill.name, error=None)
		ok = True
	except Exception as e:
		frappe.db.rollback(save_point="emirait_received")
		frappe.clear_messages()
		frappe.log_error(title="UAE e-invoice received: {0}".format(uuid), message=frappe.get_traceback())
		_log(uuid, company, locals().get("payload") or {}, status="Failed", error=cstr(e)[:1000])
		ok = False
	# Each document is its own unit of work: a later failure or timeout must not undo the ones already imported.
	frappe.db.commit()  # nosemgrep
	return ok


def _log(uuid, company, payload, **values):
	invoice = payload.get("Invoice") or {}
	supplier = payload.get("AccountingSupplierParty") or {}
	entry = frappe.get_doc(LOG, uuid) if frappe.db.exists(LOG, uuid) else frappe.new_doc(LOG)
	entry.update(
		{
			"uuid": uuid,
			"company": company,
			"invoice_number": cstr(invoice.get("InvoiceNumber"))[:140],
			"issue_date": invoice.get("IssueDate") or None,
			"supplier_name": cstr(_supplier_name(supplier))[:140],
			"supplier_trn": trn_of(cstr(supplier.get("PartyTaxCompanyID"))),
			**values,
		}
	)
	entry.save(ignore_permissions=True)


# ----------------------------------------------------------------------
# The draft Purchase Invoice
# ----------------------------------------------------------------------


def create_bill(company, uuid, payload, raw):
	"""(Purchase Invoice, whether it was already there). One entered by hand for the same supplier and number is
	linked to the e-invoice instead of entering it twice."""
	invoice = payload.get("Invoice") or {}
	supplier = supplier_of(payload.get("AccountingSupplierParty") or {})
	number = cstr(invoice.get("InvoiceNumber"))[:140]
	is_return = cstr(invoice.get("InvoiceTypeCode")) in CREDIT_TYPE_CODES

	existing = number and frappe.db.get_value(
		"Purchase Invoice",
		{"company": company, "supplier": supplier, "bill_no": number, "is_return": int(is_return), "docstatus": ("<", 2)},
	)
	if existing:
		bill = frappe.get_doc("Purchase Invoice", existing)
		bill.db_set("emirait_uuid", uuid, update_modified=False)
		comment = _("This is UAE e-invoice {0}, received from the supplier.").format(number)
	else:
		bill, notes = new_bill(company, supplier, number, is_return, invoice, payload, uuid)
		comment = " ".join([_("Created from UAE e-invoice {0}.").format(number or uuid), *notes])

	frappe.get_doc(
		{
			"doctype": "File",
			"file_name": "e-invoice-{0}.json".format(uuid),
			"attached_to_doctype": "Purchase Invoice",
			"attached_to_name": bill.name,
			"is_private": 1,
			"content": json.dumps(raw, indent=2, ensure_ascii=False),
		}
	).insert(ignore_permissions=True)
	bill.add_comment("Comment", frappe.utils.escape_html(comment))
	return bill, bool(existing)


def new_bill(company, supplier, number, is_return, invoice, payload, uuid):
	sign = -1 if is_return else 1  # ERPNext keeps returns negative.
	lines, discounts = received_lines(payload)
	if not lines:
		raise ValueError("The e-invoice has no lines.")
	issue_date = getdate(invoice.get("IssueDate") or today())
	currency = invoice.get("DocumentCurrencyCode") or "AED"
	if not frappe.db.exists("Currency", currency):
		raise ValueError("Unknown currency {0}.".format(currency))

	bill = frappe.new_doc("Purchase Invoice")
	bill.update(
		{
			"company": company,
			"supplier": supplier,
			"is_return": int(is_return),
			"bill_no": number,
			"bill_date": issue_date,
			"currency": currency,
			"update_stock": 0,
			"emirait_uuid": uuid,
		}
	)
	if issue_date > getdate(today()):  # A bill cannot be posted before its supplier's date.
		bill.update({"set_posting_time": 1, "posting_date": issue_date})

	expense_account, cost_center = frappe.get_cached_value("Company", company, ["default_expense_account", "cost_center"])
	for line in lines:
		bill.append(
			"items",
			{
				"item_name": line["name"][:140],
				"description": line["description"],
				"qty": sign * line["qty"],
				"uom": "Nos",
				"stock_uom": "Nos",
				"conversion_factor": 1,
				"rate": line["rate"],
				"expense_account": expense_account,
				"cost_center": cost_center,
			},
		)
	discount = flt(sum(d["amount"] for d in discounts), 2)
	if discount:
		bill.update({"apply_discount_on": "Net Total", "discount_amount": sign * discount})

	notes = []
	vat = flt(
		sum(flt(x["net"] * x["percent"] / 100, 6) for x in lines) - sum(d["amount"] * d["percent"] / 100 for d in discounts),
		2,
	)
	if vat:
		add_vat(bill, company, vat * sign, {x["percent"] for x in lines + discounts}, notes)

	bill.flags.ignore_permissions = True
	bill.insert()

	expected = flt(sum(x["net"] for x in lines) - discount + vat, 2) * sign
	if abs(flt(bill.grand_total) - expected) > 0.05:
		notes.append(_("Check the total: the e-invoice says {0}, this draft {1}.").format(expected, bill.grand_total))
	return bill, notes


def add_vat(bill, company, vat, percents, notes):
	"""VAT as a percentage when the whole bill has one rate and the company has a purchase tax template for it. Else
	the e-invoice's VAT as a fixed amount: ERPNext would otherwise apply one rate to every line."""
	templates = frappe.get_all(
		"Purchase Taxes and Charges Template",
		{"company": company, "disabled": 0},
		["name"],
		order_by="is_default desc, name",
	)
	fallback = None
	for template in templates:
		rows = frappe.get_cached_doc("Purchase Taxes and Charges Template", template.name).taxes
		if len(rows) != 1 or rows[0].charge_type != "On Net Total" or rows[0].add_deduct_tax == "Deduct" or not flt(rows[0].rate):
			continue
		row = rows[0]
		fallback = fallback or row
		if len(percents) == 1 and flt(row.rate) == flt(next(iter(percents))):
			bill.taxes_and_charges = template.name
			_append_tax(bill, row, charge_type="On Net Total", rate=row.rate)
			return
	if not fallback:
		notes.append(_("Add the VAT ({0}): the company has no purchase tax template to take the VAT account from.").format(vat))
		return
	_append_tax(bill, fallback, charge_type="Actual", tax_amount=vat)


def _append_tax(bill, row, **values):
	bill.append(
		"taxes",
		{
			"category": "Total",
			"add_deduct_tax": "Add",
			"account_head": row.account_head,
			"cost_center": row.cost_center,
			"description": row.description,
			**values,
		},
	)


def _supplier_name(supplier):
	legal = supplier.get("PartyLegalEntity") or {}
	return supplier.get("PartyName") or (legal.get("RegistrationName") if isinstance(legal, dict) else None)


def supplier_of(party):
	trn = trn_of(cstr(party.get("PartyTaxCompanyID")))
	if trn:
		for supplier in frappe.get_all("Supplier", {"tax_id": ("like", "%" + trn[-3:] + "%")}, ["name", "tax_id"]):
			if trn_of(supplier.tax_id) == trn:
				return supplier.name
	name = _supplier_name(party) or trn or _("E-invoice supplier")
	if not trn and frappe.db.exists("Supplier", {"supplier_name": name}):
		return frappe.db.get_value("Supplier", {"supplier_name": name})

	supplier = frappe.new_doc("Supplier")
	supplier.update(
		{
			"supplier_name": cstr(name)[:140],
			"supplier_type": "Company",
			"supplier_group": frappe.db.get_single_value("Buying Settings", "supplier_group")
			or frappe.db.get_value("Supplier Group", {"is_group": 0}),
			"country": UAE if trn else None,
			"tax_id": trn,
		}
	)
	supplier.flags.ignore_permissions = True
	return supplier.insert().name


def received_lines(payload):
	"""(lines, document discounts) of a received e-invoice. A document-level charge becomes a line of its own."""
	lines = []
	for node in payload.get("InvoiceLine") or payload.get("CreditNoteLine") or []:
		item = node.get("Item") or {}
		quantity = abs(flt(node.get("InvoicedQuantity") or node.get("CreditedQuantity"))) or 1
		net = node.get("LineExtensionAmount")
		net = flt(net) if net not in (None, "") else flt((node.get("Price") or {}).get("PriceAmount")) * quantity
		name = cstr(item.get("Name") or item.get("Description") or "/")
		lines.append(_line(name, cstr(item.get("Description") or name), quantity, flt(net, 2), _percent(item)))

	for node in payload.get("TotalCharge") or []:
		amount = flt(node.get("AmountValue") or node.get("Amount"), 2)
		if amount:
			name = cstr(node.get("ChargeReason") or node.get("AllowanceReason") or _("Charge"))
			lines.append(_line(name, name, 1, amount, _percent(node)))

	discounts = []
	for node in payload.get("TotalAllowance") or []:
		amount = flt(node.get("AmountValue") or node.get("Amount"), 2)
		if amount:
			discounts.append({"amount": amount, "percent": _percent(node)})
	return lines, discounts


def _line(name, description, quantity, net, percent):
	rate = flt(net / quantity, 2)
	# One unit at the line's total when ERPNext could not keep the line exact: a fraction of a whole-number unit
	# ("Nos"), or a price that rounds to another total. The real quantity is in the description.
	if quantity != int(quantity) or flt(rate * quantity, 2) != net:
		description = "{0} ({1} x {2})".format(description, "{0:g}".format(quantity), "{0:g}".format(flt(net / quantity, 6)))
		quantity, rate = 1, net
	return {"name": name, "description": description, "qty": quantity, "rate": rate, "net": net, "percent": percent}


def _percent(node):
	"""The VAT rate of a received line, allowance or charge: flat on it, or in a ClassifiedTaxCategory / TaxCategory."""
	nested = node.get("ClassifiedTaxCategory") or node.get("TaxCategory")
	if isinstance(nested, list):
		nested = nested[0] if nested else None
	source = nested if isinstance(nested, dict) else node
	return flt(source.get("TaxCategoryPercent") or source.get("Percent"))  # "5." is how the API writes 5%.
