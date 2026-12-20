"""Общие фикстуры тестов генератора комплектов (задача 7.2)."""

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Папки всех комплектов каталога, собранные один раз на прогон тестов."""
    from eval.gen.build import build_kit
    from eval.gen.catalog import KITS

    root = tmp_path_factory.mktemp("kits")
    for name, make in KITS.items():
        build_kit(make(), root / name)
    return {name: root / name for name in KITS}


@pytest.fixture(scope="session")
def mini(built: dict[str, Path]) -> Path:
    """Папка с собранным чистым мини-комплектом."""
    return built["mini_clean"]
