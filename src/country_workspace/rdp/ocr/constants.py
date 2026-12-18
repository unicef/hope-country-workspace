from typing import Final

from .types import OcrFindingType


DATA_URI_BASE64_MARKER: Final[str] = ";base64,"
OCR_BATCH_SIZE: Final[int] = 10
OCR_UNIT_BULK_CREATE_BATCH_SIZE: Final[int] = 1000

OCR_RESULT_NOT_RECEIVED_MESSAGE: Final[str] = "OCR result not received."
OCR_NOT_PUBLISHED_MESSAGE: Final[str] = "OCR request was not published."

OCR_AFFECTING_FINDING_TYPES: Final[frozenset[str]] = frozenset(
    {
        OcrFindingType.NO_MATCH.value,
        OcrFindingType.OCR_ERROR.value,
    }
)
