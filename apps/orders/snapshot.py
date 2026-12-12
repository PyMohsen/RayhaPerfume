"""CheckoutSnapshot construction and lifecycle services.

This module implements snapshot-only accounting. It does not reserve coupons,
mutate stock, create orders, or call payment providers.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any, Iterable, Mapping

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from .models import CheckoutSnapshot, PaymentSession


HASH_VERSION = 1
SUPPORTED_PAYMENT_METHODS = frozenset({
    'sep',
    'snapppay',
    'torobpay',
})


class SnapshotConflict(ValidationError):
    """Raised when a snapshot request conflicts with existing state."""


class SnapshotValidationError(ValidationError):
    """Raised when snapshot content or canonical hash is invalid."""


def _normalize_text(value: str) -> str:
    if not isinstance(value, str):
        raise SnapshotValidationError('هر مقدار متنی snapshot باید رشته باشد.')
    return ' '.join(unicodedata.normalize('NFC', value).split())


def _normalize_json(value: Any) -> Any:
    """Normalize JSON values and reject ambiguous normalized mapping keys."""
    if isinstance(value, str):
        return _normalize_text(value)
    if value is None:
        return None
    if isinstance(value, bool):
        raise SnapshotValidationError('مقادیر بولی در snapshot کانونیکال مجاز نیستند.')
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        raise SnapshotValidationError('مقادیر اعشاری در snapshot کانونیکال مجاز نیستند.')
    if isinstance(value, Mapping):
        normalized = {}
        original_keys = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise SnapshotValidationError('کلیدهای JSON snapshot باید رشته باشند.')
            normalized_key = _normalize_text(key)
            if not normalized_key:
                raise SnapshotValidationError('کلیدهای خالی snapshot مجاز نیستند.')
            if normalized_key in normalized:
                previous = original_keys[normalized_key]
                raise SnapshotValidationError(
                    f'کلیدهای mapping پس از نرمال‌سازی تداخل دارند: '
                    f'{previous!r} و {key!r} -> {normalized_key!r}'
                )
            normalized[normalized_key] = _normalize_json(item)
            original_keys[normalized_key] = key
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_json(item) for item in value]
    raise SnapshotValidationError(
        f'نوع مقدار پشتیبانی‌شده نیست: {type(value).__name__}'
    )


def _require_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SnapshotValidationError(f'فیلد {field} باید عدد صحیح باشد.')
    if value < minimum:
        raise SnapshotValidationError(f'فیلد {field} نباید کمتر از {minimum} باشد.')
    return value


def validate_canonical_snapshot_content(content: Mapping[str, Any]) -> dict[str, Any]:
    """Reusable strict validator for canonical CheckoutSnapshot content."""
    if not isinstance(content, Mapping):
        raise SnapshotValidationError('محتوای snapshot باید mapping باشد.')

    normalized = _normalize_json(dict(content))

    required = {
        'hash_version', 'currency', 'payment_method', 'address', 'items',
        'total_price_toman', 'discount_amount_toman', 'coupon_discount_toman',
        'shipping_cost_toman', 'final_price_toman', 'coupon',
    }
    missing = sorted(required.difference(normalized))
    if missing:
        raise SnapshotValidationError(
            f'فیلدهای الزامی snapshot absent: {", ".join(missing)}'
        )

    unexpected = sorted(set(normalized).difference(required))
    if unexpected:
        raise SnapshotValidationError(
            f'فیلدهای ناشناخته snapshot: {", ".join(unexpected)}'
        )

    if normalized['hash_version'] != HASH_VERSION:
        raise SnapshotValidationError('نسخه هش snapshot پشتیبانی نمی‌شود.')
    if normalized['currency'] != 'IRR':
        raise SnapshotValidationError('ارز محتوای snapshot باید IRR باشد.')

    payment_method = normalized['payment_method']
    if not isinstance(payment_method, str):
        raise SnapshotValidationError('payment_method باید رشته باشد.')
    if payment_method not in SUPPORTED_PAYMENT_METHODS:
        raise SnapshotValidationError('payment_method پشتیبانی‌شده نیست.')

    address = normalized['address']
    if not isinstance(address, Mapping):
        raise SnapshotValidationError('address snapshot باید mapping باشد.')

    total_price = _require_int(normalized['total_price_toman'], 'total_price_toman')
    discount_amount = _require_int(normalized['discount_amount_toman'], 'discount_amount_toman')
    coupon_discount = _require_int(normalized['coupon_discount_toman'], 'coupon_discount_toman')
    shipping_cost = _require_int(normalized['shipping_cost_toman'], 'shipping_cost_toman')
    final_price = _require_int(normalized['final_price_toman'], 'final_price_toman', minimum=1)

    items = normalized['items']
    if not isinstance(items, list) or not items:
        raise SnapshotValidationError('snapshot باید حداقل یک قلم معتبر داشته باشد.')

    item_identity_fields = {
        'variant_id', 'perfume_name', 'size', 'quantity',
        'price', 'discount_percent',
    }
    normalized_items = []
    seen_line_identities = set()

    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise SnapshotValidationError(f'قلم snapshot شماره {index + 1} نامعتبر است.')
        missing = sorted(item_identity_fields.difference(item))
        if missing:
            raise SnapshotValidationError(
                f'فیلدهای الزامی قلم snapshot absent: {", ".join(missing)}'
            )
        unexpected_item = sorted(set(item).difference(item_identity_fields))
        if unexpected_item:
            raise SnapshotValidationError(
                f'فیلدهای ناشناخته قلم snapshot: {", ".join(unexpected_item)}'
            )

        variant_id = _require_int(item['variant_id'], 'variant_id', minimum=1)
        size = _require_int(item['size'], 'size', minimum=1)
        quantity = _require_int(item['quantity'], 'quantity', minimum=1)
        price = _require_int(item['price'], 'price')
        discount_percent = _require_int(item['discount_percent'], 'discount_percent')
        if discount_percent > 100:
            raise SnapshotValidationError('discount_percent نباید از 100 بیشتر باشد.')

        perfume_name = item['perfume_name']
        if not isinstance(perfume_name, str) or not perfume_name:
            raise SnapshotValidationError('perfume_name باید رشتهٔ غیرخالی باشد.')

        normalized_item = {
            'variant_id': variant_id,
            'perfume_name': perfume_name,
            'size': size,
            'quantity': quantity,
            'price': price,
            'discount_percent': discount_percent,
        }

        # Repository OrderItem identity is order + variant + perfume_name + size
        # + price + discount_percent. Repeated identical snapshot lines are
        # ambiguous and are rejected rather than silently merged.
        line_identity = (
            variant_id,
            perfume_name,
            size,
            price,
            discount_percent,
        )
        if line_identity in seen_line_identities:
            raise SnapshotValidationError('خط تکراری یا معاد در snapshot شناسایی شد.')
        seen_line_identities.add(line_identity)
        normalized_items.append(normalized_item)

    normalized_items.sort(key=lambda item: (
        item['variant_id'], item['size'], item['perfume_name'],
        item['price'], item['discount_percent'], item['quantity'],
    ))

    # Repository semantics:
    # - original total: sum(original_price * quantity)
    # - product discount: sum((price * discount_percent) // 100 * quantity)
    # - coupon discount: supplied separately
    # - final: subtotal - coupon_discount + shipping_cost
    original_total = sum(
        item['price'] * item['quantity']
        for item in normalized_items
    )
    product_discount = sum(
        ((item['price'] * item['discount_percent']) // 100) * item['quantity']
        for item in normalized_items
    )

    if total_price != original_total:
        raise SnapshotValidationError(
            'total_price_toman با مجموع قیمت اصلی اقلام مطابقت ندارد.'
        )
    if discount_amount != product_discount:
        raise SnapshotValidationError(
            'discount_amount_toman با تخفیف محصولات مطابقت ندارد.'
        )

    subtotal = total_price - discount_amount
    if final_price != subtotal - coupon_discount + shipping_cost:
        raise SnapshotValidationError(
            'final_price_toman با فرمول subtotal - coupon + shipping مطابقت ندارد.'
        )

    coupon = normalized['coupon']
    if coupon is not None and not isinstance(coupon, Mapping):
        raise SnapshotValidationError('coupon snapshot باید mapping یا null باشد.')

    result = dict(normalized)
    result['items'] = normalized_items
    return result


def build_canonical_snapshot_content(
    *,
    payment_method: str,
    items: Iterable[Mapping[str, Any]],
    address: Mapping[str, Any] | None,
    total_price_toman: int,
    discount_amount_toman: int,
    coupon_discount_toman: int,
    shipping_cost_toman: int,
    final_price_toman: int,
    coupon: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build versioned canonical JSON content using Toman for internal values."""
    content = {
        'hash_version': HASH_VERSION,
        'currency': 'IRR',
        'payment_method': payment_method,
        'address': dict(address or {}),
        'items': list(items),
        'total_price_toman': total_price_toman,
        'discount_amount_toman': discount_amount_toman,
        'coupon_discount_toman': coupon_discount_toman,
        'shipping_cost_toman': shipping_cost_toman,
        'final_price_toman': final_price_toman,
        'coupon': coupon,
    }
    return validate_canonical_snapshot_content(content)


