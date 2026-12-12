from store import Store


class Discovery:
    """A discovery protocol. Implementations report into the shared Store."""

    name = ""

    def __init__(self, store: Store):
        self.store = store

    def start(self):
        raise NotImplementedError

    def rescan(self):
        """Actively query again; existing results are kept."""

    def stop(self):
        pass
