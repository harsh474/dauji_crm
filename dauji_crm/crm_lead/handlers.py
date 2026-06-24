import frappe


def after_insert(doc, method=None):
    """
    Runs after every CRM Lead insert.
    When the lead is created by a Guest (web form submission), we:
      1. Set source = "Website" so the lead is easily identifiable in the CRM.
      2. Leave lead_owner blank so a sales agent can claim it.
    """
    if doc.owner != "Guest":
        return

    if not doc.source:
        if frappe.db.exists("CRM Lead Source", "Website"):
            doc.db_set("source", "Website", update_modified=False)
