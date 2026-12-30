from django.db import migrations


def _normalized(name):
    return ' '.join((name or '').translate(str.maketrans('يك', 'یک')).split())


def remove_moderate_nature(apps, schema_editor):
    alias = schema_editor.connection.alias
    Nature = apps.get_model('products', 'Nature')
    Perfume = apps.get_model('products', 'Perfume')
    PerfumeNatureScore = apps.get_model('products', 'PerfumeNatureScore')

    all_natures = list(Nature.objects.using(alias).all())
    moderate_natures = [n for n in all_natures if _normalized(n.name) == 'معتدل']
    if not moderate_natures:
        return

    moderate_ids = [n.pk for n in moderate_natures]
    affected_ids = set(
        Perfume.objects.using(alias)
        .filter(nature_id__in=moderate_ids)
        .values_list('pk', flat=True)
    )
    affected_ids.update(
        PerfumeNatureScore.objects.using(alias)
        .filter(nature_id__in=moderate_ids)
        .values_list('perfume_id', flat=True)
    )

    if affected_ids:
        warm = next((n for n in all_natures if _normalized(n.name) == 'گرم'), None)
        if warm is None:
            warm = Nature.objects.using(alias).create(name='گرم', slug='گرم', order=0)

        cold = next((n for n in all_natures if _normalized(n.name) in ('خنک', 'سرد')), None)
        if cold is None:
            cold = Nature.objects.using(alias).create(name='خنک', slug='خنک', order=1)

        PerfumeNatureScore.objects.using(alias).filter(
            perfume_id__in=affected_ids,
            nature_id__in=moderate_ids,
        ).delete()

        for perfume_id in affected_ids:
            existing_scores = list(
                PerfumeNatureScore.objects.using(alias)
                .filter(perfume_id=perfume_id)
                .select_related('nature')
            )
            existing_nature_ids = {s.nature_id for s in existing_scores}

            if warm.pk not in existing_nature_ids:
                existing_scores.append(
                    PerfumeNatureScore.objects.using(alias).create(
                        perfume_id=perfume_id,
                        nature_id=warm.pk,
                        percent=50,
                    )
                )
            if cold.pk not in existing_nature_ids:
                existing_scores.append(
                    PerfumeNatureScore.objects.using(alias).create(
                        perfume_id=perfume_id,
                        nature_id=cold.pk,
                        percent=50,
                    )
                )

            primary = min(
                existing_scores,
                key=lambda s: (
                    s.percent is None,
                    -(s.percent or 0),
                    s.nature.order if s.nature_id not in (warm.pk, cold.pk) else (
                        warm.order if s.nature_id == warm.pk else cold.order
                    ),
                    s.nature_id,
                ),
                default=None,
            )
            Perfume.objects.using(alias).filter(pk=perfume_id).update(
                nature_id=primary.nature_id if primary else None
            )

    Nature.objects.using(alias).filter(pk__in=moderate_ids).delete()


class Migration(migrations.Migration):
    dependencies = [('products', '0007_fill_existing_profile_percentages')]

    operations = [
        migrations.RunPython(remove_moderate_nature, migrations.RunPython.noop),
    ]
