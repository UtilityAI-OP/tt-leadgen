"""Shared exception types."""


class ScanAborted(Exception):
    """Raised when a fetch/scan is interrupted by a pause/stop request
    (e.g. the dashboard Pause button) so callers can stop cleanly instead
    of treating it as a hard failure."""


class MissingSearchConfigError(RuntimeError):
    """Raised when a scrape is attempted without search targeting.

    There is deliberately no default. The previous behaviour substituted
    {"city": "all"} when targeting was absent, turning a config error into
    a silent nationwide scrape billed per record. A missing target is a
    bug, not a scan mode: abort and name what is missing.
    """
