from django.core.management.base import BaseCommand

from inventory.services import expire_reservations


class Command(BaseCommand):
    help = "Mark expired PENDING reservations as RELEASED (same as GET /api/cron/expire)."

    def handle(self, *args, **options):
        count = expire_reservations()
        self.stdout.write(self.style.SUCCESS(f"Released {count} expired reservation(s)"))
