# Copyright (c) EmiraIT. MIT License, see LICENSE.
"""Sends Sales Invoices and credit notes as UAE e-invoices, and follows their status."""
import json
import time

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, cstr, flt, get_datetime, now_datetime, strip_html_tags

from emirait_uae_einvoice.emirait_api import (
	DEFAULT_CREDIT_REASON,
	FINAL_STATUSES,
	GET_KEY_URL,
	clean,
	code_of,
	idempotency_key,
	uae_trn_of,
	unit_code,
)
from emirait_uae_einvoice.uae_e_invoicing.doctype.uae_e_invoicing_settings.uae_e_invoicing_settings import (
	get_client,
	is_ready,
)

UAE = "United Arab Emirates"

TO_SEND, QUEUED, SUBMITTED, UNKNOWN = "To Send", "Queued", "Submitted", "No Final Answer"
STATES = {"success": "Accepted", "failed": "Failed", "rejected": "Rejected", "error": "Error"}
ON_ITS_WAY = (QUEUED, SUBMITTED)

# Sent, as far as anyone knows: such an invoice is corrected with a credit note, never cancelled or sent again.
SENT = (QUEUED, SUBMITTED, STATES["success"], UNKNOWN)

# A sent document with no final answer after this long is marked "No Final Answer" and no longer polled.
POLL_DAYS = 7

# The scheduler job stops starting new requests after this many seconds (the default queue kills a job at 300).
TIME_BUDGET = 200

VAT_RATES = (0, 5)


# ----------------------------------------------------------------------
# Document events
# ----------------------------------------------------------------------


def on_submit(doc, method=None):
	settings = frappe.get_cached_doc("UAE E-Invoicing Settings")
	if not cint(settings.auto_send) or not is_ready() or why_not_sendable(doc):
		return
	unsupported = unsupported_taxes(doc)
	if unsupported:  # A business customer's invoice that will not go out by itself: say so on the invoice.
		_save(doc, emirait_state=STATES["rejected"], emirait_message=unsupported)
		return
	queue(doc)


def before_cancel(doc, method=None):
	if doc.get("emirait_state") in SENT:
		frappe.throw(
			_("{0} was sent as a UAE e-invoice, so it cannot be cancelled. Issue a credit note (Return) instead.").format(
				doc.name
			),
			title=_("UAE E-Invoicing"),
		)


def queue(doc):
	doc.db_set("emirait_state", TO_SEND, update_modified=False)
	frappe.enqueue(
		"emirait_uae_einvoice.sales_invoice.send_queued",
		queue="short",
		enqueue_after_commit=True,
		name=doc.name,
	)


# ----------------------------------------------------------------------
# Which invoices are e-invoiced
# ----------------------------------------------------------------------


def buyer_of(doc):
	"""(TRN, Peppol address) of the customer. The customer's current values win, so a corrected TRN is used when an
	invoice is sent again."""
	tax_id, endpoint = frappe.db.get_value("Customer", doc.customer, ["tax_id", "emirait_peppol_id"]) or (None, None)
	return uae_trn_of(tax_id or doc.get("tax_id")), (endpoint or "").strip() or None


def why_not_sendable(doc):
	"""Why this invoice cannot be a UAE e-invoice, or None."""
	if doc.docstatus != 1:
		return _("Only submitted Sales Invoices and credit notes can be sent as UAE e-invoices.")
	if doc.get("is_opening") == "Yes":
		return _("Opening invoices are not sent as UAE e-invoices.")
	if frappe.get_cached_value("Company", doc.company, "country") != UAE:
		return _("{0} is not a UAE company.").format(doc.company)
	if not any(buyer_of(doc)):
		return _("{0} has no TRN (Tax ID) or Peppol address. UAE e-invoices are sent to business customers.").format(
			doc.customer_name or doc.customer
		)
	return None


