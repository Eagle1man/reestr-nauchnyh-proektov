# -*- coding: utf-8 -*-
"""Импорт XML SIO: поля, авторы организации и идемпотентность."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

from app.db import query, query_one

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "elibrary_xml_import.py"
_spec = importlib.util.spec_from_file_location("elibrary_xml_import", SCRIPT)
assert _spec and _spec.loader
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<items><item id="41717632">
<linkurl>https://elibrary.ru/item.asp?id=41717632</linkurl>
<genre>статья в журнале</genre><type>научная статья</type>
<source><journal><title>Наука и образование</title><issn>2219-0279</issn></journal>
<issue><year>2020</year><number>1</number></issue></source>
<pages>24-28</pages><language>RU</language><cited>36</cited><dateindexed>17.01.2020</dateindexed>
<titles><title lang="RU">ТЕСТОВАЯ ПУБЛИКАЦИЯ</title><title lang="EN">TEST PUBLICATION</title></titles>
<authors><author num="1"><lastname>Иванов</lastname><initials>Иван Иванович</initials>
<authorid>861872</authorid><aboutauthor>доцент</aboutauthor><affiliations><affiliation>
<orgname>Южный университет (ИУБиП)</orgname><orgid>3516</orgid></affiliation></affiliations>
</author></authors>
<abstracts><abstract lang="RU">Русская аннотация</abstract><abstract lang="EN">English abstract</abstract></abstracts>
<keywords><keyword lang="RU">наука</keyword><keyword lang="RU">образование</keyword>
<keyword lang="EN">science</keyword></keywords>
</item></items>"""


def test_parse_fields() -> None:
    item = ET.fromstring(SAMPLE).find("item")
    assert sync.title_pair(item) == ("ТЕСТОВАЯ ПУБЛИКАЦИЯ", "TEST PUBLICATION")
    assert sync.abstract_pair(item) == ("Русская аннотация", "English abstract")
    assert sync.keyword_pair(item) == (["наука", "образование"], ["science"])
    assert sync.publication_year(item) == 2020
    assert sync.publication_type(item) == "article"
    assert sync.venue_data(item)["issn"] == "2219-0279"


SAMPLE_LATIN = """<?xml version="1.0" encoding="UTF-8"?>
<items><item id="41717633">
<genre>статья в журнале</genre><type>научная статья</type>
<source><journal><title>Наука и образование</title><issn>2219-0279</issn></journal>
<issue><year>2020</year><number>1</number></issue></source>
<pages>24-28</pages><language>RU</language>
<titles><title lang="RU">ТЕСТОВАЯ ПУБЛИКАЦИЯ 2</title></titles>
<authors><author num="1"><lastname>Orlov</lastname><initials>A. S.</initials>
<authorid>999001</authorid><aboutauthor>доцент</aboutauthor><affiliations><affiliation>
<orgname>PEI HE SU (IMBL)</orgname><orgid>3516</orgid></affiliation></affiliations>
</author></authors>
</item></items>"""


def test_import_is_idempotent(tmp_path) -> None:
    path = tmp_path / "sio.xml"
    path.write_text(SAMPLE, encoding="utf-8")
    assert sync.import_file(path, "3516", None, 1, False) == 0
    assert sync.import_file(path, "3516", None, 1, False) == 0

    assert query("SELECT COUNT(*) AS n FROM science_publications")[0]["n"] == 1
    assert query("SELECT COUNT(*) AS n FROM science_publication_authors")[0]["n"] == 1
    publication = query_one("SELECT * FROM science_publications")
    assert publication["source_record_id"] == "41717632"
    assert publication["source_kind"] == "elibrary"
    assert publication["university_owned"] == 1
    assert json.loads(publication["keywords_ru"]) == ["наука", "образование"]
    assert json.loads(publication["keywords_en"]) == ["science"]
    assert query("SELECT COUNT(*) AS n FROM persons WHERE full_name='Иванов Иван Иванович'")[0]["n"] == 1


def test_import_localizes_latin_author(tmp_path) -> None:
    path = tmp_path / "sio-latin.xml"
    path.write_text(SAMPLE_LATIN, encoding="utf-8")
    assert sync.import_file(path, "3516", None, 1, False) == 0

    assert query("SELECT COUNT(*) AS n FROM persons WHERE full_name='Orlov A. S.'")[0]["n"] == 0
    person = query_one("SELECT * FROM persons WHERE full_name='Орлов А.С.'")
    assert person is not None
    assert person["work_place"] == "Южный университет (ИУБиП)"
