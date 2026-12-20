"""Display data for the fragrance profile on the product detail page."""

import re

from .models import PerfumeNote


def _normalized_name(name):
    return ' '.join(name.translate(str.maketrans('يك', 'یک')).split())


def _attribute_options(selected, standard_options, percentages=None):
    """Include the standard choices and any additional names saved for the product."""
    selected = list(selected)
    if not selected:
        return []

    percentages = percentages or {}
    selected_by_name = {_normalized_name(item.name): item for item in selected}
    options = []
    for name, tone in standard_options:
        item = selected_by_name.pop(_normalized_name(name), None)
        percent = percentages.get(item.pk) if item else None
        options.append({
            'name': item.name if item else name,
            'tone': tone,
            'selected': item is not None,
            'percent': percent,
            'has_percent': percent is not None,
            'icon': getattr(item, 'icon', None),
        })
    for item in selected_by_name.values():
        percent = percentages.get(item.pk)
        options.append({
            'name': item.name,
            'tone': 'other',
            'selected': True,
            'percent': percent,
            'has_percent': percent is not None,
            'icon': getattr(item, 'icon', None),
        })
    return options


def _scored_options(scores, attribute, standard_options, legacy=None):
    scores = list(scores)
    if not scores:
        return _attribute_options([legacy] if legacy else [], standard_options)
    items = [getattr(score, attribute) for score in scores]
    percentages = {
        getattr(score, attribute + '_id'): score.percent for score in scores
    }
    return _attribute_options(items, standard_options, percentages)


_SCENT_COLORS = {
    'دریایی': '#00B9ED',
    'مرکبات': '#F5D800',
    'مرکباتی': '#F5D800',
    'اوزونیک': '#EAF7F6',
    'آبزی': '#00DCD9',
    'آبزی (آکواتیک)': '#00DCD9',
    'گیاهی': '#426D08',
    'معطر': '#79A319',
    'آروماتیک': '#567B00',
    'آروماتیک (خوشبو)': '#567B00',
    'تند و تازه': '#FF6248',
    'اسطوخودوس': '#AD7BFF',
    'خنک': '#0088CA',
    'پودری': '#F8E4E9',
    'چوبی': '#A94700',
    'مشک': '#69503C',
    'حیوانی': '#A94700',
}
_FALLBACK_COLORS = ('#D6A36B', '#A8C7A1', '#A7BCE3', '#D6B0D8', '#E9B3A1')


def _scent_text_color(color):
    """Choose readable ink for the configured scent color."""
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    luminance = sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
    dark_luminance = 0.0092  # #17191e
    dark_contrast = (luminance + 0.05) / (dark_luminance + 0.05)
    light_contrast = 1.05 / (luminance + 0.05)
    return '#17191e' if dark_contrast >= light_contrast else '#ffffff'


def _scent_rows(scores):
    rows = []
    scores = sorted(scores, key=lambda score: (score.percent is None, -(score.percent or 0)))
    for index, score in enumerate(scores):
        scent = score.scent
        color = scent.color.upper()
        if color == '#D4A574' or not re.fullmatch(r'#[0-9A-F]{6}', color):
            color = _SCENT_COLORS.get(_normalized_name(scent.name), _FALLBACK_COLORS[index % len(_FALLBACK_COLORS)])
        rows.append({
            'name': scent.name,
            'color': color,
            'text_color': _scent_text_color(color),
            'percent': score.percent,
            'has_percent': score.percent is not None,
        })
    return rows


def build_product_profile(perfume):
    seasons = _scored_options(perfume.season_scores.all(), 'season', (
        ('بهار', 'spring'), ('تابستان', 'summer'), ('پاییز', 'autumn'), ('زمستان', 'winter'),
    ))
    tastes = _scored_options(perfume.taste_scores.all(), 'taste', (
        ('ترش', 'sour'), ('تلخ', 'bitter'), ('تند', 'spicy'), ('شیرین', 'sweet'),
    ))
    natures = _scored_options(perfume.nature_scores.all(), 'nature', (
        ('خنک', 'cold'), ('معتدل', 'moderate'), ('گرم', 'warm'),
    ), legacy=perfume.nature)
    return {
        'scents': _scent_rows(perfume.scent_scores.all()),
        'seasons': seasons,
        'tastes': tastes,
        'natures': natures,
        'male_percent': max(0, min(100, perfume.gender_male_percent)),
        'female_percent': max(0, min(100, perfume.gender_female_percent)),
    }


def build_note_layers(perfume):
    """Group the prefetched notes in their fragrance pyramid order."""
    notes_by_category = {category.value: [] for category in PerfumeNote.NoteCategory}
    for perfume_note in perfume.perfume_notes.all():
        if perfume_note.category in notes_by_category:
            notes_by_category[perfume_note.category].append(perfume_note.note)

    return [
        {
            'key': category.value,
            'title': category.label,
            'notes': notes_by_category[category.value],
        }
        for category in PerfumeNote.NoteCategory
        if notes_by_category[category.value]
    ]
