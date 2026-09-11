"""Platform-neutral discovery ports and failures."""

from typing import Protocol, TypeVar


T_co = TypeVar("T_co", covariant=True)


class Collector(Protocol[T_co]):
    name: str

    def collect(self) -> T_co:
        raise NotImplementedError


class CollectorFailure(RuntimeError):
    def __init__(self, collector: str, code: str) -> None:
        self.collector = collector
        self.code = code
        super().__init__(f"{collector}:{code}")


class UnsupportedDiscovery(RuntimeError):
    def __init__(self, collector: str, code: str = "UNSUPPORTED") -> None:
        self.collector = collector
        self.code = code
        super().__init__(f"{collector}:{code}")
