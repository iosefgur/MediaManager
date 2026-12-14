class ImageUnreadable(Exception):  # noqa: N818 - the name is the error code `image_unreadable`
    """The image cannot be decoded. The job is given up, not retried."""


class Cancelled(Exception):  # noqa: N818
    """Model code stopped early because the job was lost or the worker is stopping."""
