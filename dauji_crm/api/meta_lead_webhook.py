"""
Real-time Meta (Facebook / Instagram) lead webhook for Frappe CRM.

Instead of the built-in scheduled "pull" sync, this receives a leadgen event
from Meta the instant a lead form is submitted, fetches the full lead via the
Graph API, and creates a CRM Lead immediately.

------------------------------------------------------------------------------
IMPORTANT: replace `your_app` everywhere below with your real custom app name.
It appears in TWO places that must match:
  1. the public URL  -> .../api/method/dauji_crm.api.meta_lead_webhook.handle
  2. the enqueue path -> "dauji_crm.api.meta_lead_webhook.process_lead"
Drop this file at:  dauji_crm/dauji_crm/api/meta_lead_webhook.py
(create an empty __init__.py in the api/ folder if it doesn't exist)
------------------------------------------------------------------------------

PREREQUISITES (production only — this cannot work on localhost):
  - Site live on a public domain over HTTPS.
  - Credentials are stored in the "Meta Integration Settings" Single DocType
    (Desk -> Dauji CRM -> Meta Integration Settings). The site_config.json keys
    are no longer read by this handler.
  - A custom field `custom_fb_leadgen_id` (Data) on the CRM Lead doctype,
    used for idempotency / dedup.
  - Token must include `pages_manage_metadata` (needed to subscribe the app
    to the page — this is the permission we skipped for the pull flow).

ONE-TIME META SETUP:
  1. Subscribe your app to the page's leadgen field:
       curl -X POST \
         "https://graph.facebook.com/v23.0/<PAGE_ID>/subscribed_apps\
?subscribed_fields=leadgen&access_token=<PAGE_TOKEN>"
  2. Meta App Dashboard -> Webhooks -> Page -> add subscription:
       Callback URL: https://<yoursite>/api/method/dauji_crm.api.meta_lead_webhook.handle
       Verify token: the verify_token field in Meta Integration Settings
       Field to subscribe: leadgen
"""

import hashlib
import hmac
import json

import frappe
from frappe.integrations.utils import make_get_request
from werkzeug.wrappers import Response

GRAPH_API_VERSION = "v23.0"


def _settings():
    return frappe.get_cached_doc("Meta Integration Settings")

# CRM Lead Source record to tag these leads with (set to None to skip).
LEAD_SOURCE = "Meta Lead Ad"

# On a phone-number match with an existing lead: "skip" or "update".
ON_DUPLICATE = "skip"


@frappe.whitelist(allow_guest=True)
def handle():
    """Single entry point. Meta sends GET to verify, POST to deliver leads."""
    if frappe.request.method == "GET":
        return _verify_subscription()
    return _receive_leads()


def _verify_subscription():
    """Echo back hub.challenge as RAW text if the verify token matches.
    (Returning a plain value would get JSON-wrapped and Meta would reject it.)"""
    args = frappe.form_dict
    if (
        args.get("hub.mode") == "subscribe"
        and args.get("hub.verify_token") == _settings().verify_token
    ):
        return Response(args.get("hub.challenge"), status=200, mimetype="text/plain")
    return Response("Verification failed", status=403, mimetype="text/plain")


def _receive_leads():
    raw = frappe.request.get_data()  # raw bytes — required for the signature check

    if not _signature_valid(raw):
        return Response("Invalid signature", status=401, mimetype="text/plain")

    try:
        payload = json.loads(raw or b"{}")
    except Exception:
        return Response("Bad payload", status=400, mimetype="text/plain")

    # Collect every leadgen_id (Meta may batch several) and process each in the
    # background so we can return 200 to Meta fast — otherwise it retries.
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            if change.get("field") != "leadgen":
                continue
            value = change.get("value", {})
            leadgen_id = value.get("leadgen_id")
            if leadgen_id:
                frappe.enqueue(
                    "dauji_crm.api.meta_lead_webhook.process_lead",
                    queue="short",
                    leadgen_id=leadgen_id,
                    form_id=value.get("form_id"),
                    page_id=value.get("page_id"),
                )

    return Response("EVENT_RECEIVED", status=200, mimetype="text/plain")


def _signature_valid(raw_body: bytes) -> bool:
    """Verify X-Hub-Signature-256 so only Meta can post here. Fails closed."""
    app_secret = _settings().get_password("app_secret")
    if not app_secret:
        frappe.log_error("app_secret not configured in Meta Integration Settings", "Meta Webhook")
        return False

    header = frappe.get_request_header("X-Hub-Signature-256") or ""
    if not header.startswith("sha256="):
        return False
    sent = header.split("=", 1)[1]

    expected = hmac.new(app_secret.encode(), raw_body or b"", hashlib.sha256).hexdigest()
    return hmac.compare_digest(sent, expected)


def process_lead(leadgen_id, form_id=None, page_id=None):
    """Background job: fetch the full lead from the Graph API and create it."""
    try:
        # Idempotency — Meta can deliver the same event more than once.
        if frappe.db.exists("CRM Lead", {"custom_fb_leadgen_id": leadgen_id}):
            return

        token = _settings().get_password("page_access_token")
        url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{leadgen_id}"
        data = make_get_request(url, params={"access_token": token})

        # field_data looks like: [{"name": "phone_number", "values": ["+91..."]}, ...]
        values = {
            f["name"]: (f.get("values") or [None])[0]
            for f in data.get("field_data", [])
        }

        lead = {"doctype": "CRM Lead", "custom_fb_leadgen_id": leadgen_id}

        # Name (handles either first/last fields or a single full_name field)
        if values.get("first_name"):
            lead["first_name"] = values["first_name"]
            lead["last_name"] = values.get("last_name") or ""
        elif values.get("full_name"):
            parts = values["full_name"].split(" ", 1)
            lead["first_name"] = parts[0]
            lead["last_name"] = parts[1] if len(parts) > 1 else ""

        if values.get("email"):
            lead["email"] = values["email"]
        if values.get("phone_number"):
            lead["mobile_no"] = values["phone_number"]

        if LEAD_SOURCE and frappe.db.exists("CRM Lead Source", LEAD_SOURCE):
            lead["source"] = LEAD_SOURCE

        # Dedup on phone number
        mobile = lead.get("mobile_no")
        if mobile:
            existing = frappe.db.get_value("CRM Lead", {"mobile_no": mobile}, "name")
            if existing:
                if ON_DUPLICATE == "update":
                    doc = frappe.get_doc("CRM Lead", existing)
                    doc.update(
                        {k: v for k, v in lead.items() if k != "doctype"}
                    )
                    doc.save(ignore_permissions=True)
                    frappe.db.commit()
                return  # "skip", or already updated

        frappe.get_doc(lead).insert(ignore_permissions=True)
        frappe.db.commit()

    except Exception:
        frappe.log_error(
            frappe.get_traceback(),
            f"Meta Webhook: failed to process lead {leadgen_id}",
        )
