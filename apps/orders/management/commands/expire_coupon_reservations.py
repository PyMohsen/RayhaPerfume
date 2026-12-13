from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.orders.coupon_accounting import expire_due
from apps.orders.models import CouponReservation


class Command(BaseCommand):
    help = (
        'Expire coupon reservations whose grace window elapsed without a completed '
        'or linked payment session.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--limit',
            type=int,
            default=None,
            help='Maximum number of reservations to process (default: setting).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Only count due reservations without changing the database.',
        )

    def handle(self, *args, **options):
        now = timezone.now()
        limit = options['limit']
        if limit is None:
            limit = settings.COUPON_RESERVATION_EXPIRY_BATCH_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            self.stderr.write(self.style.ERROR('--limit must be a positive integer.'))
            return

        if options['dry_run']:
            candidates = CouponReservation.objects.filter(
                status=CouponReservation.Status.RESERVED,
                is_accounting_authority=True,
                counted_in_used_count=False,
                grace_until__isnull=False,
                grace_until__lte=now,
            ).count()
            self.stdout.write(
                f'[DRY-RUN] {candidates} coupon reservation(s) would be processed '
                f'(limit={limit}).'
            )
            self.stdout.write(
                'Summary: expired=0 skipped=0 cases=0 errors=0 '
                f'dry_run_candidates={candidates}'
            )
            return

        report = expire_due(now=now, batch_size=limit)
        for error in report.errors:
            self.stderr.write(
                self.style.ERROR(
                    f'Reservation {error["reservation_id"]} failed: {error["error"]}'
                )
            )
        self.stdout.write(
            'Summary: '
            f'expired={report.expired} skipped={report.skipped} '
            f'cases={report.cases} errors={len(report.errors)}'
        )
