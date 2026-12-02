"""
Data model.

Agency  ── has many ──> Landlord ── owns ──> Property ── has many ──> Certificate
                                              │
                                              └── Booking ──> Engineer
"""
import builtins
import secrets
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.urls import reverse
from django.utils import timezone

from .utils import add_months


def _token():
    return secrets.token_urlsafe(24)


class Agency(models.Model):
    """A letting agent (or a self-managing landlord business) using the platform."""

    name = models.CharField(max_length=200)
    email = models.EmailField()
    phone = models.CharField(max_length=30, blank=True)
    users = models.ManyToManyField(User, related_name="agencies", blank=True)

    # Arthur Online connection
    arthur_entity_id = models.CharField(max_length=64, blank=True)
    arthur_access_token = models.TextField(blank=True)
    arthur_refresh_token = models.TextField(blank=True)
    arthur_token_expires = models.DateTimeField(null=True, blank=True)
    arthur_last_sync = models.DateTimeField(null=True, blank=True)

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "agencies"

    def __str__(self):
        return self.name

    @builtins.property
    def arthur_connected(self):
        return bool(self.arthur_access_token) or (settings.ARTHUR_MOCK and bool(self.arthur_last_sync))


class Landlord(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="landlords")
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    external_id = models.CharField(max_length=64, blank=True, db_index=True)

    def __str__(self):
        return self.name


class Property(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="properties")
    landlord = models.ForeignKey(
        Landlord, on_delete=models.SET_NULL, null=True, blank=True, related_name="properties"
    )
    address_line1 = models.CharField(max_length=200)
    address_line2 = models.CharField(max_length=200, blank=True)
    town = models.CharField(max_length=100, blank=True)
    postcode = models.CharField(max_length=10)
    has_gas = models.BooleanField(default=True)
    # Landlord said "I use my own engineer" – we still track and remind, but don't book.
    own_engineer = models.BooleanField(default=False)
    own_engineer_email = models.EmailField(blank=True)
    # Tenant contact for arranging access
    tenant_name = models.CharField(max_length=200, blank=True)
    tenant_phone = models.CharField(max_length=30, blank=True)

    external_id = models.CharField(max_length=64, blank=True, db_index=True)
    source = models.CharField(
        max_length=20,
        choices=[("manual", "Manual"), ("arthur", "Arthur Online"), ("upload", "PDF upload")],
        default="manual",
    )
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "properties"
        ordering = ["postcode", "address_line1"]

    def __str__(self):
        return f"{self.address_line1}, {self.postcode}"

    @builtins.property
    def outward_code(self):
        """'M14 5AB' -> 'M14'. Used to match engineers to nearby jobs."""
        pc = self.postcode.upper().replace(" ", "")
        return pc[:-3] if len(pc) > 3 else pc

    @builtins.property
    def postcode_area(self):
        """'M14 5AB' -> 'M'. Letters at the start of the postcode."""
        area = ""
        for ch in self.postcode.upper():
            if ch.isalpha():
                area += ch
            else:
                break
        return area

    def current_certificate(self, cert_type="gas"):
        return self.certificates.filter(cert_type=cert_type).order_by("-expiry_date").first()

    def get_absolute_url(self):
        return reverse("property_detail", args=[self.pk])


class Certificate(models.Model):
    TYPES = [
        ("gas", "Gas Safety (CP12)"),
        ("eicr", "Electrical (EICR)"),
        ("epc", "Energy Performance (EPC)"),
    ]
    VALIDITY_MONTHS = {"gas": 12, "eicr": 60, "epc": 120}

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="certificates")
    cert_type = models.CharField(max_length=10, choices=TYPES, default="gas")
    issue_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField()
    engineer_name = models.CharField(max_length=200, blank=True)
    gas_safe_number = models.CharField(max_length=20, blank=True)
    file = models.FileField(upload_to="certificates/%Y/%m/", blank=True)
    external_id = models.CharField(max_length=64, blank=True, db_index=True)
    source = models.CharField(max_length=20, default="manual")
    # How sure the AI reader was (0-1). Low scores get flagged for a human to check.
    extraction_confidence = models.FloatField(null=True, blank=True)
    needs_review = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expiry_date"]

    def __str__(self):
        return f"{self.get_cert_type_display()} – {self.property} – expires {self.expiry_date}"

    @builtins.property
    def days_left(self):
        return (self.expiry_date - timezone.localdate()).days

    @builtins.property
    def window_opens(self):
        return self.expiry_date - timedelta(days=settings.RENEWAL_WINDOW_DAYS)

    @builtins.property
    def status(self):
        d = self.days_left
        if d < 0:
            return "expired"
        if d <= settings.RENEWAL_WINDOW_DAYS:
            return "due"
        if d <= settings.FIRST_REMINDER_DAYS + 30:
            return "soon"
        return "ok"

    @classmethod
    def next_expiry(cls, cert_type, old_expiry, check_date):
        """
        UK gas rule (Gas Safety (Installation and Use) (Amendment) Regs 2018):
        if the check is done within 2 months before the old expiry,
        the new certificate keeps the old anniversary date.
        """
        months = cls.VALIDITY_MONTHS.get(cert_type, 12)
        if (
            cert_type == "gas"
            and old_expiry
            and old_expiry - timedelta(days=settings.RENEWAL_WINDOW_DAYS) <= check_date <= old_expiry
        ):
            return add_months(old_expiry, months)
        return add_months(check_date, months)


