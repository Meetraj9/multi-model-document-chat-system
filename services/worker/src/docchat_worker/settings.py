from datetime import timedelta

from docchat_core.settings import CoreSettings


class WorkerSettings(CoreSettings):
    max_attempts: int = 3
    stale_after: timedelta = timedelta(minutes=5)
    sweep_interval: timedelta = timedelta(seconds=30)
