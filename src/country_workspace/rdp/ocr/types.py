from datetime import datetime
from typing import Literal, ReadOnly, TypedDict

from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _


class OcrUnitConfig(TypedDict):
    document_type: ReadOnly[str]


class OcrDocumentRequest(TypedDict):
    individual_id: ReadOnly[int]
    filename: ReadOnly[str]
    pattern: ReadOnly[str]


class OcrRequestMessage(TypedDict):
    correlation_id: ReadOnly[str]
    rdp_id: ReadOnly[int]
    batch_id: ReadOnly[str]
    batch_index: ReadOnly[int]
    batch_total: ReadOnly[int]
    documents: ReadOnly[list[OcrDocumentRequest]]


class OcrDocumentResult(TypedDict):
    individual_id: int
    status: Literal["ok", "error"]
    found: bool
    match: list[str | float] | None
    error: str | None


class OcrResultMessage(TypedDict):
    correlation_id: str
    rdp_id: int
    batch_id: str
    batch_index: int
    batch_total: int
    documents: list[OcrDocumentResult]


class OcrUnitResult(TypedDict):
    """Result received from Hope Documents for one OCR unit."""

    batch_id: str
    received_at: str
    status: Literal["ok", "error"]
    found: bool
    match: list[str | float] | None
    error: str | None


class OcrBatchStatus(TextChoices):
    NOT_PUBLISHED = "NOT_PUBLISHED", _("Not published yet")
    AWAITING = "AWAITING", _("Awaiting results")
    RETURNED = "RETURNED", _("Returned")
    EXPIRED = "EXPIRED", _("Expired")
    NOT_SENT = "NOT_SENT", _("Not sent")


class OcrBatchRow(TypedDict):
    """One OCR request (batch) of the current attempt with the state of its units."""

    batch_id: str
    index: int
    size: int
    returned: int
    pending: int
    failed: int
    status: OcrBatchStatus
    publish_outcome: str | None
    published_at: datetime | None
    received_at: datetime | None
    last_result_at: datetime | None
    expired_at: datetime | None


class OcrBatchStats(TypedDict):
    total: int
    returned: int
    awaiting: int
    expired: int
    not_sent: int


class OcrFindingType(TextChoices):
    NO_MATCH = "NO_MATCH", _("No match")
    OCR_ERROR = "OCR_ERROR", _("OCR error")
