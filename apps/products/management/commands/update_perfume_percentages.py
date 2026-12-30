import json
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.products.models import (
    Nature,
    Perfume,
    PerfumeNatureScore,
    PerfumeScentScore,
    PerfumeSeasonScore,
    PerfumeTasteScore,
)

GEMINI_ENDPOINT = (
    'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
)

RESPONSE_SCHEMA = {
    'type': 'ARRAY',
    'items': {
        'type': 'OBJECT',
        'properties': {
            'slug': {'type': 'STRING'},
            'warm_percent': {'type': 'INTEGER'},
            'cold_percent': {'type': 'INTEGER'},
            'scents': {
                'type': 'ARRAY',
                'items': {
                    'type': 'OBJECT',
                    'properties': {
                        'name': {'type': 'STRING'},
                        'percent': {'type': 'INTEGER'},
                    },
                    'required': ['name', 'percent'],
                },
            },
            'seasons': {
                'type': 'ARRAY',
                'items': {
                    'type': 'OBJECT',
                    'properties': {
                        'name': {'type': 'STRING'},
                        'percent': {'type': 'INTEGER'},
                    },
                    'required': ['name', 'percent'],
                },
            },
            'tastes': {
                'type': 'ARRAY',
                'items': {
                    'type': 'OBJECT',
                    'properties': {
                        'name': {'type': 'STRING'},
                        'percent': {'type': 'INTEGER'},
                    },
                    'required': ['name', 'percent'],
                },
            },
        },
        'required': ['slug', 'warm_percent', 'cold_percent', 'scents', 'seasons', 'tastes'],
    },
}


def _normalized(name):
    return ' '.join((name or '').translate(str.maketrans('يك', 'یک')).split())


def _clamp_percent(value):
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return max(0, min(100, num))


def _normalize_nature_pair(warm_raw, cold_raw):
    warm = _clamp_percent(warm_raw)
    cold = _clamp_percent(cold_raw)
    if warm is None and cold is None:
        return 50, 50
    if warm is None:
        return 100 - cold, cold
    if cold is None:
        return warm, 100 - warm
    total = warm + cold
    if total == 0:
        return 50, 50
    if total == 100:
        return warm, cold
    normalized_warm = max(0, min(100, round(warm * 100 / total)))
    return normalized_warm, 100 - normalized_warm


def _is_placeholder_perfume(perfume):
    """Return True if all existing scent/season/taste scores are only 0, 100, or None."""
    all_percents = (
        list(perfume.scent_scores.values_list('percent', flat=True))
        + list(perfume.season_scores.values_list('percent', flat=True))
        + list(perfume.taste_scores.values_list('percent', flat=True))
    )
    if not all_percents:
        return False
    return all(p in (None, 0, 100) for p in all_percents)


def _get_warm_and_cold_natures():
    natures = list(Nature.objects.all())
    warm = next((n for n in natures if _normalized(n.name) == 'گرم'), None)
    cold = next((n for n in natures if _normalized(n.name) in ('خنک', 'سرد')), None)
    if warm is None or cold is None:
        raise CommandError(
            'مدل Nature باید شامل «گرم» و «خنک» باشد. لطفاً ابتدا مایگریشن‌ها را اجرا کنید.'
        )
    return warm, cold


