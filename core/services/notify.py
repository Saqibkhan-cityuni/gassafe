"""
Sending messages. Email via Django's mail system, SMS via Twilio.
With nothing configured, both print to the console so you can see them.
Every message is logged in the Reminder table.
"""
import logging

from django.conf import settings
from django.core.mail import send_mail

from ..models import Reminder

log = logging.getLogger("core.notify")


def email(certificate, kind, to, subject, body):
    if not to:
        return None
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)
    return Reminder.objects.create(
        certificate=certificate, kind=kind, channel="email", recipient=to, body=f"{subject}\n\n{body}"
    )


def sms(certificate, kind, to, body):
    if not to:
        return None
    if settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN:
        import requests

        resp = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{settings.TWILIO_ACCOUNT_SID}/Messages.json",
            data={"From": settings.TWILIO_FROM_NUMBER, "To": _e164(to), "Body": body},
            auth=(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN),
            timeout=20,
        )
        if resp.status_code >= 300:
            log.error("SMS to %s failed: %s", to, resp.text[:200])
            return None
    else:
        log.info("[SMS to %s] %s", to, body)
    return Reminder.objects.create(
        certificate=certificate, kind=kind, channel="sms", recipient=to, body=body
    )


def _e164(uk_number: str) -> str:
    n = "".join(ch for ch in uk_number if ch.isdigit() or ch == "+")
    if n.startswith("0"):
        n = "+44" + n[1:]
    return n


def already_sent(certificate, kind) -> bool:
    return certificate.reminders.filter(kind=kind).exists()