def unsupported_taxes(doc):
	"""Why the taxes of this invoice do not fit a UAE e-invoice, or None. Only VAT of 0% or 5% has a place on a line:
	a freight amount or an excise tax in the tax table would otherwise be sent as VAT, or be lost."""
	for tax in doc.taxes:
		if tax.charge_type != "On Net Total" and flt(tax.tax_amount):
			return _(
				"The charge '{0}' is an amount in the tax table, which a UAE e-invoice cannot state. Add it as an item instead."
			).format(strip_html_tags(cstr(tax.description or tax.account_head)))
	for item in doc.items:
		percent = line_percent(doc, item)
		if percent not in VAT_RATES:
			return _("Row {0}: the taxes add up to {1}%. UAE e-invoices support VAT of 5% or 0% only.").format(
				item.idx, "{0:g}".format(percent)
			)
	return None


# ----------------------------------------------------------------------
# The simple invoice JSON (the gateway builds the PINT AE XML)
# ----------------------------------------------------------------------


def company_address_name(company):
	from erpnext.setup.doctype.company.company import get_default_company_address

	return get_default_company_address(company)


def customer_address_name(customer):
	from frappe.contacts.doctype.address.address import get_default_address

	return get_default_address("Customer", customer)


def address_of(name):
	"""An Address as the API wants it. The emirate is the State of a UAE address."""
	if not name:
		return {}
	fields = ["address_line1", "address_line2", "city", "state", "pincode", "country"]
	if frappe.get_meta("Address").has_field("emirate"):  # ERPNext's own field, on sites set up for the UAE
		fields.append("emirate")
	address = frappe.db.get_value("Address", name, fields, as_dict=True)
	if not address:
		return {}
	country = (frappe.get_cached_value("Country", address.country, "code") if address.country else None) or "ae"
	country = country.upper()
	foreign = country != "AE"
	return {
		"street": address.address_line1,
		"additional_street": address.address_line2,
		"city": address.city,
		"postal_code": address.pincode,
		"emirate": address.state if foreign else address.get("emirate") or address.state,
		"country": country,
	}


def build_payload(doc):
	is_credit = cint(doc.is_return) == 1
	# ERPNext keeps credit notes negative; a UAE credit note has positive amounts.
	sign = -1 if is_credit else 1

	seller_address = address_of(doc.get("company_address") or company_address_name(doc.company))
	seller_address.pop("country", None)
	buyer_trn, buyer_endpoint = buyer_of(doc)

	payload = {
		"type": "credit_note" if is_credit else "invoice",
		"number": doc.name,
		"issue_date": cstr(doc.posting_date),
		"currency": doc.currency,
		"buyer_reference": cstr(doc.po_no)[:200],
		"seller": {
			"trn": uae_trn_of(frappe.get_cached_value("Company", doc.company, "tax_id")),
			"name": doc.company,
			"address": seller_address,
		},
		"buyer": {
			"name": doc.customer_name or doc.customer,
			"trn": buyer_trn,
			"endpoint": buyer_endpoint,
			"address": address_of(doc.customer_address or customer_address_name(doc.customer)),
		},
		"lines": build_lines(doc, sign),
		# What the customer pays, before any advance: the gateway states the rounding.
		"total": flt(sign * flt(doc.rounded_total or doc.grand_total), 2),
	}
	if is_credit:
		payload["credit_reason_code"] = code_of(doc.get("emirait_credit_reason")) or DEFAULT_CREDIT_REASON
		if doc.return_against and payload["credit_reason_code"] != "VD":
			payload["billing_reference"] = {
				"number": doc.return_against,
				"issue_date": cstr(frappe.db.get_value("Sales Invoice", doc.return_against, "posting_date")),
			}
	else:
		payload["due_date"] = cstr(doc.due_date or doc.posting_date)
		payload.update(payment_means(doc))
	if doc.currency != "AED":
		payload["exchange_rate"] = exchange_rate(doc)
	return clean(payload)


def exchange_rate(doc):
	"""The AED value of one unit of the invoice currency."""
	if frappe.get_cached_value("Company", doc.company, "default_currency") == "AED":
		return flt(doc.conversion_rate, 6)
	from erpnext.setup.utils import get_exchange_rate

	return flt(get_exchange_rate(doc.currency, "AED", doc.posting_date), 6)


