from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from apps.orders.models import DirectPayment, Order, PaymentSession
from apps.orders.views import (
    reconcile_pending_direct_payment,
    reconcile_pending_payment_session,
)


class Command(BaseCommand):
    help = (
        'Automatically check pending SnappPay and TorobPay payments via Get Payment Status '
        'and verify/settle or fail them.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--min-age',
            type=int,
            default=2,
            help='Minimum age in minutes before querying a pending payment (default: 2).',
        )
        parser.add_argument(
            '--max-age',
            type=int,
            default=1440,
            help='Maximum lookback age in minutes for pending payments (default: 1440 = 24h).',
        )
        parser.add_argument(
            '--expire-after',
            type=int,
            default=None,
            help='Expire stale unresolved payments as FAILED after this many minutes; 0 disables (default: setting).',
        )
        parser.add_argument(
            '--include-sep',
            action='store_true',
            help='Also mark stale SEP pending PaymentSessions/DirectPayments as FAILED past --expire-after.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Only report pending records without calling gateways or changing the database.',
        )

    def handle(self, *args, **options):
        now = timezone.now()
        min_age = max(0, options['min_age'])
        max_age = max(min_age, options['max_age'])
        configured_expiry = getattr(settings, 'PAYMENT_SESSION_EXPIRY_MINUTES', 60)
        expire_after = (
            configured_expiry
            if options['expire_after'] is None
            else (options['expire_after'] if options['expire_after'] > 0 else None)
        )
        include_sep = options['include_sep']
        dry_run = options['dry_run']

        older_than = now - timedelta(minutes=min_age)
        newer_than = now - timedelta(minutes=max_age)

        session_qs = (
            PaymentSession.objects.filter(
                status=PaymentSession.Status.PENDING,
                created_at__lte=older_than,
                created_at__gte=newer_than,
            )
            .filter(
                Q(payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token__gt='')
                | Q(payment_method=Order.PaymentMethod.TOROBPAY, torob_payment_token__gt='')
            )
            .order_by('created_at')
        )

        direct_qs = (
            DirectPayment.objects.filter(
                status=DirectPayment.Status.PENDING,
                created_at__lte=older_than,
                created_at__gte=newer_than,
            )
            .filter(
                Q(payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token__gt='')
                | Q(payment_method=Order.PaymentMethod.TOROBPAY, torob_payment_token__gt='')
            )
            .order_by('created_at')
        )

        stats = {
            'sessions_checked': 0,
            'sessions_completed': 0,
            'sessions_failed': 0,
            'sessions_pending': 0,
            'direct_checked': 0,
            'direct_completed': 0,
            'direct_failed': 0,
            'direct_pending': 0,
            'sep_expired': 0,
            'coupon_expired': 0,
        }

        for ps in session_qs:
            stats['sessions_checked'] += 1
            if dry_run:
                self.stdout.write(f'[DRY-RUN] PaymentSession {ps.session_key} ({ps.payment_method})')
                continue
            outcome, order, msg = reconcile_pending_payment_session(
                ps,
                allow_pending_verify=False,
                expire_after_minutes=expire_after,
            )
            if outcome == 'completed' and order:
                stats['sessions_completed'] += 1
                self.stdout.write(
                    self.style.SUCCESS(
                        f'PaymentSession {ps.session_key} -> Order {order.order_number} completed.'
                    )
                )
            elif outcome == 'failed':
                stats['sessions_failed'] += 1
                self.stdout.write(
                    self.style.WARNING(f'PaymentSession {ps.session_key} -> FAILED ({msg})')
                )
            else:
                stats['sessions_pending'] += 1

        for dp in direct_qs:
            stats['direct_checked'] += 1
            if dry_run:
                self.stdout.write(f'[DRY-RUN] DirectPayment {dp.tracking_number} ({dp.payment_method})')
                continue
            outcome, _, msg = reconcile_pending_direct_payment(
                dp,
                allow_pending_verify=False,
                expire_after_minutes=expire_after,
            )
            if outcome == 'completed':
                stats['direct_completed'] += 1
                self.stdout.write(
                    self.style.SUCCESS(f'DirectPayment {dp.tracking_number} -> COMPLETED.')
                )
            elif outcome == 'failed':
                stats['direct_failed'] += 1
                self.stdout.write(
                    self.style.WARNING(f'DirectPayment {dp.tracking_number} -> FAILED ({msg})')
                )
            else:
                stats['direct_pending'] += 1

        if include_sep and expire_after is not None:
            sep_cutoff = now - timedelta(minutes=expire_after)
            sep_sessions = PaymentSession.objects.filter(
                status=PaymentSession.Status.PENDING,
                payment_method=Order.PaymentMethod.SEP,
                created_at__lte=sep_cutoff,
                created_at__gte=newer_than,
            )
            sep_directs = DirectPayment.objects.filter(
                status=DirectPayment.Status.PENDING,
                payment_method=Order.PaymentMethod.SEP,
                created_at__lte=sep_cutoff,
                created_at__gte=newer_than,
            )
            if dry_run:
                stats['sep_expired'] = sep_sessions.count() + sep_directs.count()
            else:
                stats['sep_expired'] = (
                    sep_sessions.update(status=PaymentSession.Status.FAILED, updated_at=now)
                    + sep_directs.update(status=DirectPayment.Status.FAILED, updated_at=now)
                )

        if not dry_run:
            from apps.orders.coupon_accounting import expire_due_reservations
            coupon_expiry = expire_due_reservations(
                limit=settings.COUPON_RESERVATION_EXPIRY_BATCH_LIMIT
            )
            stats['coupon_expired'] = coupon_expiry['expired']
        else:
            stats['coupon_expired'] = 0

        self.stdout.write(
            'Summary: '
            f"sessions(checked={stats['sessions_checked']}, completed={stats['sessions_completed']}, "
            f"failed={stats['sessions_failed']}, pending={stats['sessions_pending']}); "
            f"direct(checked={stats['direct_checked']}, completed={stats['direct_completed']}, "
            f"failed={stats['direct_failed']}, pending={stats['direct_pending']}); "
            f"sep_expired={stats['sep_expired']}; "
            f"coupon_expired={stats['coupon_expired']}"
        )
