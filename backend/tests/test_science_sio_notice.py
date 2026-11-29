# -*- coding: utf-8 -*-
"""После XML SIO интерфейс не утверждает, что аннотаций нет."""
from app.api.science import _notice, _publication_summary


def test_summary_omits_heavy_fields() -> None:
    publication = {
        "id": "p1", "type": "article", "title_ru": "Работа", "title_en": None,
        "year": 2026, "doi": None, "edn": None, "scopus_eid": None,
        "venue_title": "Журнал", "stage": "published", "stage_title": "Опубликована",
        "source_kind": "elibrary", "source_kind_title": "eLIBRARY",
        "needs_author": False, "category_title": "Недостаточно данных",
        "topic_state_title": "Ожидает анализа",
        "authors": [{"name": "Иванов И.И.", "person_id": "person-1"}],
        "abstract_ru": "Очень длинная аннотация", "keywords_ru": ["наука"],
    }
    summary = _publication_summary(publication)
    assert "abstract_ru" not in summary
    assert "keywords_ru" not in summary
    assert summary["authors"] == [{"name": "Иванов И.И."}]


def test_notice_reflects_official_sio_export() -> None:
    stats = {
        "real_total": 2486,
        "elibrary_total": 2486,
        "scopus_total": 0,
        "demo_total": 0,
        "real_without_abstract": 236,
    }
    text = _notice(stats)
    assert "официальный XML-экспорт SIO" in text
    assert "Аннотации доступны у 2250 работ" in text
    assert "236 остаются без аннотации" in text