def build_lines(doc, sign=1):
	lines = []
	for item in doc.items:
		net = flt(item.net_amount, 2)
		if not item.qty and not net:
			continue
		quantity = flt(item.qty) * sign or 1  # A price-only adjustment has no quantity.
		percent = line_percent(doc, item)
		tax = line_category(doc, item, percent)
		lines.append(
			{
				"name": cstr(item.item_name or item.item_code or _("Item"))[:500],
				"description": " ".join(strip_html_tags(cstr(item.description)).split())[:1000],
				"sku": cstr(item.item_code)[:100],
				"quantity": quantity,
				"unit_code": unit_code(item.uom),
				"unit_price": flt(net * sign / quantity, 6),
				# After the line and document discounts, excluding VAT, in the invoice currency.
				"net_amount": flt(net * sign, 2),
				"tax_category": tax["category"],
				"tax_percent": percent,
				"exemption_reason_code": tax.get("code"),
				"exemption_reason": tax.get("reason"),
			}
		)
	return lines


def line_category(doc, item, percent):
	"""The UAE VAT category of a line. A rate above 0% is always standard rated. At 0% the first of these that names
	a 0% category decides: the line's Item Tax Template, the Item, ERPNext's own UAE ticks, the invoice's tax template."""
	if percent > 0:
		return {"category": "S"}
	candidates = [
		uae_tax("Item Tax Template", item.get("item_tax_template")),
		uae_tax("Item", item.get("item_code")),
		{"category": "E"} if cint(item.get("is_exempt")) else None,
		{"category": "Z"} if cint(item.get("is_zero_rated")) else None,
		uae_tax("Sales Taxes and Charges Template", doc.get("taxes_and_charges")),
	]
	tax = next((c for c in candidates if c and c["category"] in ("Z", "E", "O")), {"category": "Z"})
	if tax["category"] == "Z":
		return {"category": "Z"}
	if tax["category"] == "O":
		return {"category": "O", "reason": tax.get("reason")}
	return tax


def line_percent(doc, item):
	"""The VAT rate of a line: the invoice's percentage taxes, with the item's own rates where it has them."""
	own = json.loads(item.item_tax_rate or "{}") if isinstance(item.item_tax_rate, str) else (item.item_tax_rate or {})
	return flt(
		sum(flt(own.get(tax.account_head, tax.rate)) for tax in doc.taxes if tax.charge_type == "On Net Total"), 3
	)


def uae_tax(doctype, name):
	"""The UAE category set on an item or a tax template, or None when it has none."""
	if not name:
		return None
	values = frappe.get_cached_value(
		doctype, name, ["emirait_category", "emirait_exemption_code", "emirait_exemption_reason"], as_dict=True
	)
	if not values or not values.emirait_category:
		return None
	return {
		"category": code_of(values.emirait_category),
		"code": code_of(values.emirait_exemption_code),
		"reason": values.emirait_exemption_reason,
	}


def payment_means(doc):
	"""Cash for a cash sale, a credit transfer when the company's default bank account has an IBAN, else "not defined"."""
	payments = [p for p in doc.get("payments") or [] if flt(p.amount)]
	if cint(doc.is_pos) and payments and all(p.type == "Cash" for p in payments):
		return {"payment_means_code": "10"}
	iban = frappe.db.get_value(
		"Bank Account", {"is_company_account": 1, "company": doc.company, "is_default": 1, "disabled": 0}, "iban"
	)
	iban = (iban or "").replace(" ", "").upper()
	if len(iban) >= 15 and iban[:2].isalpha():
		return {"payment_means_code": "30", "payee_iban": iban}
	return {"payment_means_code": "1"}


# ----------------------------------------------------------------------
# Buttons
# ----------------------------------------------------------------------


