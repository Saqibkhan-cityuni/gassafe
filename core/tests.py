import io
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Agency, Booking, Certificate, Engineer, LandlordAction, Landlord, Property
from .services import arthur, scheduler
from .services.extractor import extract
from .utils import add_months


def make_cert_pdf(postcode="M14 5AB", address="12 Beech Road", inspected="05/01/2026", due="04/01/2027"):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    y = 800
    for line in ["Landlord Gas Safety Record (CP12)", "Landlord address: 1 Office Park, Leeds LS1 4AP",
                 "Installation address:", f"{address}, Manchester {postcode}",
                 "Engineer name: Dan Morris", "Gas Safe registration number: 512345",
                 f"Date of inspection: {inspected}", f"Next safety check due by: {due}"]:
        c.drawString(60, y, line)
        y -= 22
    c.save()
    return buf.getvalue()


@override_settings(ANTHROPIC_API_KEY="", ARTHUR_MOCK=True)
class Base(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = User.objects.create_user("agent", "a@example.com", "pw-123456789")
        self.agency = Agency.objects.create(name="Test Lets", email="office@example.com")
        self.agency.users.add(self.user)
        self.landlord = Landlord.objects.create(agency=self.agency, name="Sam", email="sam@example.com",
                                                phone="07700900000")
        self.prop = Property.objects.create(agency=self.agency, landlord=self.landlord,
                                            address_line1="12 Beech Road", postcode="M14 5AB")
        self.eng = Engineer.objects.create(name="Dan Morris", email="dan@example.com",
                                           gas_safe_number="512345", coverage="M14,M20", price_pence=7000)

    def cert(self, days):
        return Certificate.objects.create(property=self.prop, cert_type="gas",
                                          expiry_date=self.today + timedelta(days=days))


class RulesTests(TestCase):
    def test_add_months_clamps(self):
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))

    def test_early_renewal_keeps_anniversary(self):
        old = date(2027, 3, 1)
        self.assertEqual(Certificate.next_expiry("gas", old, date(2027, 1, 15)), date(2028, 3, 1))

    def test_too_early_resets_date(self):
        old = date(2027, 3, 1)
        self.assertEqual(Certificate.next_expiry("gas", old, date(2026, 11, 1)), date(2027, 11, 1))


class ExtractorTests(TestCase):
    @override_settings(ANTHROPIC_API_KEY="")
    def test_reads_typed_pdf(self):
        ex = extract(make_cert_pdf(), "cert.pdf")
        self.assertEqual(ex.postcode, "M14 5AB")
        self.assertEqual(ex.expiry_date, date(2027, 1, 4))
        self.assertEqual(ex.issue_date, date(2026, 1, 5))
        self.assertEqual(ex.gas_safe_number, "512345")
        self.assertEqual(ex.address_line1, "12 Beech Road")
        self.assertFalse(ex.needs_review)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_photo_without_key_needs_review(self):
        ex = extract(b"\xff\xd8fake", "photo.jpg")
        self.assertTrue(ex.needs_review)


class SchedulerTests(Base):
    def test_far_away_does_nothing(self):
        self.cert(200)
        r = scheduler.run_daily()
        self.assertEqual((r.reminders, r.offers), (0, 0))

    def test_reminder_then_booking(self):
        c = self.cert(65)  # inside reminder period, before window
        r = scheduler.run_daily()
        self.assertEqual(r.reminders, 1)
        self.assertEqual(r.offers, 0)
        self.assertTrue(LandlordAction.objects.filter(certificate=c).exists())
        # running again doesn't double-send
        self.assertEqual(scheduler.run_daily().reminders, 0)

    def test_window_open_books_engineer_inside_window(self):
        c = self.cert(40)
        scheduler.run_daily()
        b = Booking.objects.get(certificate=c)
        self.assertEqual(b.engineer, self.eng)
        self.assertGreaterEqual(b.scheduled_date, c.window_opens)
        self.assertLessEqual(b.scheduled_date, c.expiry_date)
        self.assertLess(b.scheduled_date.weekday(), 5)
        self.assertTrue(any("New gas safety job" in m.subject for m in mail.outbox))

    def test_own_engineer_not_booked(self):
        self.prop.own_engineer = True
        self.prop.save()
        self.cert(40)
        scheduler.run_daily()
        self.assertFalse(Booking.objects.exists())

    def test_no_engineer_reported(self):
        self.eng.coverage = "LS1"
        self.eng.save()
        self.cert(40)
        r = scheduler.run_daily()
        self.assertEqual(len(r.unmatched), 1)

    def test_capacity_respected(self):
        self.eng.max_jobs_per_day = 1
        self.eng.save()
        others = []
        for i in range(3):
            p = Property.objects.create(agency=self.agency, address_line1=f"{i} Road", postcode="M14 6LT")
            others.append(Certificate.objects.create(property=p, expiry_date=self.today + timedelta(days=40)))
        scheduler.run_daily()
        dates = list(Booking.objects.values_list("scheduled_date", flat=True))
        self.assertEqual(len(dates), len(set(dates)))

    def test_stale_offer_goes_to_next_engineer(self):
        eng2 = Engineer.objects.create(name="Leah", email="l@example.com", gas_safe_number="523456",
                                       coverage="M", price_pence=9000)
        c = self.cert(40)
        scheduler.run_daily()
        b = Booking.objects.get(certificate=c)
        Booking.objects.filter(pk=b.pk).update(created=timezone.now() - timedelta(days=3))
        r = scheduler.run_daily()
        self.assertEqual(r.reoffers, 1)
        self.assertEqual(Booking.objects.get(certificate=c, status=Booking.OFFERED).engineer, eng2)

    def test_escalation_and_expiry(self):
        self.eng.active = False
        self.eng.save()
        self.cert(-3)
        r = scheduler.run_daily()
        self.assertEqual(r.expired, 1)

    def test_completion_creates_new_cert_with_same_anniversary(self):
        c = self.cert(30)
        scheduler.run_daily()
        b = Booking.objects.get(certificate=c)
        b.status = Booking.CONFIRMED
        b.save()
        check = c.expiry_date - timedelta(days=20)
        pdf = make_cert_pdf(inspected=check.strftime("%d/%m/%Y"), due="01/01/2000")
        new = scheduler.complete_booking(b, pdf, "new.pdf")
        self.assertEqual(new.expiry_date, add_months(c.expiry_date, 12))
        self.assertTrue(new.needs_review)  # printed date disagreed with the rules
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.COMPLETED)
        # nothing more to do for this property
        r = scheduler.run_daily()
        self.assertEqual(r.offers, 0)


