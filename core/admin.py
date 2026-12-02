from django.contrib import admin

from .models import Agency, Booking, Certificate, Engineer, Landlord, LandlordAction, Property, Reminder


@admin.register(Agency)
class AgencyAdmin(admin.ModelAdmin):
    list_display = ["name", "email", "arthur_entity_id", "arthur_last_sync"]
    filter_horizontal = ["users"]


@admin.register(Landlord)
class LandlordAdmin(admin.ModelAdmin):
    list_display = ["name", "agency", "email", "phone"]
    search_fields = ["name", "email"]


class CertificateInline(admin.TabularInline):
    model = Certificate
    extra = 0


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ["address_line1", "postcode", "agency", "landlord", "own_engineer", "source"]
    list_filter = ["agency", "source", "own_engineer"]
    search_fields = ["address_line1", "postcode"]
    inlines = [CertificateInline]


@admin.register(Certificate)
class CertificateAdmin(admin.ModelAdmin):
    list_display = ["property", "cert_type", "expiry_date", "source", "needs_review"]
    list_filter = ["cert_type", "needs_review", "source"]


@admin.register(Engineer)
class EngineerAdmin(admin.ModelAdmin):
    list_display = ["name", "company", "gas_safe_number", "coverage", "price_pence", "active"]
    list_filter = ["active"]
    list_editable = ["active"]
    readonly_fields = ["portal_token"]


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ["certificate", "engineer", "scheduled_date", "slot", "status"]
    list_filter = ["status", "engineer"]


@admin.register(Reminder)
class ReminderAdmin(admin.ModelAdmin):
    list_display = ["sent_at", "kind", "channel", "recipient"]
    list_filter = ["kind", "channel"]


admin.site.register(LandlordAction)
admin.site.site_header = "CertMinder admin"
