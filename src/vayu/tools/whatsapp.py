"""WhatsApp Web automation tool backed by Vayu's persistent BrowserController."""

from __future__ import annotations

from vayu.tools.browser_controller import BrowserController


def send_whatsapp_message(
    contact: str,
    message: str,
    send: bool = True,
    *,
    controller: BrowserController,
) -> str:
    """Open WhatsApp Web in Vayu's persistent session, search `contact`, and send or draft `message`."""
    res = controller.whatsapp_open_and_send(contact=contact, message=message, send=send)
    status = res.get("status", "")
    if status == "login_required":
        return str(res.get("message") or "WhatsApp Web requires a one-time QR scan.")
    if not res.get("success"):
        return f"Error: {res.get('message') or res.get('error') or 'Failed to send WhatsApp message.'}"
    resolved_contact = res.get("contact") or contact
    if status == "drafted":
        return f"Drafted WhatsApp message to '{resolved_contact}' (not sent yet): {message}"
    return f"Sent WhatsApp message to '{resolved_contact}': {message}"
