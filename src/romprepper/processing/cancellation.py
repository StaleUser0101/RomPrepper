from threading import Event


class Cancelled(Exception):
    """The operation stopped cooperatively."""


class Cancellation:
    def __init__(self):
        self._requested = Event()

    @property
    def requested(self):
        return self._requested.is_set()

    def cancel(self):
        self._requested.set()

    def check(self):
        if self.requested:
            raise Cancelled("Cancellation requested")
