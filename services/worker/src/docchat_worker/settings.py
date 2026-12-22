from datetime import timedelta
from pathlib import Path
from typing import Literal

from docchat_core.settings import CoreSettings
from pydantic import SecretStr


class WorkerSettings(CoreSettings):
    max_attempts: int = 3
    # Must be longer than the slowest batch, or a running batch is handed to a second worker.
    stale_after: timedelta = timedelta(minutes=15)
    # A page waits in the queue at most a few batches long; this long means its message was lost.
    requeue_after: timedelta = timedelta(hours=1)
    sweep_interval: timedelta = timedelta(seconds=30)
    orphan_check_interval: timedelta = timedelta(hours=1)
    orphan_after: timedelta = timedelta(hours=1)

    # Pages of all of one user's documents together.
    max_pages_per_user: int = 10_000
    page_batch_size: int = 4
    # Pages of one user in the queue or being parsed. At least the batch size times the parser
    # processes, so that one user alone can keep every process busy.
    max_queued_pages_per_user: int = 8
    model_dir: Path = Path("data/models")
    # Table structure is read cell by cell, so a process gains nothing past two threads; more
    # processes use more cores.
    parser_threads: int = 2
    parse_timeout_seconds: float = 600
    page_image_scale: float = 2.0
    blank_page_max_ink_ratio: float = 0.00002

    chunk_max_tokens: int = 512
    # A heading starts a new chunk only if the current one has at least this many tokens.
    chunk_min_tokens: int = 128
    index_batch_size: int = 16
    # Batches sent to the embedding service at once, up to the requests it serves together.
    index_concurrency: int = 2

    # Pages below these are reported as doubtful.
    min_ocr_confidence: float = 0.8
    min_text_coverage: float = 0.9
    min_scan_dpi: float = 120

    # The model reads the details of each document, and the figures, poorly scanned text and
    # doubtful tables a user asks for. Without a key the parser's reading is kept.
    openai_api_key: SecretStr | None = None
    model_name: str = "gpt-6-luna"
    model_reasoning_effort: Literal["none", "low", "medium", "high"] = "low"
    model_timeout_seconds: float = 120
    model_max_retries: int = 4
    vision_concurrency: int = 4
    vision_crop_margin: float = 0.01
    details_pages: int = 3
    details_max_characters: int = 12_000
    details_max_items: int = 30
    # Shared with the AI service, for the whole provider account.
    model_requests_per_minute: int = 300
    model_tokens_per_minute: int = 400_000