def _get(name, permission):
	doc = frappe.get_doc("Sales Invoice", name)
	doc.check_permission(permission)
	if not is_ready():
		frappe.throw(
			_("Add your EmiraIT API key in UAE E-Invoicing Settings first.")
			+ " <a href='{0}' target='_blank' rel='noopener'>{1}</a>".format(GET_KEY_URL, _("Get an API key")),
			title=_("UAE E-Invoicing"),
		)
	return doc


def _check_sendable(doc):
	reason = why_not_sendable(doc) or unsupported_taxes(doc)
	if reason:
		frappe.throw(reason, title=_("UAE E-Invoicing"))


@frappe.whitelist(methods=["POST"])
def validate_invoice(name: str) -> dict:
	doc = _get(name, "read")
	_check_sendable(doc)
	res = get_client().validate(build_payload(doc))
	return {"ok": res.ok, "message": _("The e-invoice is valid.") if res.ok else res.explain()}


@frappe.whitelist(methods=["POST"])
def send_invoice(name: str) -> dict:
	doc = _get(name, "submit")
	_check_sendable(doc)
	send(doc)
	return {"ok": doc.emirait_state in SENT, "message": doc.emirait_message or ""}


@frappe.whitelist(methods=["POST"])
def send_invoices(names: str | list[str]) -> dict:
	"""The list view's bulk action: queues what can be sent, and says why for the rest."""
	names = json.loads(names) if isinstance(names, str) else names
	queued, skipped = 0, []
	for name in names[:500]:
		doc = _get(name, "submit")
		reason = _("Already sent.") if doc.emirait_state in SENT else why_not_sendable(doc) or unsupported_taxes(doc)
		if reason:
			skipped.append("{0}: {1}".format(name, reason))
		else:
			queue(doc)
			queued += 1
	return {"ok": queued > 0, "message": "\n".join([_("{0} invoice(s) are being sent.").format(queued), *skipped])}


@frappe.whitelist(methods=["POST"])
def refresh_status(name: str) -> dict:
	doc = _get(name, "read")
	if doc.emirait_uuid:
		res = poll(doc)
		if not res.ok:
			return {"ok": False, "message": res.explain()}
	return {"ok": True, "message": "{0}: {1}".format(_(doc.emirait_state or "Not sent"), doc.emirait_message or "")}


@frappe.whitelist(methods=["POST"])
def document_link(name: str, kind: str = "pdf") -> dict:
	"""A fresh link to the e-invoice PDF or compliance record. Not stored: the links are temporary."""
	doc = _get(name, "read")
	if not doc.emirait_uuid:
		return {"ok": False, "message": _("This invoice was not sent as a UAE e-invoice.")}
	res = poll(doc)
	if not res.ok:
		return {"ok": False, "message": res.explain()}
	url = cstr(res.data.get("compliance_url" if kind == "compliance" else "print_url"))
	if not url.startswith("https://"):
		return {"ok": False, "message": _("The document is not available yet. Try again in a few minutes.")}
	return {"ok": True, "url": url}


# ----------------------------------------------------------------------
# Sending and status
# ----------------------------------------------------------------------


def _save(doc, **values):
	doc.db_set(values, update_modified=False, notify=True)


def send(doc):
	"""Sends one invoice and stores the answer. Two jobs never send the same invoice at once: the row is locked."""
	state, uuid = frappe.db.get_value("Sales Invoice", doc.name, ["emirait_state", "emirait_uuid"], for_update=True)
	if state in SENT:
		doc.emirait_state, doc.emirait_uuid = state, uuid
		doc.emirait_message = doc.emirait_message or _("Already sent.")
		return None

	payload = build_payload(doc)
	res = get_client().send(payload, idempotency_key(frappe.local.site, doc.name, payload))
	existing = (res.data.get("existing") or {}).get("uuid")

	if res.ok or (res.code == "DUPLICATE_INVOICE" and existing):
		uuid = existing or res.data.get("uuid") or res.data.get("queue_id")
		_save(
			doc,
			emirait_state=QUEUED if res.ok and res.code != "SUBMITTED" else SUBMITTED,
			emirait_uuid=uuid,
			emirait_message=res.message,
			emirait_sent_at=now_datetime(),
		)
		doc.add_comment("Comment", _("Sent as a UAE e-invoice ({0}).").format(uuid))
	elif res.retryable:
		# Left for the next scheduler run.
		_save(doc, emirait_state=TO_SEND, emirait_message=res.explain())
	elif res.status in (400, 409, 422):
		_save(doc, emirait_state=STATES["rejected"], emirait_message=res.explain())
		doc.add_comment("Comment", _("The UAE e-invoice was not accepted: {0}").format(frappe.utils.escape_html(res.explain())))
	else:
		# Account problems (key, plan, TRN): nothing was sent; fix the account and send again.
		_save(doc, emirait_state="", emirait_message=res.explain())
	return res


