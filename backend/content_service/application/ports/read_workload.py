"""Ports of the shadow read workload (background reads with an operator-controlled rate)."""
from typing import Protocol

from content_service.domain.services.read_workload import ReadKeySpace, ReadRequest


class ReadWorkloadControl(Protocol):
    """Target rate and per-second samples shared by the API and the `content_service.read_load` worker."""

    async def target_rate(self) -> dict: ...
    async def set_target_rate(self, rate: int) -> dict: ...
    async def record(self, sample: dict) -> None: ...
    async def recent(self, limit: int) -> list[dict]: ...


class ReadWorkloadReader(Protocol):
    """Executes one read against the corpus; read-only, may be served by a secondary."""

    async def key_space(self) -> ReadKeySpace: ...
    async def execute(self, request: ReadRequest) -> None: ...
