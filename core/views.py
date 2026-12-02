import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .forms import (ArthurConnectForm, BulkUploadForm, CertificateForm, CompleteJobForm,
                    EngineerSignupForm, OwnEngineerForm, PropertyForm, SignupForm)
from .models import Agency, Booking, Certificate, Engineer, Landlord, LandlordAction, Property
from .services import arthur, scheduler
from .services.extractor import extract


def _agency(request) -> Agency:
    agency = request.user.agencies.first()
    if not agency:
        raise Http404("No agency linked to this account.")
    return agency


# ---------------------------------------------------------------- public

def home(request):
    return render(request, "core/home.html", {
        "fee": settings.BOOKING_FEE_PENCE / 100,
        "price": (settings.DEFAULT_JOB_PRICE_PENCE + settings.BOOKING_FEE_PENCE) / 100,
    })


def signup(request):
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = form.save()
            user.email = form.cleaned_data["email"]
            user.save()
            agency = Agency.objects.create(name=form.cleaned_data["agency_name"],
                                           email=form.cleaned_data["email"],
                                           phone=form.cleaned_data["phone"])
            agency.users.add(user)
        login(request, user)
        messages.success(request, "Welcome! Connect Arthur or upload your certificates to get started.")
        return redirect("dashboard")
    return render(request, "core/signup.html", {"form": form})


def engineer_signup(request):
    form = EngineerSignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        eng = form.save(commit=False)
        eng.active = False  # you check their Gas Safe number before switching them on
        eng.save()
        return render(request, "core/engineer_thanks.html", {"engineer": eng})
    return render(request, "core/engineer_signup.html", {"form": form})


# ---------------------------------------------------------------- agency dashboard

@login_required
def dashboard(request):
    agency = _agency(request)
    certs = [c for c in scheduler.latest_gas_certificates() if c.property.agency_id == agency.id]
    counts = {"expired": 0, "due": 0, "soon": 0, "ok": 0}
    for c in certs:
        counts[c.status] += 1
    status_filter = request.GET.get("status")
    if status_filter in counts:
        certs = [c for c in certs if c.status == status_filter]
    bookings = {b.certificate_id: b for b in Booking.objects.filter(
        certificate__in=certs, status__in=[Booking.OFFERED, Booking.CONFIRMED, Booking.COMPLETED])}
    rows = [(c, bookings.get(c.id)) for c in certs]
    no_cert = agency.properties.filter(has_gas=True).exclude(certificates__cert_type="gas")
    upcoming = (Booking.objects.filter(certificate__property__agency=agency,
                                       status__in=[Booking.OFFERED, Booking.CONFIRMED],
                                       scheduled_date__gte=timezone.localdate())
                .select_related("certificate__property", "engineer")[:8])
    review = Certificate.objects.filter(property__agency=agency, needs_review=True).count()
    return render(request, "core/dashboard.html", {
        "agency": agency, "rows": rows, "counts": counts, "total": sum(counts.values()),
        "status_filter": status_filter, "no_cert": no_cert, "upcoming": upcoming,
        "review": review, "mock": settings.ARTHUR_MOCK,
    })


@login_required
def property_add(request):
    agency = _agency(request)
    form = PropertyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        prop = form.save(commit=False)
        prop.agency = agency
        if form.cleaned_data["landlord_name"]:
            prop.landlord = Landlord.objects.create(
                agency=agency, name=form.cleaned_data["landlord_name"],
                email=form.cleaned_data["landlord_email"], phone=form.cleaned_data["landlord_phone"])
        prop.save()
        if form.cleaned_data["gas_expiry"]:
            Certificate.objects.create(property=prop, cert_type="gas",
                                       expiry_date=form.cleaned_data["gas_expiry"])
        messages.success(request, f"Added {prop}.")
        return redirect(prop)
    return render(request, "core/property_form.html", {"form": form})


