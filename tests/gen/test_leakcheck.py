from pathlib import Path

from eval.gen.leakcheck import find_leaks, main
from eval.gen.render import html_to_pdf, save


def write_customer_pdf(folder: Path, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    save(html_to_pdf(f"<p>{text}</p>"), folder / "customer.pdf", "Документ")


def test_customer_line_in_generated_pdf_found(mini, tmp_path):
    """Строка заказчика в сгенерированном PDF найдена."""
    customer = tmp_path / "original"
    # Назначение платежа № 101 из мини-комплекта, будто оно взято у заказчика.
    write_customer_pdf(customer, "Прочее. Назначение платежа: Оплата за техническое сопровождение")

    leaks = find_leaks(customer, mini)

    assert leaks
    assert {leak.file.name for leak in leaks} == {"fin_report.pdf"}


def test_without_common_lines_no_matches(mini, tmp_path):
    """Без общих строк совпадений нет."""
    customer = tmp_path / "original"
    write_customer_pdf(customer, "Совсем другой договор о поставке оборудования для лаборатории.")

    assert find_leaks(customer, mini) == []


def test_command_returns_1_on_matches_and_0_without(mini, tmp_path):
    """Команда возвращает 1 при совпадениях и 0 без них."""
    leaky = tmp_path / "leaky"
    clean = tmp_path / "clean"
    write_customer_pdf(leaky, "Назначение платежа: Оплата за техническое сопровождение")
    write_customer_pdf(clean, "Совсем другой договор о поставке оборудования.")

    assert main([str(leaky), str(mini)]) == 1
    assert main([str(clean), str(mini)]) == 0
