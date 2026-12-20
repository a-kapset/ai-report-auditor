import re
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pytest

from auditor import report as report_stage
from auditor.config import CommonConfig, Rules
from auditor.models import BBox, Compared, Evidence, Finding, Kit, NormRef, Report
from tests.factories import make_kit

RULES = Rules(common=CommonConfig(), checks={})
DPI = 150
SCALE = DPI / 72


def act_id(kit: Kit) -> str:
    return next(h for h in kit.headers if h.kind == "act").doc_id


@pytest.fixture
def png(tmp_path: Path) -> Path:
    """PNG пустой страницы A4 при 150 dpi, как его кладёт в кеш разбор."""
    path = tmp_path / "cache" / "act-p001.png"
    path.parent.mkdir()
    blank = pymupdf.open()
    blank.new_page(width=595, height=842).get_pixmap(dpi=DPI, alpha=False).save(path)
    return path


@pytest.fixture
def kit(png: Path) -> Kit:
    """Комплект, у первой страницы акта которого есть PNG."""
    kit = make_kit()
    documents = []
    for doc in kit.documents:
        if doc.doc_id == act_id(kit):
            first = doc.pages[0].model_copy(update={"render_path": png, "render_dpi": DPI})
            doc = doc.model_copy(update={"pages": [first, *doc.pages[1:]]})
        documents.append(doc)
    return kit.model_copy(update={"documents": documents})


def on_act(kit: Kit, bbox: BBox | None, line_ids: list[int] | None = None) -> Compared:
    evidence = Evidence(
        doc_id=act_id(kit),
        page=1,
        quote="Итого",
        channel="text",
        bbox=bbox,
        line_ids=line_ids or [],
    )
    return Compared(label="Итог акта", value="3 000,00", evidence=evidence)


def finding(finding_id: str, *sides: Compared) -> Finding:
    return Finding(
        id=finding_id,
        check_id="B01_totals",
        type="B",
        message="Итоги расходятся.",
        severity="high",
        bucket="findings",
        confidence=1.0,
        compared=list(sides) + [Compared(label="Сумма счёта", value=None, evidence=None)],
        norm=NormRef(source="inconsistency", ref=None, quote=None),
    )


def write(out_dir: Path, kit: Kit, *found: Finding) -> str:
    out_dir.mkdir(exist_ok=True)
    report = Report(
        kit_id=kit.kit_id,
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        model="m",
        findings=list(found),
        skipped=[],
        timings={},
    )
    report_stage.write(report, kit, out_dir, RULES)
    return (out_dir / "report.html").read_text(encoding="utf-8")


def red(pixmap: pymupdf.Pixmap, x: float, y: float) -> bool:
    r, g, b = pixmap.pixel(round(x), round(y))[:3]
    return r > 150 and g < 100 and b < 100


def white(pixmap: pymupdf.Pixmap, x: float, y: float) -> bool:
    return all(channel > 240 for channel in pixmap.pixel(round(x), round(y))[:3])


def images(html: str) -> list[str]:
    return re.findall(r'src="(pages/[^"]+)"', html)


def test_evidence_bbox_sits_at_evidence_place(tmp_path, kit, png):
    """Рамка основания стоит на месте основания."""
    box = BBox(x0=100, y0=200, x1=200, y1=220)

    html = write(tmp_path / "out", kit, finding("f1", on_act(kit, box)))

    [src] = images(html)
    framed = pymupdf.Pixmap(str(tmp_path / "out" / src))
    original = pymupdf.Pixmap(str(png))
    assert (framed.width, framed.height) == (original.width, original.height)
    middle = (box.y0 + box.y1) / 2 * SCALE
    assert red(framed, box.x0 * SCALE - 3, middle)
    assert red(framed, box.x1 * SCALE + 3, middle)
    assert white(framed, (box.x0 + box.x1) / 2 * SCALE, middle)
    assert white(framed, 20, 20)


def test_without_evidence_bbox_its_lines_give_bbox(tmp_path, kit):
    """Без рамки у основания рамку дают его строки."""
    act = next(doc for doc in kit.documents if doc.doc_id == act_id(kit))
    line = act.pages[0].lines[0]

    html = write(tmp_path / "out", kit, finding("f1", on_act(kit, None, [line.id])))

    [src] = images(html)
    framed = pymupdf.Pixmap(str(tmp_path / "out" / src))
    assert red(framed, line.bbox.x0 * SCALE - 3, (line.bbox.y0 + line.bbox.y1) / 2 * SCALE)


def test_each_finding_has_own_image_with_own_bbox(tmp_path, kit):
    """У каждого замечания своё изображение со своей рамкой."""
    first, second = BBox(x0=100, y0=200, x1=200, y1=220), BBox(x0=100, y0=500, x1=200, y1=520)

    html = write(
        tmp_path / "out", kit, finding("f1", on_act(kit, first)), finding("f2", on_act(kit, second))
    )

    sources = images(html)
    assert len(sources) == 2
    framed = pymupdf.Pixmap(str(tmp_path / "out" / sources[0]))
    assert red(framed, first.x0 * SCALE - 3, (first.y0 + first.y1) / 2 * SCALE)
    assert white(framed, second.x0 * SCALE - 3, (second.y0 + second.y1) / 2 * SCALE)


def test_source_png_in_cache_unchanged(tmp_path, kit, png):
    """Исходный PNG в кеше не меняется."""
    before = png.read_bytes()

    write(tmp_path / "out", kit, finding("f1", on_act(kit, BBox(x0=100, y0=200, x1=200, y1=220))))

    assert png.read_bytes() == before


def test_without_page_png_finding_shown_without_image(tmp_path):
    """Без PNG страницы замечание выводится без изображения."""
    kit = make_kit()

    html = write(tmp_path / "out", kit, finding("f1", on_act(kit, BBox(x0=1, y0=1, x1=2, y1=2))))

    assert 'data-id="f1"' in html
    assert images(html) == []
    assert not any((tmp_path / "out" / "pages").glob("*.png"))
