from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.orders.coupon_accounting import expire_due
from apps.orders.models import CouponReservation, DirectPayment, Order, PaymentSession
from apps.orders.reconciliation import (
    expire_stale_unverified_session,
    reconcile_pending_direct_payment,
    reconcile_pending_direct_payments,
    reconcile_pending_sessions,
)


class Command(BaseCommand):
    help = (
        'Automatically check pending SnappPay/TorobPay payments via Get Payment Status, '
        'apply the configured stale-session policy, and expire due coupon reservations.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--min-age',
            type=int,
            default=None,
            help='Minimum age in minutes before querying a pending payment (default: setting).',
        )
        parser.add_argument(
            '--max-age',
            type=int,
            default=None,
            help='Maximum lookback age in minutes for pending payments (default: setting).',
        )
        parser.add_argument(
            '--expire-after',
            type=int,
            default=None,
            help=(
                'Treat unresolved payments as stale after this many minutes; 0 uses '
                'PAYMENT_SESSION_EXPIRY_MINUTES.'
            ),
        )
        parser.add_argument(
            '--include-sep',
            action='store_true',
            help=(
                'Apply the configured stale-session policy to SEP PaymentSessions '
                'as well. Without authoritative evidence they stay PENDING.'
            ),
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=100,
            help='Maximum number of sessions/payments to inspect per run (default: 100).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Only report candidate records without calling gateways or changing the database.',
        )

    def handle(self, *args, **options):
        now = timezone.now()
        dry_run = options['dry_run']
        batch_size = max(1, int(options['batch_size'] or 100))

        min_age = options['min_age']
        if min_age is None:
            min_age = settings.PAYMENT_RECONCILIATION_MIN_AGE_MINUTES
        min_age = max(0, int(min_age))

        max_age = options['max_age']
        if max_age is None:
            max_age = settings.PAYMENT_RECONCILIATION_MAX_AGE_MINUTES
        max_age = max(int(max_age), min_age)

        configured_expiry = getattr(settings, 'PAYMENT_SESSION_EXPIRY_MINUTES', 60)
        expire_after = options['expire_after']
        if expire_after is None:
            expire_after = configured_expiry
        if isinstance(expire_after, bool) or expire_after < 0:
            raise ValueError('--expire-after must be 0 or a positive integer.')

        session_stats = reconcile_pending_sessions(
            batch_size=batch_size,
            min_age_minutes=min_age,
            max_age_minutes=max_age,
            expire_after_minutes=expire_after,
            dry_run=dry_run,
            now=now,
        )
        direct_stats = reconcile_pending_direct_payments(
            batch_size=batch_size,
            min_age_minutes=min_age,
            max_age_minutes=max_age,
            expire_after_minutes=expire_after,
            dry_run=dry_run,
            now=now,
        )

        if dry_run:
            self.stdout.write(
                f'[DRY-RUN] PaymentSessions: {session_stats["checked"]} candidate(s); '
                f'DirectPayments: {direct_stats["checked"]} candidate(s).'
            )

        sep_checked = 0
        sep_expired = 0
        sep_retained = 0
        sep_evidence_required = 0
        sep_conflicts = 0
        sep_direct_failed = 0

        if options['include_sep']:
            sep_ids = list(
                PaymentSession.objects.filter(
                    status=PaymentSession.Status.PENDING,
                    payment_method=Order.PaymentMethod.SEP,
                    created_at__lte=now,
                )
                .order_by('created_at')
                .values_list('pk', flat=True)[:batch_size]
            )
            sep_direct_ids = list(
                DirectPayment.objects.filter(
                    status=DirectPayment.Status.PENDING,
                    payment_method=Order.PaymentMethod.SEP,
                    created_at__lte=now,
                )
                .order_by('created_at')
                .values_list('pk', flat=True)[:batch_size]
            )
            sep_checked = len(sep_ids)
            policy = settings.STALE_UNVERIFIED_SESSION_POLICY
            if dry_run:
                self.stdout.write(
                    f'[DRY-RUN] SEP PaymentSessions: {sep_checked} candidate(s) '
                    f'under policy {policy!r}; SEP DirectPayments: '
                    f'{len(sep_direct_ids)} candidate(s).'
                )
            else:
                for session_id in sep_ids:
                    try:
                        outcome = expire_stale_unverified_session(
                            session_id,
                            policy=policy,
                            actor_label='check_pending_payments',
                            expire_after_minutes=expire_after,
                            now=now,
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate one session
                        self.stderr.write(
                            self.style.ERROR(
                                f'SEP PaymentSession {session_id} policy failed: {exc}'
                            )
                        )
                        continue
                    if outcome == 'expired_local':
                        sep_expired += 1
                        self.stdout.write(
                            self.style.WARNING(
                                f'PaymentSession {session_id} -> FAILED '
                                '(stale policy expire_local).'
                            )
                        )
                    elif outcome == 'retained':
                        sep_retained += 1
                    elif outcome == 'evidence_required':
                        sep_evidence_required += 1
                    elif outcome in {
                        'reservation_conflict',
                        'linked_order',
                        'verified_evidence',
                    }:
                        sep_conflicts += 1

                if expire_after != 0:
                    for payment_id in sep_direct_ids:
                        payment = DirectPayment.objects.filter(pk=payment_id).first()
                        if payment is None:
                            continue
                        try:
                            outcome, _, _ = reconcile_pending_direct_payment(
                                payment,
                                allow_pending_verify=False,
                                expire_after_minutes=expire_after,
                            )
                        except Exception as exc:  # noqa: BLE001 - isolate one payment
                            self.stderr.write(
                                self.style.ERROR(
                                    f'SEP DirectPayment {payment_id} policy failed: {exc}'
                                )
                            )
                            continue
                        if outcome == 'failed':
                            sep_direct_failed += 1

        coupon_candidates = 0
        coupon_expired = 0
        coupon_skipped = 0
        coupon_cases = 0
        coupon_errors = 0

        if dry_run:
            coupon_candidates = CouponReservation.objects.filter(
                status=CouponReservation.Status.RESERVED,
                is_accounting_authority=True,
                counted_in_used_count=False,
                grace_until__isnull=False,
                grace_until__lte=now,
            ).count()
            self.stdout.write(
                f'[DRY-RUN] CouponReservations due for expiry: {coupon_candidates} candidate(s).'
            )
        else:
            report = expire_due(
                now=now,
                batch_size=settings.COUPON_RESERVATION_EXPIRY_BATCH_LIMIT,
            )
            coupon_expired = report.expired
            coupon_skipped = report.skipped
            coupon_cases = report.cases
            coupon_errors = len(report.errors)

        self.stdout.write(
            'Summary: '
            f'sessions(checked={session_stats["checked"]}, '
            f'completed={session_stats["completed"]}, '
            f'failed={session_stats["failed"]}, '
            f'pending={session_stats["pending"]}, '
            f'review={session_stats["review"]}, '
            f'errors={session_stats["errors"]}); '
            f'direct(checked={direct_stats["checked"]}, '
            f'completed={direct_stats["completed"]}, '
            f'failed={direct_stats["failed"]}, '
            f'pending={direct_stats["pending"]}, '
            f'errors={direct_stats["errors"]}); '
            f'sep(checked={sep_checked}, expired={sep_expired}, '
            f'retained={sep_retained}, evidence_required={sep_evidence_required}, '
            f'conflicts={sep_conflicts}, direct_failed={sep_direct_failed}); '
            f'coupon(expired={coupon_expired}, skipped={coupon_skipped}, '
            f'cases={coupon_cases}, errors={coupon_errors}, '
            f'dry_run_candidates={coupon_candidates})'
        )
