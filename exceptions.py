"""Shared exception types."""


class ScanAborted(Exception):
    """Raised when a fetch/scan is interrupted by a pause/stop request
    (e.g. the dashboard Pause button) so callers can stop cleanly instead
    of treating it as a hard failure."""
