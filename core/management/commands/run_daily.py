from django.core.management.base import BaseCommand

from core.models import Agency
from core.services import arthur, scheduler


class Command(BaseCommand):
    help = "Daily job: sync Arthur, send reminders, auto-book engineers. Run from cron each morning."

    def add_arguments(self, parser):
        parser.add_argument("--no-sync", action="store_true", help="Skip the Arthur sync step")

    def handle(self, *args, **opts):
        if not opts["no_sync"]:
            for agency in Agency.objects.exclude(arthur_entity_id=""):
                try:
                    self.stdout.write(f"Sync {agency}: {arthur.sync_agency(agency)}")
                except arthur.ArthurError as e:
                    self.stderr.write(f"Sync {agency} failed: {e}")
        report = scheduler.run_daily()
        self.stdout.write(self.style.SUCCESS(str(report)))
