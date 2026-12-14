from dataclasses import dataclass
from datetime import datetime, timezone

from content_service.application.ports.read_workload import ReadWorkloadControl
from content_service.domain.services.read_workload import MAX_READ_RATE, MAX_REPEAT_RATIO

HISTORY = 30
STALE_AFTER_SECONDS = 5


@dataclass
class ReadWorkloadQueryService:
    control: ReadWorkloadControl

    async def status(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        control = await self.control.target_rate()
        history = await self.control.recent(HISTORY)
        current = history[0] if history else None
        running = current is not None and (now - current['at']).total_seconds() <= STALE_AFTER_SECONDS
        return {'target_rate': control['target_rate'], 'updated_at': control.get('updated_at'),
                'max_rate': MAX_READ_RATE, 'max_repeat_ratio': MAX_REPEAT_RATIO, 'reader_running': running,
                'current': current if running else None, 'history': list(reversed(history))}
