import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from numpy.typing import NDArray
from tokenizers import Tokenizer

from docchat_embedding.settings import EmbeddingSettings

_TOKENIZER_FILE = "tokenizer.json"


class TextTooLongError(Exception):
    pass


def download_model(settings: EmbeddingSettings) -> dict[str, str]:
    """Fetches the files that are missing and returns where each one is."""
    return {
        name: hf_hub_download(
            settings.model_repository,
            name,
            revision=settings.model_revision,
            local_dir=settings.model_dir,
        )
        for name in (settings.model_file, _TOKENIZER_FILE)
    }


class EmbeddingModel:
    def __init__(self, settings: EmbeddingSettings) -> None:
        self._settings = settings
        files = download_model(settings)
        self._tokenizer = Tokenizer.from_file(files[_TOKENIZER_FILE])
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = settings.threads
        # Texts vary in length, and the arena would keep the memory of the longest one.
        options.enable_cpu_mem_arena = False
        self._session = ort.InferenceSession(
            files[settings.model_file], options, providers=["CPUExecutionProvider"]
        )

    @property
    def name(self) -> str:
        settings = self._settings
        return f"{settings.model_repository}@{settings.model_revision}/{settings.model_file}"

    def count_tokens(self, texts: list[str]) -> list[int]:
        encoded = self._tokenizer.encode_batch(texts, add_special_tokens=False)
        return [len(encoding.ids) for encoding in encoded]

    def embed(self, texts: list[str]) -> list[list[float]]:
        encoded = [encoding.ids for encoding in self._tokenizer.encode_batch(texts)]
        longest = max(len(ids) for ids in encoded)
        if longest > self._settings.max_tokens:
            raise TextTooLongError(
                f"A text has {longest} tokens; the limit is {self._settings.max_tokens}."
            )
        # One text at a time: padding a batch to its longest text gains nothing on a CPU.
        return [self._embed_one(ids).tolist() for ids in encoded]

    def _embed_one(self, ids: list[int]) -> NDArray[np.float32]:
        tokens = np.array([ids], dtype=np.int64)
        states = self._session.run(
            None, {"input_ids": tokens, "attention_mask": np.ones_like(tokens)}
        )[0]
        vector: NDArray[np.float32] = np.asarray(states, dtype=np.float32)[0, 0]
        return vector / np.linalg.norm(vector)
