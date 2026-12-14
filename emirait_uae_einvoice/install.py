# Copyright (c) EmiraIT. MIT License, see LICENSE.
"""The fields this app adds to ERPNext's own forms. All start with emirait_, and uninstalling removes them."""
import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from emirait_uae_einvoice.emirait_api import (
	CREDIT_REASONS,
	DEFAULT_CREDIT_REASON,
	EXEMPTION_CODES,
	TAX_CATEGORIES,
	select_options,
	select_value,
)


def _tax_fields(insert_after):
	return [
		dict(
			fieldname="emirait_tax_section",
			label="UAE E-Invoicing",
			fieldtype="Section Break",
			insert_after=insert_after,
		),
		dict(
			fieldname="emirait_category",
			label="UAE VAT category",
			fieldtype="Select",
			options=select_options(TAX_CATEGORIES),
			insert_after="emirait_tax_section",
			description="Used on UAE e-invoices for 0% lines. When empty: zero rated. A rate above 0% is always standard rated.",
		),
		dict(
			fieldname="emirait_tax_column",
			fieldtype="Column Break",
			insert_after="emirait_category",
		),
		dict(
			fieldname="emirait_exemption_code",
			label="UAE exemption code",
			fieldtype="Select",
			options=select_options(EXEMPTION_CODES),
			insert_after="emirait_tax_column",
			depends_on="eval:(doc.emirait_category || '').startsWith('E')",
			mandatory_depends_on="eval:(doc.emirait_category || '').startsWith('E')",
			description="The article of the VAT Decree-Law that exempts the supply.",
		),
		dict(
			fieldname="emirait_exemption_reason",
			label="UAE exemption reason",
			fieldtype="Data",
			insert_after="emirait_exemption_code",
			depends_on="eval:['E', 'O'].includes((doc.emirait_category || '')[0])",
			mandatory_depends_on="eval:(doc.emirait_category || '').startsWith('O')",
			description="Why the supply is out of scope, e.g. Disbursement. Optional for exempt supplies.",
		),
	]


def _status(fieldname, label, fieldtype, insert_after, **more):
	"""A field the app fills after the invoice is submitted."""
	return dict(
		fieldname=fieldname,
		label=label,
		fieldtype=fieldtype,
		insert_after=insert_after,
		read_only=1,
		no_copy=1,
		allow_on_submit=1,
		print_hide=1,
		**more,
	)


def _before_connections(doctype):
	"""The standard field before the Connections tab. ERPNext 15 and 16 order their fields differently."""
	names = frappe.get_all("DocField", {"parent": doctype}, pluck="fieldname", order_by="idx")
	return names[names.index("connections_tab") - 1] if "connections_tab" in names else names[-1]


def custom_fields():
	return {
		"Sales Invoice": [
			dict(
				fieldname="emirait_section",
				label="UAE E-Invoice",
				fieldtype="Tab Break",
				insert_after=_before_connections("Sales Invoice"),
				print_hide=1,
			),
			dict(
				fieldname="emirait_credit_reason",
				label="Credit reason (UAE)",
				fieldtype="Select",
				options=select_options(CREDIT_REASONS).lstrip("\n"),
				default=select_value(CREDIT_REASONS, DEFAULT_CREDIT_REASON),
				insert_after="emirait_section",
				depends_on="is_return",
				allow_on_submit=1,
				no_copy=1,
				print_hide=1,
				description="Why this credit note is issued, as UAE e-invoices state it.",
			),
			_status(
				"emirait_state",
				"E-invoice status",
				"Select",
				"emirait_credit_reason",
				options="\nTo Send\nQueued\nSubmitted\nAccepted\nFailed\nRejected\nError\nNo Final Answer",
				in_standard_filter=1,
				search_index=1,
			),
			_status("emirait_message", "E-invoice message", "Small Text", "emirait_state"),
			dict(fieldname="emirait_column", fieldtype="Column Break", insert_after="emirait_message", print_hide=1),
			_status("emirait_uuid", "E-invoice ID", "Data", "emirait_column", search_index=1),
			_status("emirait_sent_at", "E-invoice sent", "Datetime", "emirait_uuid"),
		],
		"Purchase Invoice": [
			_status("emirait_uuid", "UAE e-invoice ID", "Data", "bill_date", search_index=1, depends_on="emirait_uuid"),
		],
		"Customer": [
			dict(
				fieldname="emirait_peppol_id",
				label="Peppol address (e-invoicing)",
				fieldtype="Data",
				insert_after="tax_id",
				description="Only for a customer with no UAE TRN, as scheme:id. A UAE customer's address comes from the TRN.",
			),
		],
		"Item": _tax_fields("taxes"),
		"Item Tax Template": _tax_fields("taxes"),
		"Sales Taxes and Charges Template": _tax_fields("taxes"),
	}


def after_install():
	create_custom_fields(custom_fields(), ignore_validate=True)


def after_migrate():
	create_custom_fields(custom_fields(), ignore_validate=True)


def before_uninstall():
	for doctype, fields in custom_fields().items():
		frappe.db.delete("Custom Field", {"dt": doctype, "fieldname": ("in", [f["fieldname"] for f in fields])})
		frappe.clear_cache(doctype=doctype)
