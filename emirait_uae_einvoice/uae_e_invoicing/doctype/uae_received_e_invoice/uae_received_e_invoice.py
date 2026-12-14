# Copyright (c) EmiraIT. MIT License, see LICENSE.
from frappe.model.document import Document


class UAEReceivedEInvoice(Document):
	"""One received e-invoice and the draft it became. Delete a Failed or Imported entry to import it again."""
