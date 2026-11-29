# -*- coding: utf-8 -*-
"""Список публикаций раздела «Наука»: контракт, на котором стоит экран.

Экран ждёт компактные записи и показатели. Если ответ перестанет быть
компактным, страница снова начнёт отдавать мегабайты аннотаций — именно так
«Загрузка публикаций…» затягивалась на production. Отдельно закреплено, что
отсутствие паспорта темы даёт внятную ошибку 503: интерфейс показывает её и
кнопку повтора, а не пустой список и не вечную загрузку.
"""
from __future__ import annotations

from app.db import execute
from app.utils import now_iso


def _seed_passport() -> None:
    execute(
        "INSERT INTO science_topic_passports"
        " (id, title, version, status, directions, categories)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ("pass-list", "Тема для проверки списка", 3, "active",
         '[{"code": "DIR-1", "title": "Направление"}]',
         '[{"code": "DIRECT", "title": "Прямая тематика"},'
         ' {"code": "INSUFFICIENT", "title": "Недостаточно данных"}]'),
    )


def _seed_publication(
    publication_id: str,
    title: str,
    year: int,
    stage: str,
    source_kind: str,
    abstract: str | None = None,
) -> None:
    execute(
        "INSERT INTO science_publications (id, title_ru, pub_type, year,"
        " date_precision, stage, source_record_id, source_system, imported_at,"
        " abstract_ru, keywords_ru, source_kind, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (publication_id, title, "article", year, "year", stage, publication_id,
         "demo" if source_kind == "demo" else "elibrary", now_iso(), abstract,
         '["ключевое слово"]', source_kind, now_iso()),
    )


def test_list_returns_compact_items_and_filters(api, users):
    _seed_passport()
    _seed_publication("PUB-1", "Объяснимость моделей", 2025, "published",
                      "elibrary", "Аннотация, которая не нужна списку")
    _seed_publication("PUB-2", "Демонстрационная работа", 2024, "submitted", "demo")

    response = api.get("/api/science/publications", login="prorector")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total"] == 2
    assert len(body["items"]) == 2
    first = body["items"][0]
    # Компактная запись: текста аннотации и ключевых слов в списке нет.
    assert "abstract_ru" not in first
    assert "keywords_ru" not in first
    assert {"id", "title_ru", "stage", "stage_title", "source_kind",
            "category_title", "topic_state_title", "authors"} <= set(first)
    assert body["stats"]["unique_works_total"] == 2
    assert body["stats"]["passport_version"] == 3
    assert body["filters"]["years"] == [2025, 2024]
    assert {item["code"] for item in body["filters"]["sources"]} == {
        "demo", "elibrary", "scopus"}
    assert body["demo_notice"]

    by_stage = api.get("/api/science/publications", login="prorector",
                       params={"stage": "submitted"}).json()
    assert by_stage["total"] == 1
    assert by_stage["items"][0]["id"] == "PUB-2"

    by_query = api.get("/api/science/publications", login="prorector",
                       params={"q": "объяснимость"}).json()
    assert by_query["total"] == 1
    assert by_query["items"][0]["id"] == "PUB-1"


def test_full_records_stay_available_for_export(api, users):
    _seed_passport()
    _seed_publication("PUB-1", "Объяснимость моделей", 2025, "published",
                      "elibrary", "Аннотация для карточки и выгрузки")

    response = api.get("/api/science/publications", login="prorector",
                       params={"full": "true"})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["abstract_ru"] == (
        "Аннотация для карточки и выгрузки")


def test_list_is_paginated_and_totals_cover_all_filtered_items(api, users):
    _seed_passport()
    for index in range(5):
        _seed_publication(f"PAG-{index}", f"Работа {index}", 2025 - index,
                          "published", "elibrary")

    first = api.get("/api/science/publications", login="prorector",
                    params={"limit": 2}).json()
    assert first["total"] == 5, "total — все работы под фильтром, а не страница"
    assert len(first["items"]) == 2
    assert (first["limit"], first["offset"]) == (2, 0)
    # Показатели считаются по всем работам, а не по видимой странице.
    assert first["stats"]["unique_works_total"] == 5

    second = api.get("/api/science/publications", login="prorector",
                     params={"limit": 2, "offset": 2}).json()
    assert second["total"] == 5
    first_ids = {item["id"] for item in first["items"]}
    second_ids = {item["id"] for item in second["items"]}
    assert len(second_ids) == 2
    assert first_ids.isdisjoint(second_ids), "страницы не повторяют записи"

    tail = api.get("/api/science/publications", login="prorector",
                   params={"limit": 2, "offset": 4}).json()
    assert len(tail["items"]) == 1

    beyond = api.get("/api/science/publications", login="prorector",
                     params={"limit": 2, "offset": 100}).json()
    assert beyond["items"] == []
    assert beyond["total"] == 5


def test_default_page_is_bounded(api, users):
    """Без limit сервер отдаёт страницу, а не весь список.

    Именно этот ответ весом около 2 МБ на 2486 работ и выглядел как
    зависшая страница, пока список не стал постраничным.
    """
    _seed_passport()
    for index in range(120):
        _seed_publication(f"BULK-{index:03d}", f"Работа {index}", 2025,
                          "published", "elibrary")

    body = api.get("/api/science/publications", login="prorector").json()
    assert body["total"] == 120
    assert body["limit"] == 50, "размер страницы по умолчанию"
    assert len(body["items"]) == 50


def test_page_size_is_validated(api, users):
    _seed_passport()
    too_big = api.get("/api/science/publications", login="prorector",
                      params={"limit": 101})
    assert too_big.status_code == 422, "больше 100 записей за раз не отдаём"
    zero = api.get("/api/science/publications", login="prorector",
                   params={"limit": 0})
    assert zero.status_code == 422


def test_missing_passport_is_explained_not_silent(api, users):
    response = api.get("/api/science/publications", login="prorector")
    assert response.status_code == 503, response.text
    assert "Паспорт темы не настроен" in response.json()["detail"]
