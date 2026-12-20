"""Контракты между компонентами: источник значения, документ, комплект, замечание.

Классы описаны в разделе 5 `docs/architecture.md`. Все классы и общие функции доступны из пакета:
`from auditor.models import Kit, Finding`.
"""

from auditor.models.document import (
    ImageRef,
    Line,
    Page,
    ParsedDocument,
    PrimaryKind,
    Segment,
    SegmentKind,
    Word,
)
from auditor.models.facts import (
    ActRow,
    Claim,
    DocHeader,
    DocRef,
    Entity,
    Figure,
    FinTableRow,
    Kit,
    KitMeta,
    LaborRow,
    LaborStatement,
    Link,
    PrimaryDoc,
    ReportSection,
    Stamp,
    WorkItem,
)
from auditor.models.finding import (
    Compared,
    Finding,
    NormRef,
    Report,
    SkippedCheck,
    validate_ready,
)
from auditor.models.source import BBox, DateRange, Evidence, Sourced, doc_id_for, kit_id_for

__all__ = [
    "ActRow",
    "BBox",
    "Claim",
    "Compared",
    "DateRange",
    "DocHeader",
    "DocRef",
    "Entity",
    "Evidence",
    "Figure",
    "FinTableRow",
    "Finding",
    "ImageRef",
    "Kit",
    "KitMeta",
    "LaborRow",
    "LaborStatement",
    "Line",
    "Link",
    "NormRef",
    "Page",
    "ParsedDocument",
    "PrimaryDoc",
    "PrimaryKind",
    "Report",
    "ReportSection",
    "Segment",
    "SegmentKind",
    "SkippedCheck",
    "Sourced",
    "Stamp",
    "Word",
    "WorkItem",
    "doc_id_for",
    "kit_id_for",
    "validate_ready",
]