def compute_snapshot_hash(content: Mapping[str, Any], *, hash_version: int = HASH_VERSION) -> str:
    """Canonicalize and SHA-256 hash strictly validated v1 snapshot content."""
    if isinstance(hash_version, bool) or not isinstance(hash_version, int):
        raise SnapshotValidationError('نسخه هش snapshot نامعتبر است.')
    if hash_version != HASH_VERSION:
        raise SnapshotValidationError('نسخه هش snapshot پشتیبانی نمی‌شود.')

    normalized = validate_canonical_snapshot_content(content)
    if normalized['hash_version'] != hash_version:
        raise SnapshotValidationError('مismatch نسخه محتوای snapshot و درخواست هش.')

    payload = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
        allow_nan=False,
    ).encode('utf-8')
    return hashlib.sha256(b'checkout-snapshot:v1\n' + payload).hexdigest()


def validate_snapshot_hash(content: Mapping[str, Any], content_hash: str, *, hash_version: int = HASH_VERSION) -> None:
    if not isinstance(content_hash, str) or len(content_hash) != 64:
        raise SnapshotValidationError('هش محتوا باید رشته‌ای ۶۴ کاراکتری باشد.')
    actual = compute_snapshot_hash(content, hash_version=hash_version)
    if actual != content_hash:
        raise SnapshotValidationError('هش محتوای snapshot با محتوا مطابقت ندارد.')