def _build_prompt(perfumes):
    items = []
    for p in perfumes:
        top = [pn.note.name for pn in p.perfume_notes.all() if pn.category == 'top']
        mid = [pn.note.name for pn in p.perfume_notes.all() if pn.category == 'middle']
        base = [pn.note.name for pn in p.perfume_notes.all() if pn.category == 'base']
        items.append({
            'slug': p.slug,
            'name_fa': p.name,
            'name_en': p.name_en,
            'brand': p.brand,
            'gender': p.gender.name if p.gender else '',
            'current_nature': p.nature.name if p.nature else '',
            'notes': {'top': top, 'middle': mid, 'base': base},
            'scents': [s.scent.name for s in p.scent_scores.all()],
            'seasons': [s.season.name for s in p.season_scores.all()],
            'tastes': [s.taste.name for s in p.taste_scores.all()],
        })

    instructions = (
        'You are a fragrance expert (like Fragrantica). '
        'For each perfume below, estimate realistic intensity percentages (integers 0-100) '
        'based on its real-world scent profile, notes, and fragrance community consensus.\n\n'
        'Rules:\n'
        '1. Return an array with one object per perfume using the exact same `slug`.\n'
        '2. `warm_percent` and `cold_percent` represent the perfume nature (طبع): '
        'they MUST be integers from 0 to 100 and MUST sum to 100. '
        'Very warm/winter perfumes: e.g. warm 85-95, cold 5-15. '
        'Fresh/cold/summer perfumes: e.g. warm 10-25, cold 75-90. '
        'Balanced/moderate perfumes (معتدل): e.g. warm 45-55, cold 45-55.\n'
        '3. `scents`: include EVERY scent name listed for that perfume, with the exact Persian name. '
        'Order does not matter, but make percentages realistic and differentiated (like Fragrantica main accords): '
        'dominant scent typically 85-100, secondary scents descending roughly 75, 65, 55, 45, 35, 25, etc. '
        'Do NOT give all scents the same value.\n'
        '4. `seasons`: include EVERY season name listed for that perfume, with the exact Persian name. '
        'Best season typically 85-100, second best 60-85, weaker listed seasons 25-60.\n'
        '5. `tastes`: include EVERY taste name listed for that perfume, with the exact Persian name. '
        'Dominant taste typically 70-95, secondary tastes 25-70, subtle tastes 10-30. '
        'Avoid giving all tastes the same number.\n'
        '6. Return strictly valid JSON matching the schema.\n\n'
        'Perfumes:\n'
        + json.dumps(items, ensure_ascii=False, indent=2)
    )
    return instructions


