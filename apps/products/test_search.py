from django.test import TestCase, Client
from django.urls import reverse

from apps.products.models import Gender, Note, Perfume, PerfumeNote, PerfumeVariant, Scent, ScentFamily
from apps.products.search import damerau_levenshtein, normalize_text, search_perfumes


class SearchEngineUnitTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.male = Gender.objects.create(name='مردانه', slug='مردانه')
        self.female = Gender.objects.create(name='زنانه', slug='زنانه')

        self.aventus = Perfume.objects.create(
            name='عطر کرید اونتوس Creed Aventus',
            name_en='Creed Aventus',
            slug='creed-aventus',
            brand='کرید (Creed)',
            description='<p>عطر مشهور و محبوب با رایحه آناناس و چوب.</p>',
            gender=self.male,
            is_active=True,
            views_count=100,
        )
        PerfumeVariant.objects.create(perfume=self.aventus, size=50, price=500000, stock=5, sku='AVENTUS-50')

        self.sauvage = Perfume.objects.create(
            name='عطر ساواج الکسیر دیور Dior Sauvage Elixir',
            name_en='Dior Sauvage Elixir',
            slug='dior-sauvage-elixir',
            brand='دیور (Dior)',
            description='<p>عطر گرم و ادویه‌ای مردانه.</p>',
            gender=self.male,
            is_active=True,
            views_count=80,
        )
        PerfumeVariant.objects.create(perfume=self.sauvage, size=50, price=600000, stock=3, sku='SAUVAGE-50')

        self.blue_chanel = Perfume.objects.create(
            name='عطر بلو شنل Bleu de Chanel',
            name_en='Bleu de Chanel',
            slug='bleu-de-chanel',
            brand='شنل (Chanel)',
            description='<p>عطر خنک و چوبی.</p>',
            gender=self.male,
            is_active=True,
            views_count=50,
        )
        PerfumeVariant.objects.create(perfume=self.blue_chanel, size=50, price=550000, stock=2, sku='BLEU-50')

        self.inactive = Perfume.objects.create(
            name='عطر اونتوس غیرفعال',
            name_en='Inactive Aventus',
            slug='inactive-aventus',
            brand='کرید',
            description='<p>نباید نمایش داده شود.</p>',
            gender=self.male,
            is_active=False,
        )

        self.vanilla_note = Note.objects.create(name='وانیل', slug='وانیل')
        PerfumeNote.objects.create(perfume=self.blue_chanel, note=self.vanilla_note, category='base')

        self.woody = Scent.objects.create(name='چوبی', slug='چوبی')
        self.blue_chanel.scents.add(self.woody)

        self.oriental = ScentFamily.objects.create(name='شرقی', slug='شرقی')
        self.sauvage.scent_families.add(self.oriental)

    def test_damerau_levenshtein_basics(self):
        self.assertEqual(damerau_levenshtein('اونتوس', 'اونتول'), 1)
        self.assertEqual(damerau_levenshtein('اونتوس', 'اونوتس'), 1)
        self.assertEqual(damerau_levenshtein('aventus', 'aventol'), 2)
        self.assertEqual(damerau_levenshtein('aventus', 'avntus'), 1)

    def test_normalize_text_variants(self):
        self.assertEqual(normalize_text('آي\u200cفون كـل'), 'ای فون کل')
        self.assertEqual(normalize_text('  Creed   Aventus! '), 'creed aventus')

    def test_typo_persian_aventol_finds_aventus(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'اونتول')
        self.assertEqual(total, 1)
        self.assertEqual(results[0].pk, self.aventus.pk)

    def test_transposition_persian_finds_aventus(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'اونوتس')
        self.assertEqual(total, 1)
        self.assertEqual(results[0].pk, self.aventus.pk)

    def test_english_typo_finds_perfume(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'aventol')
        self.assertEqual(total, 1)
        self.assertEqual(results[0].pk, self.aventus.pk)

    def test_phonetic_persian_finds_sauvage(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'صاواج')
        self.assertGreaterEqual(total, 1)
        self.assertEqual(results[0].pk, self.sauvage.pk)

    def test_joined_words_finds_blue_chanel(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'بلوشنل')
        self.assertGreaterEqual(total, 1)
        self.assertEqual(results[0].pk, self.blue_chanel.pk)

    def test_multi_token_with_typo_ranks_best_first(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'کرید اونتول')
        self.assertGreaterEqual(total, 1)
        self.assertEqual(results[0].pk, self.aventus.pk)

    def test_stop_word_prefix_does_not_match_all(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'عطر اونتول')
        self.assertEqual(total, 1)
        self.assertEqual(results[0].pk, self.aventus.pk)

    def test_note_search_with_typo(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'وانیـل')
        self.assertEqual(total, 1)
        self.assertEqual(results[0].pk, self.blue_chanel.pk)

    def test_unrelated_query_returns_empty(self):
        results, total = search_perfumes(Perfume.objects.filter(is_active=True), 'تلویزیون')
        self.assertEqual(total, 0)
        self.assertEqual(results, [])

    def test_live_search_api_returns_aventus_for_aventol(self):
        res = self.client.get(reverse('products:live_search'), {'q': 'اونتول'})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['results'][0]['slug'], 'creed-aventus')

    def test_search_view_returns_aventus_for_aventol(self):
        res = self.client.get(reverse('products:search'), {'q': 'اونتول'})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'کرید اونتوس')
        self.assertNotContains(res, 'اونتوس غیرفعال')

    def test_product_list_search_and_explicit_sort(self):
        res = self.client.get(reverse('products:list'), {'q': 'اونتول'})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'کرید اونتوس')

        res_sorted = self.client.get(reverse('products:list'), {'q': 'ساوج', 'sort': 'price_low'})
        self.assertEqual(res_sorted.status_code, 200)
        self.assertContains(res_sorted, 'ساواج الکسیر')
