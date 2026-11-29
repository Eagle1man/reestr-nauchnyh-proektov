# -*- coding: utf-8 -*-
"""Загрузить утверждённые веса MCDA M0 как source/snapshot/claims.

Запуск вручную после проверки вложения M0; данные не являются тестовыми.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.publication_ranking import seed_weights  # noqa: E402


def main() -> None:
    print(seed_weights())


if __name__ == "__main__":
    main()
