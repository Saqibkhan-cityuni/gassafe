"""
The engine. Run once a day (`python manage.py run_daily`, e.g. from cron at 7am).

For every property's latest gas certificate it decides what to do:

  70 days before expiry   -> remind landlord (text + email) with one-tap links:
                             "Book it for me" / "I use my own engineer"
  60 days before expiry   -> renewal window opens: auto-book a nearby engineer
                             (unless landlord uses their own engineer)
  offer not accepted in 2 days -> offer the job to the next engineer
  21 days before, unbooked -> escalate to the letting agent
  expired                  -> urgent warning to agent and landlord
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from ..models import Booking, Certificate, Engineer, LandlordAction, Property
from ..utils import pounds
from . import notify

log = logging.getLogger("core.scheduler")

OFFER_TIMEOUT_DAYS = 2
ACTIVE = [Booking.OFFERED, Booking.CONFIRMED]


@dataclass
class DailyReport:
    reminders: int = 0
    offers: int = 0
    reoffers: int = 0
    escalations: int = 0
    expired: int = 0
    unmatched: list[str] = field(default_factory=list)

    def __str__(self):
        s = (f"{self.reminders} reminders, {self.offers} new offers, {self.reoffers} re-offers, "
             f"{self.escalations} escalations, {self.expired} expired warnings")
        if self.unmatched:
            s += f"\nNo engineer available for: {', '.join(self.unmatched)}"
        return s


# ---------------------------------------------------------------- helpers

def latest_gas_certificates():
    """The newest gas certificate for every property that has gas."""
    latest = (Certificate.objects.filter(cert_type="gas", property__has_gas=True)
              .values("property").annotate(m=Max("expiry_date")))
    ids = []
    for row in latest:
        c = (Certificate.objects.filter(property_id=row["property"], cert_type="gas",
                                        expiry_date=row["m"]).order_by("-id").first())
        if c:
            ids.append(c.id)
    return (Certificate.objects.filter(id__in=ids)
            .select_related("property", "property__landlord", "property__agency"))


def is_working_day(d: date, engineer: Engineer) -> bool:
    return d.weekday() < 5 or engineer.works_weekends


def find_slot(cert: Certificate, exclude_engineer_ids=()) -> tuple[Engineer, date, str] | None:
    """
    Pick the engineer and date. Rules:
      * engineer covers the postcode and is active
      * date is inside the renewal window, at least 2 days from today,
        and at least 7 days before expiry (so there's slack if it falls through)
      * engineer has capacity that day
      * prefer the earliest date, then the cheapest engineer, then the least busy
    """
    prop = cert.property
    today = timezone.localdate()
    start = max(cert.window_opens, today + timedelta(days=2))
    latest = cert.expiry_date - timedelta(days=7)
    if latest < start:  # already very late: take the first possible day
        latest = start + timedelta(days=14)

    engineers = [e for e in Engineer.objects.filter(active=True).exclude(id__in=exclude_engineer_ids)
                 if e.covers(prop)]
    if not engineers:
        return None
    engineers.sort(key=lambda e: (e.price_pence, e.bookings.filter(status__in=ACTIVE).count()))

    d = start
    while d <= latest:
        for e in engineers:
            if not is_working_day(d, e):
                continue
            used = e.jobs_on(d)
            if used < e.max_jobs_per_day:
                slot = "am" if used < (e.max_jobs_per_day + 1) // 2 else "pm"
                return e, d, slot
        d += timedelta(days=1)
    return None


def active_booking(cert: Certificate):
    return cert.bookings.filter(status__in=ACTIVE).first()


def _landlord_contacts(prop: Property):
    ll = prop.landlord
    return (ll.email if ll else ""), (ll.phone if ll else ""), (ll.name if ll else "there")


# ---------------------------------------------------------------- actions

def offer_job(cert: Certificate, report: DailyReport | None = None, exclude=()) -> Booking | None:
    choice = find_slot(cert, exclude_engineer_ids=exclude)
    if not choice:
        if report is not None:
            report.unmatched.append(str(cert.property))
        log.warning("No engineer available for %s", cert.property)
        return None
    engineer, day, slot = choice
    booking = Booking.objects.create(
        certificate=cert, engineer=engineer, scheduled_date=day, slot=slot,
        price_pence=engineer.price_pence, fee_pence=settings.BOOKING_FEE_PENCE,
    )
    p = cert.property
    notify.email(
        cert, "booked", engineer.email,
        f"New gas safety job: {p.postcode} on {day:%a %d %b}",
        f"Hi {engineer.name.split()[0]},\n\n"
        f"We have a landlord gas safety check for you:\n\n"
        f"  {p.address_line1}, {p.town} {p.postcode}\n"
        f"  {day:%A %d %B %Y}, {booking.get_slot_display()}\n"
        f"  Pays {pounds(engineer.price_pence)}\n\n"
        f"Accept or decline here (no login needed):\n{engineer.portal_url()}\n\n"
        f"If we don't hear back in {OFFER_TIMEOUT_DAYS} days we'll offer it to another engineer.\n",
    )
    if engineer.phone:
        notify.sms(cert, "booked", engineer.phone,
                   f"New gas job {p.postcode} {day:%d %b} {booking.get_slot_display()}, "
                   f"{pounds(engineer.price_pence)}. Accept: {engineer.portal_url()}")
    if report is not None:
        report.offers += 1
    return booking


def send_first_reminder(cert: Certificate, report: DailyReport):
    p = cert.property
    to_email, to_phone, name = _landlord_contacts(p)
    # If the window is already open, don't quote a date in the past.
    from_date = max(cert.window_opens, timezone.localdate() + timedelta(days=2))
    if p.own_engineer:
        body = (f"Hi {name}, the gas safety certificate for {p.address_line1} {p.postcode} "
                f"expires on {cert.expiry_date:%d %b %Y}. Your engineer can do the check any "
                f"time from {from_date:%d %b} and you keep the same expiry date.")
        notify.sms(cert, "first", to_phone, body)
        notify.email(cert, "first", to_email, "Gas safety check due soon", body)
        if p.own_engineer_email:
            notify.email(cert, "own_engineer", p.own_engineer_email,
                         f"Gas safety check due: {p.address_line1} {p.postcode}",
                         f"Hello,\n\nThe landlord gas safety certificate for {p.address_line1}, "
                         f"{p.postcode} expires on {cert.expiry_date:%d %B %Y}. "
                         f"Please contact {name} to arrange the check.\n")
    else:
        action = LandlordAction.objects.create(certificate=cert)
        price = pounds(settings.DEFAULT_JOB_PRICE_PENCE + settings.BOOKING_FEE_PENCE)
        sms_body = (f"Hi {name}, gas safety cert for {p.address_line1} {p.postcode} expires "
                    f"{cert.expiry_date:%d %b}. We'll book a Gas Safe engineer from "
                    f"{from_date:%d %b} ({price}). Change or opt out: {action.url()}")
        notify.sms(cert, "first", to_phone, sms_body)
        notify.email(
            cert, "first", to_email, f"Your gas safety certificate for {p.address_line1} is due",
            f"Hi {name},\n\nThe gas safety certificate for {p.address_line1}, {p.postcode} "
            f"expires on {cert.expiry_date:%d %B %Y}.\n\n"
            f"Unless you tell us otherwise, we'll book a Gas Safe registered engineer for a date "
            f"from {from_date:%d %B}. Doing it in that window keeps your current expiry "
            f"date, so you lose nothing by going early.\n\nPrice: {price}\n\n"
            f"Already have an engineer, or want to choose a date? Tap here:\n{action.url()}\n",
        )
    agency = p.agency
    notify.email(cert, "first", agency.email,
                 f"[{settings.BRAND_NAME}] Gas cert due: {p}",
                 f"Landlord reminded about {p} (expires {cert.expiry_date:%d %b %Y}).")
    report.reminders += 1


def reoffer_stale_offers(report: DailyReport):
    cutoff = timezone.now() - timedelta(days=OFFER_TIMEOUT_DAYS)
    for b in Booking.objects.filter(status=Booking.OFFERED, created__lt=cutoff).select_related("certificate"):
        with transaction.atomic():
            b.status = Booking.DECLINED
            b.notes += "\nNo response – re-offered automatically."
            b.save()
            tried = b.certificate.bookings.values_list("engineer_id", flat=True)
            if offer_job(b.certificate, report, exclude=list(tried)):
                report.reoffers += 1
                report.offers -= 1


@transaction.atomic
def process_certificate(cert: Certificate, report: DailyReport):
    p = cert.property
    days = cert.days_left
    booking = active_booking(cert)
    renewed = cert.bookings.filter(status=Booking.COMPLETED).exists()
    if renewed:
        return

    if days < 0:
        if not notify.already_sent(cert, "expired"):
            msg = (f"URGENT: the gas safety certificate for {p} expired on "
                   f"{cert.expiry_date:%d %b %Y}. Letting a property without one is a criminal "
                   f"offence. Please arrange a check now.")
            notify.email(cert, "expired", p.agency.email, f"EXPIRED gas certificate: {p}", msg)
            to_email, to_phone, _ = _landlord_contacts(p)
            notify.email(cert, "expired", to_email, "Your gas safety certificate has expired", msg)
            notify.sms(cert, "expired", to_phone, msg)
            report.expired += 1
        if not booking and not p.own_engineer:
            offer_job(cert, report)
        return

    if days <= settings.FIRST_REMINDER_DAYS and not notify.already_sent(cert, "first"):
        send_first_reminder(cert, report)

    if days <= settings.RENEWAL_WINDOW_DAYS and not booking and not p.own_engineer:
        offer_job(cert, report)
        booking = active_booking(cert)

    confirmed = booking and booking.status == Booking.CONFIRMED
    if days <= settings.ESCALATE_IF_UNBOOKED_DAYS and not confirmed and not notify.already_sent(cert, "escalate"):
        notify.email(
            cert, "escalate", p.agency.email, f"Action needed: no confirmed gas check for {p}",
            f"The gas certificate for {p} expires in {days} days and no engineer has confirmed "
            f"a visit yet.\n\n"
            + ("The landlord uses their own engineer – please check with them.\n" if p.own_engineer
               else "We're still trying engineers. You may want to call one directly.\n"),
        )
        report.escalations += 1


def run_daily() -> DailyReport:
    report = DailyReport()
    reoffer_stale_offers(report)
    for cert in latest_gas_certificates():
        try:
            process_certificate(cert, report)
        except Exception:  # one bad record mustn't stop the run
            log.exception("Failed processing %s", cert)
    log.info("Daily run: %s", report)
    return report


# ---------------------------------------------------------------- completion

@transaction.atomic
def complete_booking(booking: Booking, file_bytes: bytes, filename: str, check_date: date | None = None):
    """Engineer uploads the new certificate. We read it, create the new record, tell everyone."""
    from django.core.files.base import ContentFile

    from .extractor import extract

    old = booking.certificate
    data = extract(file_bytes, filename)
    check_date = data.issue_date or check_date or timezone.localdate()
    expected = Certificate.next_expiry("gas", old.expiry_date, check_date)

    new = Certificate(
        property=old.property, cert_type="gas", issue_date=check_date, expiry_date=expected,
        engineer_name=booking.engineer.name, gas_safe_number=booking.engineer.gas_safe_number,
        source="engineer", extraction_confidence=data.confidence,
    )
    if data.expiry_date and data.expiry_date != expected:
        new.needs_review = True
        booking.notes += (f"\nCertificate says expiry {data.expiry_date}, rules say {expected}. "
                          f"Using {expected} – please check.")
    new.file.save(filename, ContentFile(file_bytes), save=False)
    new.save()

    booking.status = Booking.COMPLETED
    booking.new_certificate = new
    booking.save()

    p = old.property
    to_email, to_phone, name = _landlord_contacts(p)
    msg = (f"Done: new gas safety certificate for {p.address_line1} {p.postcode}. "
           f"Next due {new.expiry_date:%d %b %Y}.")
    notify.email(new, "completed", to_email, "Your new gas safety certificate", f"Hi {name},\n\n{msg}\n")
    notify.sms(new, "completed", to_phone, msg)
    notify.email(new, "completed", p.agency.email, f"Gas certificate renewed: {p}", msg)
    return new
