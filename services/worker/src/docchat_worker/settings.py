from datetime import timedelta
from pathlib import Path

from docchat_core.settings import CoreSettings


class WorkerSettings(CoreSettings):
    max_attempts: int = 3
    # Must be longer than the slowest batch, or a running batch is handed to a second worker.
    stale_after: timedelta = timedelta(minutes=15)
    sweep_interval: timedelta = timedelta(seconds=30)
    orphan_check_interval: timedelta = timedelta(hours=1)
    orphan_after: timedelta = timedelta(hours=1)

    page_batch_size: int = 4
    model_dir: Path = Path("data/models")
    parser_threads: int = 4
    parse_timeout_seconds: float = 600
    page_image_scale: float = 2.0
    blank_page_max_ink_ratio: float = 0.00002

    chunk_max_tokens: int = 512
    # A heading starts a new chunk only if the current one has at least this many tokens.
    chunk_min_tokens: int = 128
    index_batch_size: int = 16

    # Pages below these are reported as doubtful.
    min_ocr_confidence: float = 0.8
    min_text_coverage: float = 0.9
    min_scan_dpi: float = 120
