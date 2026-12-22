import hashlib
import time
from pathlib import Path

import httpx
from pydantic import BaseModel, TypeAdapter

DOCUMENTS = Path(__file__).parent / "retrieval" / "documents.json"
POLL_SECONDS = 2
FINAL = {"completed", "completed_with_issues", "failed"}


class Source(BaseModel):
    file: str
    kind: str
    description: str
    url: str | None
    licence: str
    sha256: str


def load_sources() -> list[Source]:
    return TypeAdapter(list[Source]).validate_json(DOCUMENTS.read_bytes())


def upload(client: httpx.Client, folder: Path, sources: list[Source]) -> dict[str, str]:
    """Uploads the files that the user does not have yet, waits for all, and returns their ids."""
    present = {item["filename"] for item in _documents(client)}
    for source in sources:
        if source.file in present:
            continue
        content = (folder / source.file).read_bytes()
        if hashlib.sha256(content).hexdigest() != source.sha256:
            raise ValueError(f"{source.file} is not the file that the questions were written for")
        while True:
            response = client.post("/documents", files={"file": (source.file, content)})
            if not _busy(response):
                response.raise_for_status()
                break
            time.sleep(POLL_SECONDS)
    while True:
        documents = _documents(client)
        if all(document["status"] in FINAL for document in documents):
            return {document["filename"]: document["id"] for document in documents}
        time.sleep(POLL_SECONDS)


def _busy(response: httpx.Response) -> bool:
    """The user has as many documents in progress as allowed, so this one has to wait."""
    if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
        return False
    code: str = response.json()["detail"]["code"]
    return code == "too_many_in_progress"


def _documents(client: httpx.Client) -> list[dict[str, str]]:
    items: list[dict[str, str]] = client.get("/documents", params={"limit": 100}).json()["items"]
    return items