class ViewTests(Base):
    def test_public_pages(self):
        for name in ["home", "signup", "login", "engineer_signup"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_signup_creates_agency(self):
        resp = self.client.post(reverse("signup"), {
            "username": "newagent", "email": "n@example.com", "agency_name": "New Lets",
            "password1": "a-Long-pass-9876", "password2": "a-Long-pass-9876"})
        self.assertRedirects(resp, reverse("dashboard"))
        self.assertTrue(Agency.objects.filter(name="New Lets").exists())

    def test_dashboard_and_arthur_mock_import(self):
        self.client.force_login(self.user)
        self.client.post(reverse("arthur_connect"), {"entity_id": "123"})
        self.assertEqual(self.agency.properties.filter(source="arthur").count(), 24)
        resp = self.client.get(reverse("dashboard"))
        self.assertContains(resp, "Gas certificates")

    def test_other_agency_cannot_see_property(self):
        other = User.objects.create_user("x", "x@example.com", "pw-123456789")
        a2 = Agency.objects.create(name="Other", email="o@example.com")
        a2.users.add(other)
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("property_detail", args=[self.prop.pk])).status_code, 404)

    def test_bulk_upload_reads_pdf(self):
        self.client.force_login(self.user)
        f = SimpleUploadedFile("cp12.pdf", make_cert_pdf(), content_type="application/pdf")
        resp = self.client.post(reverse("upload"), {"files": [f]})
        self.assertContains(resp, "Imported")
        c = Certificate.objects.get(property=self.prop)
        self.assertEqual(c.expiry_date, date(2027, 1, 4))

    def test_engineer_accepts_and_completes(self):
        c = self.cert(30)
        scheduler.run_daily()
        b = Booking.objects.get(certificate=c)
        url = reverse("engineer_portal", args=[self.eng.portal_token])
        self.client.post(url, {"booking": b.id, "action": "accept"})
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.CONFIRMED)
        f = SimpleUploadedFile("new.pdf", make_cert_pdf(inspected=self.today.strftime("%d/%m/%Y"), due="x"))
        self.client.post(reverse("engineer_complete", args=[self.eng.portal_token, b.id]), {"certificate": f})
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.COMPLETED)

    def test_landlord_opts_for_own_engineer_cancels_booking(self):
        c = self.cert(40)
        scheduler.run_daily()
        action = LandlordAction.objects.get(certificate=c)
        self.client.post(reverse("landlord_action", args=[action.token]),
                         {"choice": "own", "engineer_email": "mine@example.com"})
        self.prop.refresh_from_db()
        self.assertTrue(self.prop.own_engineer)
        self.assertFalse(Booking.objects.filter(certificate=c, status__in=scheduler.ACTIVE).exists())


class ArthurMappingTests(TestCase):
    def test_map_certificate_variants(self):
        m = arthur._map_certificate({"id": 9, "type": {"name": "Gas Safety"}, "expiry_date": "2027-02-01"})
        self.assertEqual(m["cert_type"], "gas")
        self.assertEqual(m["expiry_date"], date(2027, 2, 1))
        self.assertIsNone(arthur._map_certificate({"id": 1, "type": "Legionella", "expiry_date": "2027-01-01"}))

    @override_settings(ARTHUR_MOCK=False, ARTHUR_CLIENT_ID="id", ARTHUR_CLIENT_SECRET="s")
    def test_real_client_sends_entity_header_and_pages(self):
        agency = Agency.objects.create(name="A", email="a@example.com", arthur_entity_id="777",
                                       arthur_access_token="tok",
                                       arthur_token_expires=timezone.now() + timedelta(days=10))
        calls = []

        def fake_get(url, headers, params, timeout):
            calls.append((url, headers, params))
            r = mock.Mock(status_code=200)
            if url.endswith("/properties"):
                r.json.return_value = {"data": [{"id": 5, "address_line_1": "1 A St", "postcode": "m145ab",
                                                 "owner": {"id": 3, "name": "Jo"}}],
                                       "pagination": {"pageCount": 1}}
            else:
                r.json.return_value = {"data": [{"id": 8, "certificate_type": "Gas Safety Certificate",
                                                 "expiry_date": "2027-05-05"}], "pagination": {"pageCount": 1}}
            return r

        with mock.patch("core.services.arthur.requests.get", side_effect=fake_get):
            res = arthur.sync_agency(agency)
        self.assertEqual(res.certificates_created, 1)
        self.assertEqual(calls[0][1]["X-EntityID"], "777")
        self.assertEqual(Property.objects.get(agency=agency).postcode, "M14 5AB")
