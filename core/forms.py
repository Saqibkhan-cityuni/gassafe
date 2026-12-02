from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User

from .models import Certificate, Engineer, Property
from .utils import normalise_postcode


class SignupForm(UserCreationForm):
    agency_name = forms.CharField(label="Agency or business name", max_length=200)
    email = forms.EmailField(label="Work email")
    phone = forms.CharField(max_length=30, required=False)

    class Meta:
        model = User
        fields = ["username", "email"]


class PropertyForm(forms.ModelForm):
    landlord_name = forms.CharField(max_length=200, required=False)
    landlord_email = forms.EmailField(required=False)
    landlord_phone = forms.CharField(max_length=30, required=False)
    gas_expiry = forms.DateField(required=False, label="Gas certificate expiry",
                                 widget=forms.DateInput(attrs={"type": "date"}))

    class Meta:
        model = Property
        fields = ["address_line1", "address_line2", "town", "postcode", "has_gas",
                  "tenant_name", "tenant_phone"]

    def clean_postcode(self):
        return normalise_postcode(self.cleaned_data["postcode"])


class CertificateForm(forms.ModelForm):
    class Meta:
        model = Certificate
        fields = ["cert_type", "issue_date", "expiry_date", "engineer_name", "gas_safe_number", "file"]
        widgets = {"issue_date": forms.DateInput(attrs={"type": "date"}),
                   "expiry_date": forms.DateInput(attrs={"type": "date"})}


class MultiFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultiFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultiFileInput(attrs={"accept": ".pdf,.jpg,.jpeg,.png"}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data]
        return [single(data, initial)]


class BulkUploadForm(forms.Form):
    files = MultiFileField(label="Certificates (PDF or photo)")


class ArthurConnectForm(forms.Form):
    entity_id = forms.CharField(
        label="Arthur Entity ID", max_length=64,
        help_text="In Arthur: Settings → Account. It's sent as X-EntityID on every API call.")


class OwnEngineerForm(forms.Form):
    own_engineer = forms.BooleanField(required=False, label="Landlord uses their own engineer")
    own_engineer_email = forms.EmailField(required=False, label="Their engineer's email (optional)")


class EngineerSignupForm(forms.ModelForm):
    class Meta:
        model = Engineer
        fields = ["name", "company", "email", "phone", "gas_safe_number", "coverage",
                  "price_pence", "max_jobs_per_day", "works_weekends"]
        labels = {"price_pence": "Your price per gas check (pence, e.g. 7500 = £75)",
                  "coverage": "Postcode districts you cover"}

    def clean_gas_safe_number(self):
        n = "".join(ch for ch in self.cleaned_data["gas_safe_number"] if ch.isdigit())
        if not 6 <= len(n) <= 7:
            raise forms.ValidationError("Gas Safe numbers are 6 or 7 digits.")
        return n


class CompleteJobForm(forms.Form):
    certificate = forms.FileField(label="New gas safety certificate (PDF or photo)")
    check_date = forms.DateField(required=False, label="Date of check (if not on the certificate)",
                                 widget=forms.DateInput(attrs={"type": "date"}))
