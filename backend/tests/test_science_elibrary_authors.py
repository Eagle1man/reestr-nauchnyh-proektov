# -*- coding: utf-8 -*-
"""Страница показателей авторов eLIBRARY: последний снимок, поиск, сортировка."""
from __future__ import annotations

import json

from app.db import execute


def _author(author_id: str, name: str, spin: str = "") -> None:
    execute(
        "INSERT OR REPLACE INTO science_elibrary_authors"
        " (author_id, org_id, collected_at, raw) VALUES (?,?,?,?)",
        (author_id, "3516", "2026-11-28T00:00:00+00:00",
         json.dumps({"source": "013"})),
    )
    raw = json.dumps({"name": {"last": name, "first": "Иван", "middle": "Иванович",
                               "spin": spin}}, ensure_ascii=False)
    execute(
        "INSERT INTO science_author_metrics"
        " (id, person_id, author_id, source, collected_at, documents, citations, h_index, raw)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (f"metric-{author_id}-old", None, author_id, "elibrary_api",
         "2026-11-01T00:00:00+00:00", 5, 10, 2, raw),
    )
    execute(
        "INSERT INTO science_author_metrics"
        " (id, person_id, author_id, source, collected_at, documents, citations, h_index, raw)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (f"metric-{author_id}-new", None, author_id, "elibrary_api",
         "2026-11-28T00:00:00+00:00", 10, 20, 4, raw),
    )


def test_latest_metrics_search_and_sort(api, users) -> None:
    _author("111", "Иванов", "1111-2222")
    _author("222", "Петров", "3333-4444")

    response = api.get("/api/science/elibrary-authors", login="leader1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 2
    assert body["summary"]["authors"] == 2
    assert body["summary"]["documents"] == 20
    assert body["summary"]["citations"] == 40
    assert body["summary"]["h_index_max"] == 4
    first = {item["author_id"]: item for item in body["items"]}
    assert first["111"]["documents"] == 10
    assert first["111"]["spin"] == "1111-2222"

    search = api.get("/api/science/elibrary-authors", login="leader1",
                     params={"q": "111"}).json()
    assert search["total"] == 1
    assert search["items"][0]["author_id"] == "111"

    sorted_items = api.get("/api/science/elibrary-authors", login="leader1",
                           params={"sort": "documents", "order": "desc"}).json()["items"]
    assert [item["documents"] for item in sorted_items] == [10, 10]
