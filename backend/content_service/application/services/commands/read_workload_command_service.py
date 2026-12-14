from dataclasses import dataclass
import logging

from content_service.application.ports.read_workload import ReadWorkloadControl
from content_service.domain.services.read_workload import validate_read_rate


@dataclass
class ReadWorkloadCommandService:
    control: ReadWorkloadControl

    async def set_rate(self, rate: int) -> dict:
        """Validated before any I/O: 0 (stopped) to 2000 reads/s."""
        result = await self.control.set_target_rate(validate_read_rate(rate))
        logging.getLogger(__name__).info('Shadow read target rate set to %s reads/s', rate)
        return result
