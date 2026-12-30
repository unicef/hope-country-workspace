from uuid import uuid4

from django.db import models
from django.utils.translation import gettext_lazy as _

from .base import BaseModel


class RdpOperationRequest(BaseModel):
    """Represent one request message sent to an external system by an RDP operation attempt.

    For OCR this is one RabbitMQ batch sent to Hope Documents; its ID is the ``batch_id`` of the message.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid4,
        editable=False,
        help_text=_("Identifier sent with the request, such as the OCR batch_id."),
    )
    operation = models.ForeignKey(
        "RdpOperation",
        on_delete=models.CASCADE,
        related_name="requests",
        help_text=_("RDP operation this request belongs to."),
    )
    attempt = models.PositiveIntegerField(
        help_text=_("Operation attempt that sent this request."),
    )
    index = models.PositiveIntegerField(
        help_text=_("Position of this request within its attempt, starting at 1."),
    )
    size = models.PositiveIntegerField(
        help_text=_("Number of operation units sent in this request."),
    )
    publish_outcome = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text=_("Outcome of publishing the request, if it was published."),
    )
    published_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Date and time when the request was published."),
    )
    received_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Date and time when the first response to this request was received."),
    )
    expired_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Date and time when the request expired without a complete response."),
    )

    class Meta:
        # The unique constraint's index also serves lookups by (operation, attempt).
        constraints = [
            models.UniqueConstraint(
                fields=["operation", "attempt", "index"],
                name="uniq_rdp_operation_request_index",
                violation_error_message=_("A request with this index already exists for this attempt."),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.operation} / attempt {self.attempt} / request {self.index}"
