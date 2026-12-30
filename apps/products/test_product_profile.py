from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import (
    Gender, Nature, Note, Perfume, PerfumeNote, PerfumeNatureScore, PerfumeScentScore,
    PerfumeSeasonScore, PerfumeTasteScore, PerfumeVariant, Review, Scent, Season, Taste,
)


class ProductProfileTests(TestCase):
    def setUp(self):
        self.perfume = Perfume.objects.create(
            name='عطر نمونه',
            slug='sample-perfume',
            brand='رایحا',
            description='<p>توضیحات نمونه</p>',
            gender=Gender.objects.create(name='مشترک'),
            nature=Nature.objects.create(name='خنک'),
            gender_male_percent=65,
            gender_female_percent=35,
        )
        self.url = reverse('products:detail', kwargs={'slug': self.perfume.slug})

    def test_profile_and_sections_render_in_order_without_tabs(self):
        self.perfume.seasons.add(Season.objects.create(name='بهار'))
        self.perfume.tastes.add(Taste.objects.create(name='شیرین'))
        self.perfume.scents.add(
            Scent.objects.create(name='مرکبات'),
            Scent.objects.create(name='چوبی', color='#123456'),
        )

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'class="product-tabs"')
        self.assertNotContains(response, 'class="tab-content')
        profile = response.context['product_profile']
        self.assertEqual([s['name'] for s in profile['seasons'] if s['selected']], ['بهار'])
        self.assertEqual([s['name'] for s in profile['tastes'] if s['selected']], ['شیرین'])
        self.assertEqual([s['name'] for s in profile['natures'] if s['selected']], ['خنک'])
        self.assertEqual(next(s['color'] for s in profile['scents'] if s['name'] == 'چوبی'), '#123456')
        self.assertContains(response, '۶۵٪')
        self.assertContains(response, '۳۵٪')
        self.assertContains(response, '<p>توضیحات نمونه</p>', html=True)
        content = response.content.decode()
        self.assertLess(content.index('id="fragrance-profile"'), content.index('id="description"'))
        self.assertLess(content.index('id="description"'), content.index('id="reviews"'))

    def test_missing_attributes_and_custom_options(self):
        self.perfume.nature = None
        self.perfume.save()
        response = self.client.get(self.url)
        self.assertContains(response, 'رایحه‌ای برای این عطر ثبت نشده است.')
        self.assertContains(response, 'طعم این عطر ثبت نشده است.')
        self.assertContains(response, 'طبع این عطر ثبت نشده است.')

        self.perfume.tastes.add(Taste.objects.create(name='ملایم'))
        response = self.client.get(self.url)
        self.assertIn(
            'ملایم',
            [option['name'] for option in response.context['product_profile']['tastes'] if option['selected']],
        )
        self.assertNotContains(response, 'id="fragrance-notes"')

    def test_gender_water_handles_empty_and_full_circles(self):
        self.perfume.gender_female_percent = 100
        self.perfume.gender_male_percent = 0
        self.perfume.save()
        response = self.client.get(self.url)
        self.assertContains(response, 'fragrance-gender-fill is-full')
        self.assertContains(response, 'fragrance-gender-fill is-empty')
        self.assertContains(response, 'class="fragrance-water-wave"', count=2)
        self.assertContains(response, '۱۰۰٪')
        self.assertContains(response, '۰٪')

    def test_profile_displays_independent_percentages(self):
        scent = Scent.objects.create(name='مرکبات')
        season = Season.objects.create(name='بهار')
        taste = Taste.objects.create(name='شیرین')
        warm = Nature.objects.create(name='گرم')
        PerfumeScentScore.objects.create(perfume=self.perfume, scent=scent, percent=72)
        PerfumeSeasonScore.objects.create(perfume=self.perfume, season=season, percent=0)
        PerfumeTasteScore.objects.create(perfume=self.perfume, taste=taste, percent=43)
        PerfumeNatureScore.objects.create(perfume=self.perfume, nature=self.perfume.nature, percent=60)
        PerfumeNatureScore.objects.create(perfume=self.perfume, nature=warm, percent=40)

        response = self.client.get(self.url)
        profile = response.context['product_profile']
        self.assertEqual(profile['scents'][0]['percent'], 72)
        self.assertEqual(next(s for s in profile['seasons'] if s['selected'])['percent'], 0)
        self.assertEqual(next(s for s in profile['tastes'] if s['selected'])['percent'], 43)
        self.assertEqual(
            {s['name']: s['percent'] for s in profile['natures'] if s['selected']},
            {'خنک': 60, 'گرم': 40},
        )
        self.assertContains(response, '--scent-percent: 72%')
        self.assertContains(response, '۷۲٪')
        self.assertContains(response, '۰٪')
        self.assertContains(response, '۴۳٪')
        self.assertContains(response, 'stroke-dasharray: 60 100')

        filtered_warm = self.client.get(reverse('products:list'), {'nature': warm.slug})
        self.assertNotIn(self.perfume, filtered_warm.context['perfumes'])
        filtered_cold = self.client.get(reverse('products:list'), {'nature': self.perfume.nature.slug})
        self.assertIn(self.perfume, filtered_cold.context['perfumes'])

    def test_score_fields_reject_out_of_range_percentages(self):
        from django.core.exceptions import ValidationError

        scent = Scent.objects.create(name='مرکبات')
        score = PerfumeScentScore(perfume=self.perfume, scent=scent, percent=101)
        with self.assertRaises(ValidationError):
            score.full_clean()
        score.percent = -1
        with self.assertRaises(ValidationError):
            score.full_clean()

    def test_scent_bars_follow_percentages_and_keep_small_labels_readable(self):
        for name, color, percent in (
            ('رایحه کم', '#F5D800', 20),
            ('رایحه پر', '#121212', 85),
            ('رایحه صفر', '#0088CA', 0),
            ('رایحه نامشخص', '#A94700', None),
            ('رایحه میانه', '#F8E4E9', 60),
        ):
            scent = Scent.objects.create(name=name, color=color)
            PerfumeScentScore.objects.create(perfume=self.perfume, scent=scent, percent=percent)

        response = self.client.get(self.url)
        scents = response.context['product_profile']['scents']
        self.assertEqual([s['percent'] for s in scents], [85, 60, 20, 0, None])
        self.assertEqual(scents[0]['text_color'], '#ffffff')
        self.assertEqual(scents[1]['text_color'], '#17191e')
        self.assertContains(response, '--scent-percent: 85%')
        self.assertContains(response, '--scent-percent: 20%')
        self.assertContains(response, 'class="fragrance-scent-bar"', count=5)
        self.assertContains(response, 'class="fragrance-scent-label"', count=5)
        self.assertContains(response, 'class="fragrance-scent-row is-empty"', count=2)
        self.assertContains(response, 'js/fragrance_chart.js')

    def test_existing_profile_percentages_are_backfilled_without_overwriting_values(self):
        from importlib import import_module
        from types import SimpleNamespace

        from django.apps import apps
        from django.db import connection

        for score_model, attribute_model, field in (
            (PerfumeScentScore, Scent, 'scent'),
            (PerfumeSeasonScore, Season, 'season'),
            (PerfumeTasteScore, Taste, 'taste'),
            (PerfumeNatureScore, Nature, 'nature'),
        ):
            for name, percent in (('قبلی', None), ('صفر', 0), ('مشخص', 37)):
                attribute = attribute_model.objects.create(name=name)
                score_model.objects.create(perfume=self.perfume, **{field: attribute}, percent=percent)

        migration = import_module('apps.products.migrations.0007_fill_existing_profile_percentages')
        migration.fill_missing_percentages(apps, SimpleNamespace(connection=connection))

        for score_model in (PerfumeScentScore, PerfumeSeasonScore, PerfumeTasteScore, PerfumeNatureScore):
            self.assertCountEqual(
                score_model.objects.filter(perfume=self.perfume).values_list('percent', flat=True),
                [100, 0, 37],
            )

    def test_admin_saves_profile_percentages_and_primary_nature(self):
        admin = get_user_model().objects.create_superuser(phone_number='09123456789')
        self.client.force_login(admin)
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=100, stock=1, sku='SAMPLE-50')
        cold = PerfumeNatureScore.objects.create(perfume=self.perfume, nature=self.perfume.nature, percent=60)
        warm = PerfumeNatureScore.objects.create(perfume=self.perfume, nature=Nature.objects.create(name='گرم'), percent=40)
        PerfumeScentScore.objects.create(perfume=self.perfume, scent=Scent.objects.create(name='مرکبات'), percent=50)
        PerfumeSeasonScore.objects.create(perfume=self.perfume, season=Season.objects.create(name='بهار'), percent=30)
        PerfumeTasteScore.objects.create(perfume=self.perfume, taste=Taste.objects.create(name='شیرین'), percent=20)
        url = reverse('admin:products_perfume_change', args=[self.perfume.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)

        from django.http import QueryDict
        from django.forms import CheckboxInput

        data = QueryDict(mutable=True)

        def copy_fields(form):
            for name in form.fields:
                field = form[name]
                value = field.value()
                if isinstance(field.field.widget, CheckboxInput):
                    if value:
                        data[field.html_name] = 'on'
                elif isinstance(value, (list, tuple)):
                    data.setlist(field.html_name, [str(item) for item in value])
                elif value is not None:
                    data[field.html_name] = str(value)

        copy_fields(page.context['adminform'].form)
        for inline in page.context['inline_admin_formsets']:
            formset = inline.formset
            copy_fields(formset.management_form)
            for form in formset.forms:
                copy_fields(form)
                if isinstance(form.instance, PerfumeNatureScore) and form.instance.pk == warm.pk:
                    data[form.add_prefix('percent')] = '80'

        response = self.client.post(url, data)
        if response.status_code != 302:
            self.fail(f"Admin form errors: {response.context['adminform'].form.errors}; "
                      f"{[inline.formset.errors for inline in response.context['inline_admin_formsets']]}")
        warm.refresh_from_db()
        cold.refresh_from_db()
        self.perfume.refresh_from_db()
        self.assertEqual(warm.percent, 80)
        self.assertEqual(cold.percent, 60)
        self.assertEqual(self.perfume.nature_id, warm.nature_id)
    def test_notes_are_grouped_above_description(self):
        rose = Note.objects.create(name='رز', image='notes/rose.jpg')
        vanilla = Note.objects.create(name='وانیل')
        lemon = Note.objects.create(name='لیمو')
        bergamot = Note.objects.create(name='ترنج')
        PerfumeNote.objects.create(perfume=self.perfume, note=vanilla, category='base')
        PerfumeNote.objects.create(perfume=self.perfume, note=rose, category='middle')
        PerfumeNote.objects.create(perfume=self.perfume, note=lemon, category='top', order=2)
        PerfumeNote.objects.create(perfume=self.perfume, note=bergamot, category='top', order=1)

        response = self.client.get(self.url)
        layers = response.context['note_layers']
        self.assertEqual([layer['key'] for layer in layers], ['top', 'middle', 'base'])
        self.assertEqual([note.name for note in layers[0]['notes']], ['ترنج', 'لیمو'])
        self.assertContains(response, f'src="{rose.image.url}"')
        self.assertContains(response, '<span class="note-name">وانیل</span>')
        content = response.content.decode()
        self.assertLess(content.index('id="fragrance-profile"'), content.index('id="fragrance-notes"'))
        self.assertLess(content.index('id="fragrance-notes"'), content.index('id="description"'))

    def test_review_pagination_links_to_visible_section(self):
        user = get_user_model().objects.create_user(phone_number='09123456789')
        Review.objects.bulk_create([
            Review(user=user, perfume=self.perfume, body=f'نظر {i}', is_approved=True)
            for i in range(11)
        ])
        response = self.client.get(self.url)
        self.assertContains(response, '?reviews_page=2#reviews')
        response = self.client.get(self.url, {'reviews_page': 2})
        self.assertContains(response, '?reviews_page=1#reviews')
        self.assertContains(response, 'id="reviews"')

    @patch('apps.products.views.notify_admin_new_review')
    def test_review_submission_returns_to_reviews(self, notify_admin):
        user = get_user_model().objects.create_user(phone_number='09123456789')
        self.client.force_login(user)
        review_url = reverse('products:add_review', kwargs={'slug': self.perfume.slug})

        response = self.client.post(review_url, {'body': 'نظر نمونه'})
        self.assertRedirects(response, f'{self.url}#reviews', fetch_redirect_response=False)
        self.assertTrue(Review.objects.filter(perfume=self.perfume, user=user).exists())
        notify_admin.assert_called_once()

        response = self.client.post(review_url, {'body': ''})
        self.assertRedirects(response, f'{self.url}#reviews', fetch_redirect_response=False)

    def test_nature_filter_excludes_low_percent_nature_scores(self):
        warm = Nature.objects.create(name='گرم')
        cold_dominant = Perfume.objects.create(
            name='عطر خنک',
            slug='cold-dominant',
            brand='رایحا',
            description='<p>توضیحات</p>',
            gender=self.perfume.gender,
            nature=self.perfume.nature,
        )
        PerfumeNatureScore.objects.create(perfume=cold_dominant, nature=self.perfume.nature, percent=80)
        PerfumeNatureScore.objects.create(perfume=cold_dominant, nature=warm, percent=20)

        balanced = Perfume.objects.create(
            name='عطر متعادل',
            slug='balanced-perfume',
            brand='رایحا',
            description='<p>توضیحات</p>',
            gender=self.perfume.gender,
            nature=warm,
        )
        PerfumeNatureScore.objects.create(perfume=balanced, nature=self.perfume.nature, percent=50)
        PerfumeNatureScore.objects.create(perfume=balanced, nature=warm, percent=50)

        warm_filtered = list(self.client.get(reverse('products:list'), {'nature': warm.slug}).context['perfumes'])
        self.assertNotIn(cold_dominant, warm_filtered)
        self.assertIn(balanced, warm_filtered)

        cold_filtered = list(self.client.get(reverse('products:list'), {'nature': self.perfume.nature.slug}).context['perfumes'])
        self.assertIn(cold_dominant, cold_filtered)
        self.assertIn(balanced, cold_filtered)

    def test_remove_moderate_nature_migration_converts_to_balanced_warm_and_cold(self):
        from importlib import import_module
        from types import SimpleNamespace

        from django.apps import apps
        from django.db import connection

        moderate = Nature.objects.create(name='معتدل')
        perfume = Perfume.objects.create(
            name='عطر معتدل',
            slug='moderate-perfume',
            brand='رایحا',
            description='<p>توضیحات</p>',
            gender=self.perfume.gender,
            nature=moderate,
        )
        PerfumeNatureScore.objects.create(perfume=perfume, nature=moderate, percent=100)

        migration = import_module('apps.products.migrations.0008_remove_moderate_nature')
        migration.remove_moderate_nature(apps, SimpleNamespace(connection=connection))

        self.assertFalse(Nature.objects.filter(name='معتدل').exists())
        scores = {
            s.nature.name: s.percent
            for s in PerfumeNatureScore.objects.filter(perfume=perfume).select_related('nature')
        }
        self.assertEqual(scores, {'گرم': 50, 'خنک': 50})
        perfume.refresh_from_db()
        self.assertIsNotNone(perfume.nature)
        self.assertIn(perfume.nature.name, ('گرم', 'خنک'))

    def test_import_perfume_percentages_command(self):
        import json
        import tempfile
        from pathlib import Path
        from django.core.management import call_command

        Nature.objects.get_or_create(name='گرم', defaults={'slug': 'warm'})
        scent = Scent.objects.create(name='مرکبات')
        season = Season.objects.create(name='بهار')
        taste = Taste.objects.create(name='شیرین')
        PerfumeScentScore.objects.create(perfume=self.perfume, scent=scent, percent=100)
        PerfumeSeasonScore.objects.create(perfume=self.perfume, season=season, percent=100)
        PerfumeTasteScore.objects.create(perfume=self.perfume, taste=taste, percent=100)

        payload = {
            'perfumes': [
                {
                    'slug': self.perfume.slug,
                    'name': self.perfume.name,
                    'name_en': self.perfume.name_en,
                    'nature': {'گرم': 75, 'خنک': 25},
                    'scents': {'مرکبات': 82},
                    'seasons': {'بهار': 68},
                    'tastes': {'شیرین': 45},
                }
            ]
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            data_path = Path(tmpdir) / 'percentages.json'
            data_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            call_command('update_perfume_percentages', '--import', str(data_path))

        self.assertEqual(PerfumeScentScore.objects.get(perfume=self.perfume, scent=scent).percent, 82)
        self.assertEqual(PerfumeSeasonScore.objects.get(perfume=self.perfume, season=season).percent, 68)
        self.assertEqual(PerfumeTasteScore.objects.get(perfume=self.perfume, taste=taste).percent, 45)
        nature_map = {
            s.nature.name: s.percent
            for s in PerfumeNatureScore.objects.filter(perfume=self.perfume).select_related('nature')
        }
        self.assertEqual(nature_map, {'گرم': 75, 'خنک': 25})
        self.perfume.refresh_from_db()
        self.assertEqual(self.perfume.nature.name, 'گرم')
