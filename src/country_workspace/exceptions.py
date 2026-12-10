from django.http import Http404


class RemoteError(Http404):
    pass


class RemoteUnavailableError(Exception):
    pass


class BlobStorageError(RemoteUnavailableError):
    pass


class FlexFileError(Exception):
    """A file-typed flex field does not hold a usable file."""


class MissingFlexFileError(FlexFileError):
    """A flex field references a `FlexFieldFile` the record does not own."""


class InvalidFlexFileValueError(FlexFileError):
    """A file-typed flex field holds a value that is neither empty nor a file."""


class InvalidAccountAttachmentError(Exception):
    """An account attachment breaks a limit HOPE enforces on account attachments."""
