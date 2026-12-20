"""Поиск строк из документов заказчика в сгенерированных комплектах.

Запуск: `uv run python -m eval.gen.leakcheck data/original data/synthetic`.

Генератор документы заказчика не читает, а этот скрипт подтверждает это
выборочно, как требует проверка задачи 7.2. Совпадением считается цепочка
из `SHINGLE` слов подряд, которая есть и в тексте заказчика, и в тексте
или метаданных сгенерированного PDF. Длинные общие формулы актов тоже могут
совпасть: каждое совпадение смотрит человек.

Ограничение: страницы заказчика без текстового слоя (сканы) не сравниваются,
их число печатается в сводке.
"""

import argparse
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import pymupdf

SHINGLE = 6
"""Сколько слов подряд должно совпасть."""

DIGITS = re.compile(r"\d{6,}")
"""Длинные номера: ИНН, счета, номера договоров."""

EDGE = "«»\"'()[]{}.,:;!?"
"""Знаки, которые срезаются с краёв слова перед сравнением."""


@dataclass(frozen=True)
class Leak:
    """Совпадение текста сгенерированного PDF с текстом заказчика."""

    file: Path
    place: str
    phrase: str


def find_leaks(customer_dir: Path, generated_dir: Path) -> list[Leak]:
    """Ищет в сгенерированных PDF цепочки слов и длинные номера из PDF заказчика.

    Args:
        customer_dir: Папка с документами заказчика; PDF ищутся во вложенных папках.
        generated_dir: Папка со сгенерированными комплектами.

    Returns:
        Совпадения по файлам и страницам; пустой список, если их нет.
    """
    shingles: set[tuple[str, ...]] = set()
    numbers: set[str] = set()
    for _, text in _customer_pages(customer_dir):
        words = _words(text)
        shingles.update(_shingles(words))
        numbers.update(DIGITS.findall(text))

    leaks = []
    for path in _pdfs(generated_dir):
        for place, text in _generated_texts(path):
            words = _words(text)
            for shingle in _shingles(words):
                if shingle in shingles:
                    leaks.append(Leak(path, place, " ".join(shingle)))
            leaks.extend(Leak(path, place, n) for n in DIGITS.findall(text) if n in numbers)
    return leaks


def main(argv: Sequence[str] | None = None) -> int:
    """Печатает совпадения и сводку.

    Args:
        argv: Аргументы без имени команды; `None` означает `sys.argv[1:]`.

    Returns:
        1, если совпадения есть, иначе 0.
    """
    parser = argparse.ArgumentParser(
        prog="python -m eval.gen.leakcheck",
        description="Ищет строки документов заказчика в сгенерированных PDF.",
    )
    parser.add_argument("customer_dir", type=Path, help="папка с документами заказчика")
    parser.add_argument("generated_dir", type=Path, help="папка со сгенерированными комплектами")
    args = parser.parse_args(argv)

    leaks = find_leaks(args.customer_dir, args.generated_dir)
    for leak in leaks:
        print(f"{leak.file}: {leak.place}: «{leak.phrase}»")
    pages = list(_customer_pages(args.customer_dir))
    blank = sum(1 for _, text in pages if not text.strip())
    print(
        f"Страниц заказчика: {len(pages)}, из них без текстового слоя {blank}. "
        f"Совпадений: {len(leaks)}.",
        file=sys.stderr,
    )
    return 1 if leaks else 0


def _pdfs(folder: Path) -> list[Path]:
    """Перечисляет PDF папки и вложенных папок в устойчивом порядке.

    Args:
        folder: Папка.

    Returns:
        Пути к PDF, отсортированные по пути.
    """
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")


def _customer_pages(folder: Path) -> Iterator[tuple[Path, str]]:
    """Выдаёт текстовый слой каждой страницы документов заказчика.

    Args:
        folder: Папка с документами заказчика.

    Yields:
        Путь к файлу и текст страницы; у скана текст пустой.
    """
    for path in _pdfs(folder):
        with pymupdf.open(path) as doc:
            for page in doc:
                yield path, page.get_text()


def _generated_texts(path: Path) -> Iterator[tuple[str, str]]:
    """Выдаёт текст сгенерированного PDF по страницам и его метаданные.

    Args:
        path: Сгенерированный PDF.

    Yields:
        Место («с. 2» или «метаданные») и текст этого места.
    """
    with pymupdf.open(path) as doc:
        for page in doc:
            yield f"с. {page.number + 1}", page.get_text()
        values = (value for value in doc.metadata.values() if isinstance(value, str))
        yield "метаданные", " ".join(values)


def _words(text: str) -> list[str]:
    """Разбивает текст на слова для сравнения.

    Регистр и знаки препинания по краям слова не учитываются, переносы строк
    считаются пробелами.

    Args:
        text: Текст страницы.

    Returns:
        Непустые слова в нижнем регистре.
    """
    words = (word.strip(EDGE).lower() for word in text.split())
    return [word for word in words if word]


def _shingles(words: list[str]) -> Iterator[tuple[str, ...]]:
    """Выдаёт все цепочки из `SHINGLE` слов подряд.

    Args:
        words: Слова текста.

    Yields:
        Цепочки слов.
    """
    for start in range(len(words) - SHINGLE + 1):
        yield tuple(words[start : start + SHINGLE])


if __name__ == "__main__":
    sys.exit(main())
