from django.db import migrations, models
import django.core.validators
import django.db.models.deletion


def copy_profile_scores(apps, schema_editor):
    alias = schema_editor.connection.alias
    Perfume = apps.get_model('products', 'Perfume')
    for field, target, model in (
        ('scents', 'scent', 'PerfumeScentScore'),
        ('seasons', 'season', 'PerfumeSeasonScore'),
        ('tastes', 'taste', 'PerfumeTasteScore'),
    ):
        old_table = Perfume._meta.get_field(field).remote_field.through
        Score = apps.get_model('products', model)
        rows = old_table.objects.using(alias).values_list('perfume_id', target + '_id')
        Score.objects.using(alias).bulk_create(
            [Score(perfume_id=p, **{target + '_id': value}) for p, value in rows],
            batch_size=1000,
        )
    NatureScore = apps.get_model('products', 'PerfumeNatureScore')
    rows = Perfume.objects.using(alias).exclude(nature_id=None).values_list('pk', 'nature_id')
    NatureScore.objects.using(alias).bulk_create(
        [NatureScore(perfume_id=p, nature_id=n) for p, n in rows], batch_size=1000,
    )


def restore_profile_relations(apps, schema_editor):
    alias = schema_editor.connection.alias
    Perfume = apps.get_model('products', 'Perfume')
    for field, target, model in (
        ('scents', 'scent', 'PerfumeScentScore'),
        ('seasons', 'season', 'PerfumeSeasonScore'),
        ('tastes', 'taste', 'PerfumeTasteScore'),
    ):
        old_table = Perfume._meta.get_field(field).remote_field.through
        Score = apps.get_model('products', model)
        rows = Score.objects.using(alias).values_list('perfume_id', target + '_id')
        old_table.objects.using(alias).bulk_create(
            [old_table(perfume_id=p, **{target + '_id': value}) for p, value in rows],
            batch_size=1000,
        )