def derive_expected_amount_rial(*, final_price_toman: int) -> int:
    final_price_toman = _require_int(final_price_toman, 'final_price_toman', minimum=1)
    return final_price_toman * 10


def _derive_snapshot_amount(content: Mapping[str, Any]) -> int:
    normalized = validate_canonical_snapshot_content(content)
    return derive_expected_amount_rial(
        final_price_toman=normalized['final_price_toman']
    )


def create_active_snapshot(
    session: PaymentSession,
    *,
    content: Mapping[str, Any],
    source: str = CheckoutSnapshot.Source.CHECKOUT,
) -> CheckoutSnapshot:
    """Create the first active snapshot, using session-lock serialization."""
    normalized = validate_canonical_snapshot_content(content)
    content_hash = compute_snapshot_hash(normalized)
    expected_amount_rial = _derive_snapshot_amount(normalized)

    with transaction.atomic():
        locked_session = PaymentSession.objects.select_for_update().get(pk=session.pk)
        existing_active = (
            CheckoutSnapshot.objects.select_for_update()
            .filter(session=locked_session, status=CheckoutSnapshot.Status.ACTIVE)
            .first()
        )
        if existing_active:
            validate_snapshot_hash(existing_active.content, existing_active.content_hash, hash_version=existing_active.hash_version)
            validate_canonical_snapshot_content(existing_active.content)
            if (
                existing_active.content == normalized
                and existing_active.expected_amount_rial == expected_amount_rial
                and existing_active.currency == 'IRR'
                and existing_active.hash_version == HASH_VERSION
            ):
                return existing_active
            raise SnapshotConflict(
                'یک snapshot فعال متفاوت برای همین جلسه قبلاً وجود دارد؛ برای تغییر از supersession استفاده شود.'
            )

        snapshot = CheckoutSnapshot(
            session=locked_session,
            version=1,
            status=CheckoutSnapshot.Status.ACTIVE,
            source=source,
            expected_amount_rial=expected_amount_rial,
            currency='IRR',
            content=normalized,
            content_hash=content_hash,
            hash_version=HASH_VERSION,
        )
        snapshot.full_clean()

        try:
            snapshot.save()
        except IntegrityError as exc:
            raise SnapshotConflict('ایجاد snapshot با وضعیت موجود در تضاد است.') from exc
        return snapshot


