# Copyright (c) EmiraIT. MIT License, see LICENSE.
import frappe
from frappe import _
from frappe.model.document import Document

from emirait_uae_einvoice.emirait_api import GET_KEY_URL, EmiraitClient, trn_of


class UAEEInvoicingSettings(Document):
	def validate(self):
		key = self.api_key if self.api_key and "*" not in self.api_key else self.get_password("api_key", False)
		self.environment = {"live": _("Live"), "sandbox": _("Sandbox")}.get(EmiraitClient(key).environment, "")
		if self.api_key and not self.environment:
			frappe.throw(_("An EmiraIT API key starts with eim_test_ or eim_live_."))


def get_client(api_key=None):
	"""The API client with the saved key (or the one given)."""
	settings = frappe.get_cached_doc("UAE E-Invoicing Settings")
	key = api_key if api_key is not None else settings.get_password("api_key", raise_exception=False)
	return EmiraitClient(key, base_url=settings.base_url or None, erp_version=_erpnext_version())


def is_ready():
	"""Has a key: the site takes part in e-invoicing."""
	return bool(frappe.get_cached_doc("UAE E-Invoicing Settings").get_password("api_key", raise_exception=False))


def _erpnext_version():
	try:
		import erpnext

		return erpnext.__version__
	except Exception:
		return ""


@frappe.whitelist(methods=["POST"])
def test_connection() -> dict:
	frappe.only_for(("System Manager", "Accounts Manager"))
	client = get_client()
	if not client.environment:
		return {"ok": False, "message": _("Enter an EmiraIT API key (eim_test_… or eim_live_…) and save. Get one at {0}").format(GET_KEY_URL)}
	res = client.account()
	if res.ok:
		env = _("Live") if client.environment == "live" else _("Sandbox")
		return {"ok": True, "message": _("Connected to EmiraIT ({0}).").format(env)}
	return {"ok": False, "message": res.explain()}


@frappe.whitelist(methods=["POST"])
def register_trn(company: str) -> dict:
	"""Registers the company's TRN with EmiraIT, so its invoices can be sent and its received e-invoices read."""
	frappe.only_for(("System Manager", "Accounts Manager"))
	from emirait_uae_einvoice.sales_invoice import address_of, company_address_name

	client = get_client()
	if not client.environment:
		return {"ok": False, "message": _("Enter an EmiraIT API key and save first. Get one at {0}").format(GET_KEY_URL)}
	trn = trn_of(frappe.db.get_value("Company", company, "tax_id"))
	if not trn:
		return {"ok": False, "message": _("Set the Tax ID of {0} to its 15-digit TRN first.").format(company)}

	existing = client.vat(trn)
	if existing.ok:
		status = existing.data.get("status") or "?"
		return {
			"ok": status == "active",
			"message": _("TRN {0} is registered with EmiraIT (status: {1}).").format(trn, status),
		}
	if existing.status != 404:
		return {"ok": False, "message": existing.explain()}

	address = address_of(company_address_name(company))
	res = client.register_vat(
		{
			"trn": trn,
			"tin": trn[:10],
			"company_name": company,
			"company_street": address.get("street") or "",
			"company_city": address.get("city") or "",
			"company_state": address.get("emirate") or "",
			"company_zip": address.get("postal_code") or "",
		}
	)
	return {"ok": res.ok, "message": res.explain()}


@frappe.whitelist(methods=["POST"])
def import_now() -> dict:
	frappe.only_for(("System Manager", "Accounts Manager"))
	if not is_ready() or not frappe.get_cached_doc("UAE E-Invoicing Settings").receive_documents:
		return {"ok": False, "message": _("Save an API key and turn on Import received e-invoices first.")}
	frappe.enqueue("emirait_uae_einvoice.received.import_received", queue="default", job_id="emirait_import_received", deduplicate=True)
	return {"ok": True, "message": _("Importing. The result is in the UAE Received E-Invoice list.")}
