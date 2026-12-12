from store import Store


class Discovery:
    """A discovery protocol. Implementations report into the shared Store.

    A module can be started again after stop(); results that arrive after
    stop() must not be reported.
    """

    name = ""
    default_enabled = True

    def __init__(self, store: Store):
        self.store = store

    def start(self):
        raise NotImplementedError

    def rescan(self):
        """Actively query again; existing results are kept."""

    def stop(self):
        pass