def get_active_snapshot(session: PaymentSession) -> CheckoutSnapshot | None:
    """Retrieve and validate the active snapshot for a session."""
    snapshot = (
        CheckoutSnapshot.objects.select_related('session')
        .filter(session_id=session.pk, status=CheckoutSnapshot.Status.ACTIVE)
        .order_by('version', 'pk')
        .first()
    )
    if snapshot is None:
        return None

    snapshot.full_clean()
    validate_snapshot_hash(snapshot.content, snapshot.content_hash, hash_version=snapshot.hash_version)
    normalized = validate_canonical_snapshot_content(snapshot.content)

    if snapshot.active_session_key != f'session:{session.pk}':
        raise SnapshotValidationError('کلید snapshot فعال با نشست مطابقت ندارد.')
    if snapshot.expected_amount_rial != derive_expected_amount_rial(
        final_price_toman=normalized['final_price_toman']
    ):
        raise SnapshotValidationError(
            'expected_amount_rial با final_price_toman*10 مطابقت ندارد.'
        )

    return snapshot


def supersede_active_snapshot(
    session: PaymentSession,
    predecessor: CheckoutSnapshot,
    *,
    content: Mapping[str, Any],
    source: str = CheckoutSnapshot.Source.AUDIT,
) -> CheckoutSnapshot:
    """Atomically supersede an active snapshot and create one successor."""
    normalized = validate_canonical_snapshot_content(content)
    content_hash = compute_snapshot_hash(normalized)
    expected_amount_rial = _derive_snapshot_amount(normalized)

    with transaction.atomic():
        locked_session = PaymentSession.objects.select_for_update().get(pk=session.pk)
        old = (
            CheckoutSnapshot.objects.select_for_update()
            .select_related('session')
            .get(pk=predecessor.pk)
        )

        if old.session_id != locked_session.pk:
            raise SnapshotConflict('جانشین snapshot فقط برای همان نشست مجاز است.')

        existing = (
            CheckoutSnapshot.objects.select_for_update()
            .filter(supersedes=old)
            .first()
        )
        if existing:
            validate_snapshot_hash(existing.content, existing.content_hash, hash_version=existing.hash_version)
            existing_normalized = validate_canonical_snapshot_content(existing.content)
            identical = (
                existing.status == CheckoutSnapshot.Status.ACTIVE
                and existing.session_id == locked_session.pk
                and existing.supersedes_id == old.pk
                and existing.version == old.version + 1
                and existing_normalized == normalized
                and existing.content == normalized
                and existing.content_hash == content_hash
                and existing.expected_amount_rial == expected_amount_rial
                and existing.currency == 'IRR'
                and existing.hash_version == HASH_VERSION
                and existing.active_session_key == f'session:{locked_session.pk}'
            )
            if identical:
                return existing
            raise SnapshotConflict('این snapshot قبلاً جانشین متفاوتی دارد.')

        if old.status != CheckoutSnapshot.Status.ACTIVE:
            raise SnapshotConflict('فقط snapshot فعال قابل supersession است.')
        if old.active_session_key != f'session:{locked_session.pk}':
            raise SnapshotConflict('کلید فعال snapshot اصلی معتبر نیست.')

        successor = CheckoutSnapshot(
            session=locked_session,
            version=old.version + 1,
            status=CheckoutSnapshot.Status.ACTIVE,
            source=source,
            supersedes=old,
            expected_amount_rial=expected_amount_rial,
            currency='IRR',
            content=normalized,
            content_hash=content_hash,
            hash_version=HASH_VERSION,
        )
        successor.full_clean()

        old.status = CheckoutSnapshot.Status.SUPERSEDED
        old.save(update_fields=['status'])

        try:
            successor.save()
        except IntegrityError as exc:
            raise SnapshotConflict('ایجاد جانشین snapshot با وضعیت موجود در تضاد است.') from exc

        return successor