class Migration(migrations.Migration):
    dependencies = [('products', '0005_scent_family_fk_to_m2m')]

    operations = [
        migrations.AlterField(
            model_name="perfume",
            name="gender_female_percent",
            field=models.PositiveIntegerField(
                default=50,
                help_text="درصد مناسب بودن برای خانم\u200cها",
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(100),
                ],
                verbose_name="درصد زنانه",
            ),
        ),
        migrations.AlterField(
            model_name="perfume",
            name="gender_male_percent",
            field=models.PositiveIntegerField(
                default=50,
                help_text="درصد مناسب بودن برای آقایان",
                validators=[
                    django.core.validators.MinValueValidator(0),
                    django.core.validators.MaxValueValidator(100),
                ],
                verbose_name="درصد مردانه",
            ),
        ),
        migrations.CreateModel(
            name="PerfumeNatureScore",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "percent",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="شدت این ویژگی از ۰ تا ۱۰۰. برای درصد نامشخص خالی بگذارید.",
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(0),
                            django.core.validators.MaxValueValidator(100),
                        ],
                        verbose_name="درصد",
                    ),
                ),
                (
                    "nature",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="products.nature",
                        verbose_name="طبع",
                    ),
                ),
                (
                    "perfume",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="nature_scores",
                        to="products.perfume",
                    ),
                ),
            ],
            options={
                "verbose_name": "درصد طبع",
                "verbose_name_plural": "درصد طبع\u200cها",
                "ordering": ("nature__order", "nature__name"),
                "abstract": False,
            },
        ),
        migrations.AddField(
            model_name="perfume",
            name="natures",
            field=models.ManyToManyField(
                blank=True,
                related_name="profile_perfumes",
                through="products.PerfumeNatureScore",
                to="products.nature",
                verbose_name="طبع\u200cها",
            ),
        ),
        migrations.CreateModel(
            name="PerfumeScentScore",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "percent",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="شدت این ویژگی از ۰ تا ۱۰۰. برای درصد نامشخص خالی بگذارید.",
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(0),
                            django.core.validators.MaxValueValidator(100),
                        ],
                        verbose_name="درصد",
                    ),
                ),
                (
                    "perfume",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="scent_scores",
                        to="products.perfume",
                    ),
                ),
                (
                    "scent",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="products.scent",
                        verbose_name="رایحه",
                    ),
                ),
            ],
            options={
                "verbose_name": "درصد رایحه",
                "verbose_name_plural": "درصد رایحه\u200cها",
                "ordering": ("scent__order", "scent__name"),
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="PerfumeSeasonScore",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "percent",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="شدت این ویژگی از ۰ تا ۱۰۰. برای درصد نامشخص خالی بگذارید.",
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(0),
                            django.core.validators.MaxValueValidator(100),
                        ],
                        verbose_name="درصد",
                    ),
                ),
                (
                    "perfume",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="season_scores",
                        to="products.perfume",
                    ),
                ),
                (
                    "season",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="products.season",
                        verbose_name="فصل",
                    ),
                ),
            ],
            options={
                "verbose_name": "درصد فصل",
                "verbose_name_plural": "درصد فصل\u200cها",
                "ordering": ("season__order", "season__name"),
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="PerfumeTasteScore",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "percent",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="شدت این ویژگی از ۰ تا ۱۰۰. برای درصد نامشخص خالی بگذارید.",
                        null=True,
                        validators=[
                            django.core.validators.MinValueValidator(0),
                            django.core.validators.MaxValueValidator(100),
                        ],
                        verbose_name="درصد",
                    ),
                ),
                (
                    "perfume",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="taste_scores",
                        to="products.perfume",
                    ),
                ),
                (
                    "taste",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="products.taste",
                        verbose_name="طعم",
                    ),
                ),
            ],
            options={
                "verbose_name": "درصد طعم",
                "verbose_name_plural": "درصد طعم\u200cها",
                "ordering": ("taste__order", "taste__name"),
                "abstract": False,
            },
        ),
        migrations.AddConstraint(
            model_name="perfumenaturescore",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("percent__isnull", True),
                    models.Q(("percent__gte", 0), ("percent__lte", 100)),
                    _connector="OR",
                ),
                name="products_perfumenaturescore_percent_range",
            ),
        ),
        migrations.AlterUniqueTogether(
            name="perfumenaturescore",
            unique_together={("perfume", "nature")},
        ),
        migrations.AddConstraint(
            model_name="perfumescentscore",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("percent__isnull", True),
                    models.Q(("percent__gte", 0), ("percent__lte", 100)),
                    _connector="OR",
                ),
                name="products_perfumescentscore_percent_range",
            ),
        ),
        migrations.AlterUniqueTogether(
            name="perfumescentscore",
            unique_together={("perfume", "scent")},
        ),
        migrations.AddConstraint(
            model_name="perfumeseasonscore",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("percent__isnull", True),
                    models.Q(("percent__gte", 0), ("percent__lte", 100)),
                    _connector="OR",
                ),
                name="products_perfumeseasonscore_percent_range",
            ),
        ),
        migrations.AlterUniqueTogether(
            name="perfumeseasonscore",
            unique_together={("perfume", "season")},
        ),
        migrations.AddConstraint(
            model_name="perfumetastescore",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("percent__isnull", True),
                    models.Q(("percent__gte", 0), ("percent__lte", 100)),
                    _connector="OR",
                ),
                name="products_perfumetastescore_percent_range",
            ),
        ),
        migrations.AlterUniqueTogether(
            name="perfumetastescore",
            unique_together={("perfume", "taste")},
        ),
        migrations.RunPython(copy_profile_scores, restore_profile_relations),
        migrations.RemoveField(model_name='perfume', name='scents'),
        migrations.RemoveField(model_name='perfume', name='seasons'),
        migrations.RemoveField(model_name='perfume', name='tastes'),
        migrations.AddField(
            model_name="perfume",
            name="scents",
            field=models.ManyToManyField(
                blank=True,
                related_name="perfumes",
                through="products.PerfumeScentScore",
                to="products.scent",
                verbose_name="رایحه\u200cها",
            ),
        ),
        migrations.AddField(
            model_name="perfume",
            name="seasons",
            field=models.ManyToManyField(
                blank=True,
                related_name="perfumes",
                through="products.PerfumeSeasonScore",
                to="products.season",
                verbose_name="فصل\u200cها",
            ),
        ),
        migrations.AddField(
            model_name="perfume",
            name="tastes",
            field=models.ManyToManyField(
                blank=True,
                related_name="perfumes",
                through="products.PerfumeTasteScore",
                to="products.taste",
                verbose_name="طعم\u200cها",
            ),
        ),
    ]
