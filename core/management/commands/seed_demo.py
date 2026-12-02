from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from core.models import Agency, Engineer
from core.services import arthur


class Command(BaseCommand):
    help = "Create a demo agency (login demo / demo-pass-123), three engineers and sample Arthur data."

    def handle(self, *args, **opts):
        user, created = User.objects.get_or_create(username="demo", defaults={"email": "demo@example.com"})
        if created:
            user.set_password("demo-pass-123")
            user.save()
        if not User.objects.filter(is_superuser=True).exists():
            User.objects.create_superuser("admin", "admin@example.com", "admin-pass-123")
        agency, _ = Agency.objects.get_or_create(
            name="Southside Lettings", defaults={"email": "office@example.com", "arthur_entity_id": "DEMO"})
        agency.users.add(user)
        engineers = [
            ("Dan Morris", "Morris Heating", "dan@example.com", "07700900201", "512345", "M14,M20,M21", 7000),
            ("Leah Brooks", "Brooks Gas Services", "leah@example.com", "07700900202", "523456", "M19,M20,M14", 7500),
            ("Tom Ahmed", "Ahmed Plumbing", "tom@example.com", "07700900203", "534567", "M", 8000),
        ]
        for name, co, email, phone, gs, cov, price in engineers:
            Engineer.objects.get_or_create(gas_safe_number=gs, defaults=dict(
                name=name, company=co, email=email, phone=phone, coverage=cov, price_pence=price))
        res = arthur.sync_agency(agency)
        self.stdout.write(self.style.SUCCESS(f"Demo ready. Imported {res}."))
        self.stdout.write("Log in at /login/ as  demo / demo-pass-123   (admin: admin / admin-pass-123)")
        for e in Engineer.objects.all():
            self.stdout.write(f"Engineer portal for {e.name}: /e/{e.portal_token}/")
