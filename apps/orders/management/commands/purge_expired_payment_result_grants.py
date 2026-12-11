"""Delete safely expired ``PaymentResultGrant`` records."""

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.orders.models import PaymentResultGrant


class Command(BaseCommand):
    help = (
        'Delete PaymentResultGrant records whose expiry time has already passed. '
        'Active grants (and revoked-but-not-yet-expired grants) are never deleted.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Report how many expired grants would be deleted without deleting.',
        )

    def handle(self, *args, **options):
        now = timezone.now()
        expired = PaymentResultGrant.objects.filter(expires_at__lt=now)
        expired_count = expired.count()

        if options['dry_run']:
            self.stdout.write(
                f'[dry-run] {expired_count} expired payment result grant(s) '
                'would be deleted.'
            )
            return

        deleted_count, _ = expired.delete()
        self.stdout.write(
            f'{deleted_count} expired payment result grant(s) deleted.'
        )
