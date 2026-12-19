from django.core.management.base import BaseCommand

from stocks.snapshots import publish_snapshots


class Command(BaseCommand):
    help = "Publish Home and industry rankings from the existing market data."

    def handle(self, *args, **options):
        count = publish_snapshots()
        self.stdout.write(self.style.SUCCESS(f"Published {count} market snapshots."))
