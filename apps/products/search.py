"""موتور جستجوی هوشمند محصولات عطر با پشتیبانی از نرمال‌سازی فارسی، اصلاح تایپو و رتبه‌بندی."""

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from django.db.models import Exists, OuterRef, QuerySet, Case, When, Value, IntegerField

# نگاشت کاراکترهای فارسی/عربی و ارقام به فرم یکسان
_CHAR_TRANSLATION = str.maketrans({
    'آ': 'ا',
    'أ': 'ا',
    'إ': 'ا',
    'ٱ': 'ا',
    'ي': 'ی',
    'ى': 'ی',
    'ئ': 'ی',
    'ك': 'ک',
    'ة': 'ه',
    'ۀ': 'ه',
    'ؤ': 'و',
    '۰': '0',
    '۱': '1',
    '۲': '2',
    '۳': '3',
    '۴': '4',
    '۵': '5',
    '۶': '6',
    '۷': '7',
    '۸': '8',
    '۹': '9',
    '٠': '0',
    '١': '1',
    '٢': '2',
    '٣': '3',
    '٤': '4',
    '٥': '5',
    '٦': '6',
    '٧': '7',
    '٨': '8',
    '٩': '9',
    '\u200c': ' ',  # نیم‌فاصله -> فاصله (نسخه بدون فاصله هم جداگانه بررسی می‌شود)
    '\u200d': '',
    '\u200f': '',
    '\u200e': '',
    '\u0640': '',   # کشیده (ـ)
})

# اعراب عربی و همزه تنها
_DIACRITICS_RE = re.compile(r'[\u064b-\u065f\u0670\u0621]')
# نشانه‌گذاری و کاراکترهای غیرالفبایی
_NON_ALNUM_RE = re.compile(r'[^\w\u0600-\u06ff]+', re.UNICODE)
_WHITESPACE_RE = re.compile(r'\s+')
_HTML_TAG_RE = re.compile(r'<[^>]+>')

# نگاشت آوایی برای حروف هم‌صدای فارسی
_PHONETIC_TRANSLATION = str.maketrans({
    'ط': 'ت',
    'ص': 'س',
    'ث': 'س',
    'ض': 'ز',
    'ذ': 'ز',
    'ظ': 'ز',
    'ح': 'ه',
    'غ': 'ق',
})

# کلمات بسیار عمومی که تقریباً در نام همه عطرها وجود دارند
_STOP_WORDS = frozenset({
    'عطر', 'ادکلن', 'پرفیوم', 'ادیپرفیوم', 'ادوتویلت', 'اسانس',
    'perfume', 'parfum', 'eau', 'de', 'edp', 'edt', 'extrait', 'cologne',
})