@login_required
def property_detail(request, pk):
    agency = _agency(request)
    prop = get_object_or_404(Property, pk=pk, agency=agency)
    cert_form = CertificateForm(prefix="c")
    own_form = OwnEngineerForm(prefix="o", initial={"own_engineer": prop.own_engineer,
                                                    "own_engineer_email": prop.own_engineer_email})
    if request.method == "POST":
        if "add_cert" in request.POST:
            cert_form = CertificateForm(request.POST, request.FILES, prefix="c")
            if cert_form.is_valid():
                c = cert_form.save(commit=False)
                c.property = prop
                c.save()
                messages.success(request, "Certificate added.")
                return redirect(prop)
        elif "own_engineer" in request.POST or "save_own" in request.POST:
            own_form = OwnEngineerForm(request.POST, prefix="o")
            if own_form.is_valid():
                prop.own_engineer = own_form.cleaned_data["own_engineer"]
                prop.own_engineer_email = own_form.cleaned_data["own_engineer_email"]
                prop.save()
                messages.success(request, "Saved.")
                return redirect(prop)
    certs = prop.certificates.all().order_by("-expiry_date")
    return render(request, "core/property_detail.html", {
        "prop": prop, "certs": certs, "cert_form": cert_form, "own_form": own_form,
        "bookings": Booking.objects.filter(certificate__property=prop).select_related("engineer"),
        "reminders": [r for c in certs for r in c.reminders.all()][:20],
    })


@login_required
def upload(request):
    """Bulk upload: AI reads each certificate, matches or creates the property."""
    agency = _agency(request)
    form = BulkUploadForm(request.POST or None, request.FILES or None)
    results = []
    if request.method == "POST" and form.is_valid():
        for f in form.cleaned_data["files"]:
            data = f.read()
            ex = extract(data, f.name)
            if not ex.postcode or not ex.expiry_date:
                results.append({"name": f.name, "ok": False, "ex": ex})
                continue
            prop = (agency.properties.filter(postcode=ex.postcode,
                                             address_line1__iexact=ex.address_line1).first()
                    or (agency.properties.filter(postcode=ex.postcode).count() == 1
                        and agency.properties.get(postcode=ex.postcode))
                    or None)
            created = False
            if not prop:
                prop = Property.objects.create(agency=agency, postcode=ex.postcode,
                                               address_line1=ex.address_line1 or "Address to confirm",
                                               source="upload")
                created = True
            cert = Certificate(property=prop, cert_type=ex.cert_type, issue_date=ex.issue_date,
                               expiry_date=ex.expiry_date, engineer_name=ex.engineer_name,
                               gas_safe_number=ex.gas_safe_number, source="upload",
                               extraction_confidence=ex.confidence, needs_review=ex.needs_review)
            cert.file.save(f.name, ContentFile(data), save=False)
            cert.save()
            results.append({"name": f.name, "ok": True, "ex": ex, "prop": prop, "created": created})
    return render(request, "core/upload.html", {"form": form, "results": results})


@login_required
def review(request):
    agency = _agency(request)
    if request.method == "POST":
        cert = get_object_or_404(Certificate, pk=request.POST.get("id"), property__agency=agency)
        expiry = request.POST.get("expiry_date")
        if expiry:
            cert.expiry_date = expiry
        cert.needs_review = False
        cert.save()
        messages.success(request, "Certificate confirmed.")
        return redirect("review")
    certs = Certificate.objects.filter(property__agency=agency, needs_review=True).select_related("property")
    return render(request, "core/review.html", {"certs": certs})


# ---------------------------------------------------------------- Arthur

@login_required
def arthur_connect(request):
    agency = _agency(request)
    form = ArthurConnectForm(request.POST or None, initial={"entity_id": agency.arthur_entity_id})
    if request.method == "POST" and form.is_valid():
        agency.arthur_entity_id = form.cleaned_data["entity_id"]
        agency.save()
        if settings.ARTHUR_MOCK:
            res = arthur.sync_agency(agency)
            messages.success(request, f"Demo mode: imported sample data – {res}.")
            return redirect("dashboard")
        state = secrets.token_urlsafe(16)
        request.session["arthur_state"] = state
        return redirect(arthur.authorize_url(state, _arthur_redirect(request)))
    return render(request, "core/arthur_connect.html", {"form": form, "agency": agency,
                                                        "mock": settings.ARTHUR_MOCK})


def _arthur_redirect(request):
    return request.build_absolute_uri(reverse("arthur_callback"))


