from django.db import migrations


def fill_missing_percentages(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model_name in (
        'PerfumeScentScore',
        'PerfumeSeasonScore',
        'PerfumeTasteScore',
        'PerfumeNatureScore',
    ):
        score_model = apps.get_model('products', model_name)
        score_model.objects.using(alias).filter(percent__isnull=True).update(percent=100)


class Migration(migrations.Migration):
    dependencies = [('products', '0006_fragrance_profile_scores')]

    operations = [
        migrations.RunPython(fill_missing_percentages, migrations.RunPython.noop),
    ]
