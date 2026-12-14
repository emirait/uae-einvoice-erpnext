# Copyright (c) EmiraIT. MIT License, see LICENSE.
import frappe
from frappe.utils import now_datetime


def before_tests():
	"""Completes ERPNext's setup wizard on a fresh test site, for a UAE company."""
	if frappe.db.a_row_exists("Company"):
		return
	from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

	year = now_datetime().year
	setup_complete(
		{
			"currency": "AED",
			"full_name": "Test User",
			"company_name": "EIM Base Company",
			"company_abbr": "EBC",
			"timezone": "Asia/Dubai",
			"country": "United Arab Emirates",
			"fy_start_date": "{0}-01-01".format(year),
			"fy_end_date": "{0}-12-31".format(year),
			"language": "english",
			"email": "test@example.com",
			"password": "test",
			"chart_of_accounts": "Standard",
		}
	)
	frappe.db.commit()