@login_required
def arthur_callback(request):
    agency = _agency(request)
    if request.GET.get("state") != request.session.pop("arthur_state", None):
        return HttpResponseForbidden("State mismatch – please try connecting again.")
    if "error" in request.GET:
        messages.error(request, f"Arthur said: {request.GET.get('error_description') or request.GET['error']}")
        return redirect("arthur_connect")
    try:
        arthur.exchange_code(agency, request.GET["code"], _arthur_redirect(request))
        res = arthur.sync_agency(agency)
        messages.success(request, f"Connected to Arthur. Imported {res}.")
    except arthur.ArthurError as e:
        messages.error(request, str(e))
    return redirect("dashboard")


@login_required
@require_POST
def arthur_sync(request):
    agency = _agency(request)
    try:
        res = arthur.sync_agency(agency)
        messages.success(request, f"Synced: {res}.")
    except arthur.ArthurError as e:
        messages.error(request, str(e))
    return redirect("dashboard")


@login_required
@require_POST
def run_now(request):
    """Run today's reminders and bookings straight away (handy for demos)."""
    if not (settings.DEBUG or request.user.is_staff):
        return HttpResponseForbidden()
    report = scheduler.run_daily()
    messages.success(request, f"Engine ran: {report}")
    return redirect("dashboard")


# ---------------------------------------------------------------- engineer portal (no password, secret link)

def engineer_portal(request, token):
    eng = get_object_or_404(Engineer, portal_token=token)
    if request.method == "POST":
        booking = get_object_or_404(Booking, pk=request.POST.get("booking"), engineer=eng)
        action = request.POST.get("action")
        if action == "accept" and booking.status == Booking.OFFERED:
            booking.status = Booking.CONFIRMED
            booking.save()
            messages.success(request, "Job accepted – it's in your diary.")
        elif action == "decline" and booking.status in (Booking.OFFERED, Booking.CONFIRMED):
            booking.status = Booking.DECLINED
            booking.save()
            tried = booking.certificate.bookings.values_list("engineer_id", flat=True)
            scheduler.offer_job(booking.certificate, exclude=list(tried))
            messages.info(request, "No problem – we've offered it to someone else.")
        return redirect("engineer_portal", token=token)
    jobs = eng.bookings.filter(status__in=[Booking.OFFERED, Booking.CONFIRMED]).select_related("certificate__property")
    done = eng.bookings.filter(status=Booking.COMPLETED).select_related("certificate__property")[:10]
    earned = sum(b.price_pence for b in eng.bookings.filter(status=Booking.COMPLETED)) / 100
    return render(request, "core/engineer_portal.html",
                  {"eng": eng, "jobs": jobs, "done": done, "earned": earned})


def engineer_complete(request, token, pk):
    eng = get_object_or_404(Engineer, portal_token=token)
    booking = get_object_or_404(Booking, pk=pk, engineer=eng, status=Booking.CONFIRMED)
    form = CompleteJobForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["certificate"]
        new = scheduler.complete_booking(booking, f.read(), f.name, form.cleaned_data["check_date"])
        messages.success(request, f"Thanks! Certificate saved. Next due {new.expiry_date:%d %b %Y}.")
        return redirect("engineer_portal", token=token)
    return render(request, "core/engineer_complete.html", {"eng": eng, "booking": booking, "form": form})


# ---------------------------------------------------------------- landlord one-tap link

def landlord_action(request, token):
    action = get_object_or_404(LandlordAction, token=token)
    cert = action.certificate
    prop = cert.property
    if request.method == "POST" and not action.used_at:
        choice = request.POST.get("choice")
        with transaction.atomic():
            if choice == "own":
                prop.own_engineer = True
                prop.own_engineer_email = request.POST.get("engineer_email", "")[:254]
                prop.save()
                cert.bookings.filter(status__in=[Booking.OFFERED, Booking.CONFIRMED]).update(
                    status=Booking.CANCELLED)
            elif choice == "book":
                prop.own_engineer = False
                prop.save()
                if not scheduler.active_booking(cert) and cert.days_left <= settings.RENEWAL_WINDOW_DAYS:
                    scheduler.offer_job(cert)
            action.choice = choice or ""
            action.used_at = timezone.now()
            action.save()
    return render(request, "core/landlord_action.html", {
        "action": action, "cert": cert, "prop": prop,
        "price": (settings.DEFAULT_JOB_PRICE_PENCE + settings.BOOKING_FEE_PENCE) / 100,
        "booking": scheduler.active_booking(cert),
    })