class Command(BaseCommand):
    help = (
        'تخمین و به‌روزرسانی درصدهای واقعی رایحه، فصل، طعم و طبع عطرها با استفاده از '
        'مدل رایگان Google Gemini API (و پشتیبانی از خروجی/ورودی JSON برای محیط پروداکشن).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--model',
            default=getattr(settings, 'GEMINI_MODEL', 'gemini-3.5-flash-lite'),
            help='نام مدل Gemini (پیش‌فرض: از settings.GEMINI_MODEL یا gemini-3.5-flash-lite)',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=5,
            help='تعداد عطرها در هر درخواست به API (پیش‌فرض: 5)',
        )
        parser.add_argument(
            '--delay',
            type=float,
            default=5.0,
            help='وقفه بین درخواست‌ها به ثانیه برای رعایت محدودیت نسخه رایگان (پیش‌فرض: 5)',
        )
        parser.add_argument(
            '--limit',
            type=int,
            default=0,
            help='حداکثر تعداد عطرها برای پردازش (0 = همه)',
        )
        parser.add_argument(
            '--perfume-id',
            type=int,
            action='append',
            dest='perfume_ids',
            help='پردازش فقط عطرهای با شناسه مشخص (قابل تکرار)',
        )
        parser.add_argument(
            '--include-inactive',
            action='store_true',
            help='شامل کردن عطرهای غیرفعال',
        )
        parser.add_argument(
            '--overwrite',
            action='store_true',
            help='به‌روزرسانی همه عطرها حتی اگر درصدهای غیر از 0/100 داشته باشند',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='نمایش خروجی بدون ذخیره در دیتابیس',
        )
        parser.add_argument(
            '--export',
            dest='export_path',
            help='ذخیره خروجی JSON برای اعمال بعدی در محیط پروداکشن',
        )
        parser.add_argument(
            '--import',
            dest='import_path',
            help='اعمال درصدها از فایل JSON بدون نیاز به فراخوانی Gemini API',
        )

    def handle(self, *args, **options):
        if options['import_path']:
            self._handle_import(options)
            return

        api_key = getattr(settings, 'GEMINI_API_KEY', '').strip()
        if not api_key:
            raise CommandError(
                'متغیر GEMINI_API_KEY در فایل .env یا تنظیمات تعریف نشده است.'
            )

        perfumes = self._get_target_perfumes(options)
        if not perfumes:
            self.stdout.write(self.style.WARNING('هیچ عطری برای به‌روزرسانی یافت نشد.'))
            return

        batch_size = max(1, options['batch_size'])
        delay = max(0.0, options['delay'])
        model = options['model'].strip()
        dry_run = options['dry_run']

        self.stdout.write(
            f'تعداد عطرهای انتخاب‌شده: {len(perfumes)} | مدل: {model} | '
            f'اندازه دسته: {batch_size} | dry-run: {dry_run}'
        )

        exported_entries = []
        updated_count = 0
        warm_nature, cold_nature = _get_warm_and_cold_natures()

        total_batches = (len(perfumes) + batch_size - 1) // batch_size
        for batch_idx in range(total_batches):
            start = batch_idx * batch_size
            batch = perfumes[start:start + batch_size]
            self.stdout.write(
                f'[{batch_idx + 1}/{total_batches}] در حال پردازش: '
                + ', '.join(p.name_en or p.name for p in batch)
            )

            try:
                results = self._call_gemini(api_key, model, batch)
            except CommandError:
                if options['export_path'] and exported_entries:
                    self._write_export(options['export_path'], model, exported_entries)
                raise

            by_slug = {item.get('slug', ''): item for item in results if isinstance(item, dict)}

            for perfume in batch:
                entry = by_slug.get(perfume.slug)
                if not entry:
                    self.stdout.write(
                        self.style.WARNING(f'  ⚠ پاسخی برای {perfume.slug} دریافت نشد.')
                    )
                    continue

                normalized = self._normalize_entry(perfume, entry)
                exported_entries.append(normalized)
                self._print_summary(perfume, normalized)

                if not dry_run:
                    self._apply_entry(perfume, normalized, warm_nature, cold_nature)
                updated_count += 1

            if options['export_path']:
                self._write_export(options['export_path'], model, exported_entries)

            if batch_idx + 1 < total_batches and delay > 0:
                time.sleep(delay)

        if dry_run:
            self.stdout.write(
                self.style.SUCCESS(
                    f'پایان dry-run: {updated_count} عطر بررسی شد (تغییری در دیتابیس ذخیره نشد).'
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(f'به‌روزرسانی انجام شد: {updated_count} عطر.')
            )

    def _get_target_perfumes(self, options):
        qs = Perfume.objects.all().select_related('gender', 'nature').prefetch_related(
            'scent_scores__scent',
            'season_scores__season',
            'taste_scores__taste',
            'nature_scores__nature',
            'perfume_notes__note',
        ).order_by('id')

        if not options['include_inactive']:
            qs = qs.filter(is_active=True)

        if options['perfume_ids']:
            qs = qs.filter(pk__in=options['perfume_ids'])

        perfumes = list(qs)
        if not options['overwrite']:
            perfumes = [p for p in perfumes if _is_placeholder_perfume(p)]

        if options['limit'] and options['limit'] > 0:
            perfumes = perfumes[:options['limit']]

        return perfumes

    def _call_gemini(self, api_key, model, batch):
        url = GEMINI_ENDPOINT.format(model=model)
        payload = {
            'contents': [{'parts': [{'text': _build_prompt(batch)}]}],
            'generationConfig': {
                'temperature': 0.2,
                'responseMimeType': 'application/json',
                'responseSchema': RESPONSE_SCHEMA,
            },
        }
        headers = {
            'Content-Type': 'application/json',
            'x-goog-api-key': api_key,
        }

        last_error = None
        for attempt in range(4):
            try:
                response = requests.post(url, headers=headers, json=payload, timeout=90)
            except requests.RequestException as exc:
                last_error = f'خطای شبکه در ارتباط با Gemini API: {exc}'
                wait = 2 ** (attempt + 1)
                self.stdout.write(self.style.WARNING(f'  تلاش مجدد پس از {wait} ثانیه ({exc})'))
                time.sleep(wait)
                continue

            if response.status_code in (429, 503):
                retry_after = response.headers.get('Retry-After')
                try:
                    wait = float(retry_after) if retry_after else float(10 * (attempt + 1))
                except ValueError:
                    wait = float(10 * (attempt + 1))
                last_error = f'HTTP {response.status_code}: {response.text[:300]}'
                self.stdout.write(
                    self.style.WARNING(
                        f'  محدودیت نرخ/مشغولی سرور ({response.status_code})؛ صبر {wait:.0f} ثانیه...'
                    )
                )
                time.sleep(wait)
                continue

            if response.status_code != 200:
                raise CommandError(
                    f'خطا از Gemini API (HTTP {response.status_code}): {response.text[:500]}'
                )

            data = response.json()
            try:
                text = data['candidates'][0]['content']['parts'][0]['text']
            except (KeyError, IndexError, TypeError) as exc:
                raise CommandError(f'ساختار غیرمنتظره پاسخ Gemini: {str(data)[:500]}') from exc

            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise CommandError(f'پاسخ Gemini JSON معتبر نیست: {text[:500]}') from exc

            if not isinstance(parsed, list):
                raise CommandError(f'پاسخ Gemini باید آرایه JSON باشد: {text[:500]}')

            return parsed

        raise CommandError(f'فراخوانی Gemini API پس از چند تلاش ناموفق بود: {last_error}')

    def _normalize_entry(self, perfume, raw_entry):
        warm, cold = _normalize_nature_pair(
            raw_entry.get('warm_percent'),
            raw_entry.get('cold_percent'),
        )

        def to_map(items):
            result = {}
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                name = _normalized(item.get('name'))
                pct = _clamp_percent(item.get('percent'))
                if name and pct is not None:
                    result[name] = pct
            return result

        scent_map = to_map(raw_entry.get('scents'))
        season_map = to_map(raw_entry.get('seasons'))
        taste_map = to_map(raw_entry.get('tastes'))

        scents = {}
        for score in perfume.scent_scores.all():
            key = _normalized(score.scent.name)
            if key in scent_map:
                scents[score.scent.name] = scent_map[key]

        seasons = {}
        for score in perfume.season_scores.all():
            key = _normalized(score.season.name)
            if key in season_map:
                seasons[score.season.name] = season_map[key]

        tastes = {}
        for score in perfume.taste_scores.all():
            key = _normalized(score.taste.name)
            if key in taste_map:
                tastes[score.taste.name] = taste_map[key]

        return {
            'slug': perfume.slug,
            'name': perfume.name,
            'name_en': perfume.name_en,
            'nature': {'گرم': warm, 'خنک': cold},
            'scents': scents,
            'seasons': seasons,
            'tastes': tastes,
        }

    def _apply_entry(self, perfume, entry, warm_nature, cold_nature):
        with transaction.atomic():
            scent_lookup = {_normalized(k): v for k, v in entry.get('scents', {}).items()}
            for score in perfume.scent_scores.select_related('scent'):
                key = _normalized(score.scent.name)
                if key in scent_lookup:
                    pct = _clamp_percent(scent_lookup[key])
                    if pct is not None and score.percent != pct:
                        score.percent = pct
                        score.save(update_fields=['percent'])

            season_lookup = {_normalized(k): v for k, v in entry.get('seasons', {}).items()}
            for score in perfume.season_scores.select_related('season'):
                key = _normalized(score.season.name)
                if key in season_lookup:
                    pct = _clamp_percent(season_lookup[key])
                    if pct is not None and score.percent != pct:
                        score.percent = pct
                        score.save(update_fields=['percent'])

            taste_lookup = {_normalized(k): v for k, v in entry.get('tastes', {}).items()}
            for score in perfume.taste_scores.select_related('taste'):
                key = _normalized(score.taste.name)
                if key in taste_lookup:
                    pct = _clamp_percent(taste_lookup[key])
                    if pct is not None and score.percent != pct:
                        score.percent = pct
                        score.save(update_fields=['percent'])

            nature_data = entry.get('nature') or {}
            warm_pct, cold_pct = _normalize_nature_pair(
                nature_data.get('گرم'),
                nature_data.get('خنک'),
            )

            PerfumeNatureScore.objects.filter(
                perfume=perfume,
            ).exclude(
                nature_id__in=[warm_nature.pk, cold_nature.pk]
            ).delete()

            PerfumeNatureScore.objects.update_or_create(
                perfume=perfume,
                nature=warm_nature,
                defaults={'percent': warm_pct},
            )
            PerfumeNatureScore.objects.update_or_create(
                perfume=perfume,
                nature=cold_nature,
                defaults={'percent': cold_pct},
            )

            primary = warm_nature if warm_pct >= cold_pct else cold_nature
            if perfume.nature_id != primary.pk:
                perfume.nature = primary
                perfume.save(update_fields=['nature'])

    def _print_summary(self, perfume, entry):
        nature = entry['nature']
        self.stdout.write(
            f'  ✓ {perfume.name_en or perfume.name} | '
            f'طبع: گرم {nature["گرم"]}٪ / خنک {nature["خنک"]}٪ | '
            f'رایحه‌ها: {entry["scents"]} | '
            f'فصل‌ها: {entry["seasons"]} | '
            f'طعم‌ها: {entry["tastes"]}'
        )

    def _write_export(self, export_path, model, entries):
        path = Path(export_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            'model': model,
            'count': len(entries),
            'perfumes': entries,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

    def _handle_import(self, options):
        import_path = Path(options['import_path'])
        if not import_path.exists():
            raise CommandError(f'فایل یافت نشد: {import_path}')

        try:
            payload = json.loads(import_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f'خطا در خواندن فایل JSON: {exc}') from exc

        entries = payload.get('perfumes', payload) if isinstance(payload, dict) else payload
        if not isinstance(entries, list):
            raise CommandError('فرمت فایل JSON نامعتبر است (لیست perfumes یافت نشد).')

        dry_run = options['dry_run']
        warm_nature, cold_nature = _get_warm_and_cold_natures()

        all_perfumes = list(
            Perfume.objects.prefetch_related(
                'scent_scores__scent',
                'season_scores__season',
                'taste_scores__taste',
                'nature_scores__nature',
            )
        )
        by_slug = {p.slug: p for p in all_perfumes}
        by_name_en = {_normalized(p.name_en).lower(): p for p in all_perfumes if p.name_en}
        by_name = {_normalized(p.name): p for p in all_perfumes}

        applied = 0
        missing = 0
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            slug = entry.get('slug', '')
            name_en = _normalized(entry.get('name_en', '')).lower()
            name = _normalized(entry.get('name', ''))
            perfume = by_slug.get(slug) or by_name_en.get(name_en) or by_name.get(name)
            if not perfume:
                missing += 1
                self.stdout.write(
                    self.style.WARNING(f'  ⚠ عطر در دیتابیس یافت نشد: {slug or name_en or name}')
                )
                continue

            if not dry_run:
                self._apply_entry(perfume, entry, warm_nature, cold_nature)
            applied += 1

        mode = 'بررسی (dry-run)' if dry_run else 'اعمال'
        self.stdout.write(
            self.style.SUCCESS(f'{mode} فایل JSON انجام شد: {applied} عطر | یافت‌نشده: {missing}')
        )