def poll(doc):
	res = get_client().status(doc.emirait_uuid)
	if not res.ok:
		# A queued invoice is unknown (404) until the gateway has replayed it.
		if not res.retryable and not (res.status == 404 and doc.emirait_state == QUEUED):
			_save(doc, emirait_message=res.explain())
		_give_up_after_a_week(doc)
		return res

	data, values = res.data, {}
	if data.get("uuid") and data["uuid"] != doc.emirait_uuid:
		values["emirait_uuid"] = data["uuid"]  # A queued invoice got its network id.
	status = data.get("status")
	final = STATES[status] if status in FINAL_STATUSES else None
	changed = final and final != doc.emirait_state
	if final:
		values["emirait_state"] = final
		values["emirait_message"] = data.get("error_message") or (_("Accepted.") if status == "success" else _(final))
	elif status == "submitted" and doc.emirait_state == QUEUED:
		values["emirait_state"] = SUBMITTED
	if values:
		_save(doc, **values)
	if changed:
		detail = "" if status == "success" else ": " + frappe.utils.escape_html(doc.emirait_message)
		doc.add_comment("Comment", _("UAE e-invoice status: {0}").format(_(final)) + detail)
	if not final:
		_give_up_after_a_week(doc)
	return res


def _give_up_after_a_week(doc):
	if doc.emirait_state in ON_ITS_WAY and doc.emirait_sent_at:
		if get_datetime(doc.emirait_sent_at) < add_to_date(now_datetime(), days=-POLL_DAYS):
			_save(doc, emirait_state=UNKNOWN)


def send_queued(name):
	"""Background job: sends one invoice waiting to be sent."""
	doc = frappe.get_doc("Sales Invoice", name)
	if doc.docstatus == 1 and doc.emirait_state == TO_SEND and is_ready():
		return send(doc)


def process():
	"""Scheduler job: sends invoices waiting to be sent, then asks for the status of the ones on their way."""
	if not is_ready():
		return
	stop_at = time.monotonic() + TIME_BUDGET

	waiting = frappe.get_all(
		"Sales Invoice", {"docstatus": 1, "emirait_state": TO_SEND}, pluck="name", order_by="posting_date, name"
	)
	_each(waiting, send_queued, stop_at)

	# Newest first: an old one that never gets an answer must not hold up the others.
	on_their_way = frappe.get_all(
		"Sales Invoice",
		{"docstatus": 1, "emirait_state": ("in", ON_ITS_WAY), "emirait_uuid": ("is", "set")},
		pluck="name",
		order_by="emirait_sent_at desc",
	)
	_each(on_their_way, lambda name: poll(frappe.get_doc("Sales Invoice", name)), stop_at)


def _each(names, work, stop_at):
	for name in names:
		if time.monotonic() > stop_at:
			return
		try:
			res = work(name)
			frappe.db.commit()
		except Exception:  # One bad invoice must not stop the others.
			frappe.db.rollback()
			frappe.log_error(title="UAE e-invoice: {0}".format(name), message=frappe.get_traceback())
			frappe.db.commit()
			continue
		if res is not None and not res.ok and (res.status in (0, 429) or res.code == "MAINTENANCE"):
			return  # EmiraIT cannot be reached or is busy: the next run continues.
