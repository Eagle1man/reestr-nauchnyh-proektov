# -*- coding: utf-8 -*-
"""Разбор ответов XML API eLIBRARY (013 и 024)."""
from __future__ import annotations

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "elibrary_sync.py"
_spec = importlib.util.spec_from_file_location("elibrary_sync", SCRIPT)
assert _spec and _spec.loader
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


def test_parse_org_authors() -> None:
    root = ET.fromstring(
        "<root><request><orgid>3516</orgid></request>"
        "<authors numOfItems='3'>"
        "<author id='13692' si='1'>13692</author>"
        "<author id='107294' si='1'>107294</author>"
        "<author id='13692'>дубль</author>"
        "</authors></root>"
    )
    assert sync.parse_org_authors(root) == ["13692", "107294"]


def test_parse_author_metrics() -> None:
    root = ET.fromstring(
        "<root><author id='13692' spin='73528125' numOfItemsFull='317' "
        "citedFull='3187' hirsch='26'>"
        "<lastName>Угольницкий</lastName><firstName>Геннадий</firstName>"
        "<secondName>Александрович</secondName></author></root>"
    )
    metrics, name = sync.parse_author(root)
    assert metrics == {"documents": 317, "citations": 3187, "h_index": 26}
    assert name["spin"] == "73528125"
    assert name["last"] == "Угольницкий"


def test_api_url_uses_sid_and_code(monkeypatch) -> None:
    monkeypatch.setenv("ELIBRARY_API_KEY", "test-code")
    url = sync.api_url("024", authorid=13692)
    assert "sid=024" in url
    assert "ucode=test-code" in url
    assert "authorid=13692" in url
    assert "API_NEB.aspx" in url