def normalize_persian_chars(text: str) -> str:
    """نرمال‌سازی پایه حروف فارسی/عربی (سازگار با تابع قدیمی)."""
    if not text:
        return ''
    replacements = {
        'آ': 'ا',
        'أ': 'ا',
        'إ': 'ا',
        'ي': 'ی',
        'ك': 'ک',
        'ة': 'ه',
        'ؤ': 'و',
        'ئ': 'ی',
        '\u200c': '',
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def normalize_text(text: str) -> str:
    """نرمال‌سازی کامل متن فارسی و انگلیسی برای موتور جستجو."""
    if not text:
        return ''
    cleaned = text.translate(_CHAR_TRANSLATION)
    cleaned = _DIACRITICS_RE.sub('', cleaned)
    cleaned = cleaned.lower()
    cleaned = _NON_ALNUM_RE.sub(' ', cleaned)
    cleaned = _WHITESPACE_RE.sub(' ', cleaned).strip()
    return cleaned


def strip_html_and_normalize(text: str) -> str:
    """حذف تگ‌های HTML (مثلاً از توضیحات CKEditor) و نرمال‌سازی متن."""
    if not text:
        return ''
    plain = _HTML_TAG_RE.sub(' ', text)
    return normalize_text(plain)


def phonetic_form(text: str) -> str:
    """تبدیل حروف هم‌صدای فارسی به یک شکل مشترک."""
    return text.translate(_PHONETIC_TRANSLATION)


def tokenize(text: str, drop_stop_words: bool = False) -> List[str]:
    """شکستن متن نرمال‌شده به توکن‌های معنادار."""
    normalized = normalize_text(text)
    if not normalized:
        return []
    tokens = normalized.split()
    if drop_stop_words:
        core = [t for t in tokens if t not in _STOP_WORDS]
        if core:
            return core
    return tokens


def damerau_levenshtein(a: str, b: str, max_dist: int = 3) -> int:
    """محاسبه فاصله Damerau-Levenshtein (با جابه‌جایی حروف مجاور) و قطع سریع."""
    if a == b:
        return 0
    len_a = len(a)
    len_b = len(b)
    if abs(len_a - len_b) > max_dist:
        return max_dist + 1
    if len_a == 0:
        return len_b
    if len_b == 0:
        return len_a

    # ماتریس فاصله با پشتیبانی از transposition
    d = [[0] * (len_b + 1) for _ in range(len_a + 1)]
    for i in range(len_a + 1):
        d[i][0] = i
    for j in range(len_b + 1):
        d[0][j] = j

    for i in range(1, len_a + 1):
        row_min = max_dist + 1
        ca = a[i - 1]
        for j in range(1, len_b + 1):
            cost = 0 if ca == b[j - 1] else 1
            val = min(
                d[i - 1][j] + 1,      # حذف
                d[i][j - 1] + 1,      # درج
                d[i - 1][j - 1] + cost,  # جایگزینی
            )
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, d[i - 2][j - 2] + 1)  # جابه‌جایی دو حرف مجاور
            d[i][j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1

    return d[len_a][len_b]


def _allowed_edit_distance(token_len: int) -> int:
    """حداکثر فاصله ویرایش مجاز بر اساس طول کلمه."""
    if token_len <= 3:
        return 0
    if token_len <= 5:
        return 1
    if token_len <= 10:
        return 2
    return 3


@dataclass
class _FieldIndex:
    text: str
    tokens: List[str]
    bigrams: List[str]
    phonetic_tokens: List[str]
    weight: float


def _build_field_index(raw_text: str, weight: float) -> Optional[_FieldIndex]:
    norm = normalize_text(raw_text)
    if not norm:
        return None
    tokens = norm.split()
    bigrams = [tokens[i] + tokens[i + 1] for i in range(len(tokens) - 1)]
    phonetic_tokens = [phonetic_form(t) for t in tokens]
    return _FieldIndex(
        text=norm,
        tokens=tokens,
        bigrams=bigrams,
        phonetic_tokens=phonetic_tokens,
        weight=weight,
    )


def _score_token_against_field(qt: str, qt_phon: str, field: _FieldIndex) -> float:
    """امتیاز تطبیق یک توکن جستجو در برابر یک فیلد (عددی بین 0.0 تا 1.0)."""
    qlen = len(qt)
    if qlen == 0:
        return 0.0

    best = 0.0

    # 1. تطبیق دقیق، پیشوند و شباهت فازی روی توکن‌های فیلد
    max_dist = _allowed_edit_distance(qlen)
    for idx, ct in enumerate(field.tokens):
        if ct == qt:
            return 1.0
        if ct.startswith(qt):
            score = 0.90 + 0.06 * (qlen / len(ct))
            if score > best:
                best = score
            continue
        if qlen >= 3 and qt in ct:
            score = 0.80 + 0.05 * (qlen / len(ct))
            if score > best:
                best = score
            continue
        if qlen >= 4 and qt_phon == field.phonetic_tokens[idx]:
            score = 0.92
            if score > best:
                best = score
            continue

        if max_dist > 0:
            # اجازه تطبیق فازی با تفاوت طول معقول
            dist = damerau_levenshtein(qt, ct, max_dist=max_dist)
            if dist <= max_dist:
                denom = max(qlen, len(ct))
                sim = 1.0 - (dist / denom)
                # فقط شباهت‌های واقعی و معنادار را قبول کن
                if dist == 1 and sim >= 0.70:
                    score = 0.72 + 0.16 * sim
                    if score > best:
                        best = score
                elif dist == 2 and qlen >= 7 and sim >= 0.70:
                    score = 0.56 + 0.16 * sim
                    if score > best:
                        best = score
                elif dist == 3 and qlen >= 10 and sim >= 0.68:
                    score = 0.50 + 0.15 * sim
                    if score > best:
                        best = score

            # همچنین تطبیق آوایی با فاصله ۱ (مثلاً صاوچ -> ساواج)
            if qlen >= 5 and qt_phon != field.phonetic_tokens[idx]:
                pdist = damerau_levenshtein(qt_phon, field.phonetic_tokens[idx], max_dist=1)
                if pdist == 1:
                    denom = max(qlen, len(ct))
                    sim = 1.0 - (pdist / denom)
                    if sim >= 0.72:
                        score = 0.68 + 0.14 * sim
                        if score > best:
                            best = score

    # 2. تطبیق توکن‌های چسبیده/جداشده (مثلاً «بلوشنل» در برابر «بلو شنل»)
    if best < 0.85 and qlen >= 4 and field.bigrams:
        for bg in field.bigrams:
            if bg == qt:
                return 0.95
            if bg.startswith(qt):
                score = 0.86
                if score > best:
                    best = score
                continue
            if max_dist > 0:
                dist = damerau_levenshtein(qt, bg, max_dist=1)
                if dist == 1 and (1.0 - dist / max(qlen, len(bg))) >= 0.75:
                    score = 0.76
                    if score > best:
                        best = score

    return best


def _score_perfume(
    query_norm: str,
    query_tokens: List[str],
    query_phonetic_tokens: List[str],
    query_compact: str,
    fields: Sequence[_FieldIndex],
    description_norm: str,
) -> float:
    """محاسبه امتیاز نهایی ارتباط یک محصول با عبارت جستجو."""
    if not query_tokens:
        return 0.0

    # امتیاز تطبیق هر توکن روی بهترین فیلد
    matched_tokens = 0
    total_token_score = 0.0
    exact_token_hits = 0

    for qt, qt_phon in zip(query_tokens, query_phonetic_tokens):
        best_weighted = 0.0
        best_raw = 0.0
        for field in fields:
            raw = _score_token_against_field(qt, qt_phon, field)
            if raw > 0:
                weighted = raw * field.weight
                if weighted > best_weighted:
                    best_weighted = weighted
                if raw > best_raw:
                    best_raw = raw

        # اگر در فیلدهای اصلی پیدا نشد، در توضیحات فقط تطبیق دقیق/زیررشته بررسی شود
        if best_raw == 0.0 and description_norm and len(qt) >= 3:
            if qt in description_norm:
                best_raw = 0.65
                best_weighted = 18.0

        if best_raw > 0:
            matched_tokens += 1
            total_token_score += best_weighted
            if best_raw >= 0.99:
                exact_token_hits += 1

    if matched_tokens == 0:
        return 0.0

    num_tokens = len(query_tokens)

    # شرط حداقل پوشش توکن‌ها تا نتایج بی‌ربط نمایش داده نشوند
    if num_tokens == 2 and matched_tokens < 1:
        return 0.0
    if num_tokens >= 3 and matched_tokens < (num_tokens + 1) // 2:
        return 0.0

    score = total_token_score

    # پاداش تطبیق همه توکن‌ها
    coverage = matched_tokens / num_tokens
    if coverage == 1.0:
        score += 35.0
    else:
        score *= (0.45 + 0.55 * coverage)

    # پاداش تطبیق دقیق همه توکن‌ها
    if exact_token_hits == num_tokens:
        score += 20.0

    # پاداش تطبیق عبارت کامل
    if query_norm:
        for field in fields:
            if query_norm in field.text:
                score += field.weight * 0.45
                break
            elif len(query_compact) >= 5 and query_compact in field.text.replace(' ', ''):
                score += field.weight * 0.30
                break

    # حداقل آستانه امتیاز برای جلوگیری از نمایش نویز
    if score < 38.0 and not (num_tokens == 1 and description_norm and query_tokens[0] in description_norm and len(query_tokens[0]) >= 3):
        return 0.0

    return score


def _extract_perfume_fields(perfume, include_description: bool = True) -> Tuple[List[_FieldIndex], str]:
    """استخراج و نرمال‌سازی فیلدهای قابل جستجو برای یک نمونه Perfume."""
    fields: List[_FieldIndex] = []

    raw_fields = [
        (perfume.name or '', 100.0),
        (perfume.name_en or '', 95.0),
        (perfume.brand or '', 75.0),
        (perfume.short_description or '', 45.0),
    ]

    # نوت‌ها، رایحه‌ها و گروه‌های بویایی (در صورت prefetch شدن بدون کوئری اضافه)
    notes_text = ' '.join(
        pn.note.name for pn in perfume.perfume_notes.all() if pn.note_id and pn.note
    )
    scents_text = ' '.join(s.name for s in perfume.scents.all())
    families_text = ' '.join(sf.name for sf in perfume.scent_families.all())

    raw_fields.extend([
        (notes_text, 48.0),
        (scents_text, 46.0),
        (families_text, 42.0),
    ])

    for text, weight in raw_fields:
        idx = _build_field_index(text, weight)
        if idx:
            fields.append(idx)

    desc_norm = strip_html_and_normalize(perfume.description or '') if include_description else ''
    return fields, desc_norm


def search_perfumes(
    queryset: QuerySet,
    query: str,
    *,
    include_description: bool = True,
    sort_by_relevance: bool = True,
    limit: Optional[int] = None,
) -> Tuple[List, int]:
    """
    جستجو و رتبه‌بندی هوشمند روی یک QuerySet از Perfume.

    خروجی: (لیست محصولات منطبق, تعداد کل نتایج)
    """
    query_tokens = tokenize(query, drop_stop_words=True)
    if not query_tokens:
        return [], 0

    query_norm = ' '.join(query_tokens)
    query_phonetic_tokens = [phonetic_form(t) for t in query_tokens]
    query_compact = ''.join(query_tokens)

    # اضافه کردن اطلاعات موجودی و prefetch روابط جستجو در یک مرحله
    from .models import PerfumeVariant
    has_stock = PerfumeVariant.objects.filter(
        perfume=OuterRef('pk'),
        stock__gt=0,
    )
    qs = queryset.distinct().annotate(
        is_in_stock=Case(
            When(Exists(has_stock), then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        )
    ).prefetch_related(
        'perfume_notes__note',
        'scents',
        'scent_families',
    )

    scored: List[Tuple[float, int, int, object]] = []
    for perfume in qs:
        fields, desc_norm = _extract_perfume_fields(perfume, include_description=include_description)
        score = _score_perfume(
            query_norm=query_norm,
            query_tokens=query_tokens,
            query_phonetic_tokens=query_phonetic_tokens,
            query_compact=query_compact,
            fields=fields,
            description_norm=desc_norm,
        )
        if score > 0:
            scored.append((
                score,
                getattr(perfume, 'is_in_stock', 0),
                getattr(perfume, 'views_count', 0),
                perfume,
            ))

    if sort_by_relevance:
        # ابتدا امتیاز بالاتر، سپس موجودی، سپس محبوبیت
        scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)

    total = len(scored)
    results = [item[3] for item in scored[:limit]] if limit is not None else [item[3] for item in scored]
    return results, total


def search_perfume_ids(queryset: QuerySet, query: str, include_description: bool = True) -> List[int]:
    """بازگرداندن لیست ID محصولات منطبق به ترتیب امتیاز ارتباط (برای ترکیب با مرتب‌سازی‌های DB)."""
    results, _ = search_perfumes(
        queryset,
        query,
        include_description=include_description,
        sort_by_relevance=True,
    )
    return [p.pk for p in results]