class Engineer(models.Model):
    user = models.OneToOneField(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="engineer"
    )
    name = models.CharField(max_length=200)
    company = models.CharField(max_length=200, blank=True)
    email = models.EmailField()
    phone = models.CharField(max_length=30, blank=True)
    gas_safe_number = models.CharField(max_length=20)
    # Comma-separated outward codes or areas they cover, e.g. "M14,M20,M21" or "M,SK"
    coverage = models.CharField(
        max_length=500, help_text="Postcode districts or areas, comma separated, e.g. M14,M20,SK"
    )
    price_pence = models.PositiveIntegerField(default=7500)
    max_jobs_per_day = models.PositiveSmallIntegerField(default=5)
    works_weekends = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    # Token for the no-password engineer portal link
    portal_token = models.CharField(max_length=64, default=_token, unique=True)

    def __str__(self):
        return f"{self.name} ({self.company})" if self.company else self.name

    def coverage_list(self):
        return [c.strip().upper().replace(" ", "") for c in self.coverage.split(",") if c.strip()]

    def covers(self, prop):
        codes = self.coverage_list()
        return prop.outward_code in codes or prop.postcode_area in codes

    def jobs_on(self, day):
        return self.bookings.filter(
            scheduled_date=day, status__in=[Booking.OFFERED, Booking.CONFIRMED]
        ).count()

    def portal_url(self):
        return settings.SITE_URL + reverse("engineer_portal", args=[self.portal_token])


class Booking(models.Model):
    OFFERED = "offered"        # sent to engineer, waiting for them to accept
    CONFIRMED = "confirmed"    # engineer accepted, slot fixed
    COMPLETED = "completed"    # new certificate uploaded
    DECLINED = "declined"      # engineer said no – system re-offers to someone else
    CANCELLED = "cancelled"
    STATUSES = [
        (OFFERED, "Offered to engineer"),
        (CONFIRMED, "Confirmed"),
        (COMPLETED, "Completed"),
        (DECLINED, "Declined"),
        (CANCELLED, "Cancelled"),
    ]

    certificate = models.ForeignKey(Certificate, on_delete=models.CASCADE, related_name="bookings")
    engineer = models.ForeignKey(Engineer, on_delete=models.PROTECT, related_name="bookings")
    scheduled_date = models.DateField()
    slot = models.CharField(
        max_length=10, choices=[("am", "8am–12pm"), ("pm", "12pm–5pm")], default="am"
    )
    status = models.CharField(max_length=12, choices=STATUSES, default=OFFERED)
    price_pence = models.PositiveIntegerField()
    fee_pence = models.PositiveIntegerField()
    new_certificate = models.OneToOneField(
        Certificate, on_delete=models.SET_NULL, null=True, blank=True, related_name="from_booking"
    )
    notes = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["scheduled_date", "slot"]

    def __str__(self):
        return f"{self.certificate.property} with {self.engineer} on {self.scheduled_date}"

    @builtins.property
    def price_display(self):
        return f"£{(self.price_pence + self.fee_pence) / 100:.2f}"


class Reminder(models.Model):
    """Log of every message sent, so we never send the same reminder twice."""

    KINDS = [
        ("first", "First reminder"),
        ("booked", "Booking confirmation"),
        ("escalate", "Not booked – escalation"),
        ("expired", "Expired warning"),
        ("own_engineer", "Reminder to landlord's own engineer"),
        ("completed", "New certificate issued"),
    ]
    certificate = models.ForeignKey(Certificate, on_delete=models.CASCADE, related_name="reminders")
    kind = models.CharField(max_length=20, choices=KINDS)
    channel = models.CharField(max_length=10, choices=[("email", "Email"), ("sms", "SMS")])
    recipient = models.CharField(max_length=200)
    body = models.TextField()
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-sent_at"]


class LandlordAction(models.Model):
    """One-tap links in reminder texts: 'Book it' or 'I use my own engineer'."""

    certificate = models.ForeignKey(Certificate, on_delete=models.CASCADE, related_name="actions")
    token = models.CharField(max_length=64, default=_token, unique=True)
    used_at = models.DateTimeField(null=True, blank=True)
    choice = models.CharField(max_length=20, blank=True)

    def url(self):
        return settings.SITE_URL + reverse("landlord_action", args=[self.token])
