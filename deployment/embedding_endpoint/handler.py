"""Custom Hugging Face Inference Endpoints handler for google/embeddinggemma-2.

Reproduces the exact text-only preprocessing, tokenization, attention-mask-weighted
mean pooling, L2 normalization, and 768-dimensional float32 output of
`lectra_core.embeddings.service.EmbeddingService`.
"""

from typing import Any, Dict, List

import torch
import torch.nn.functional as F
from transformers import AutoConfig, AutoModel, AutoTokenizer

MODEL_ID = "google/embeddinggemma-2"
QUERY_PROMPT_TEMPLATE = "task: search result | query: {query}"
MAX_LENGTH = 2048
EXPECTED_EMBEDDING_DIM = 768


def _mean_pooling(
    last_hidden_state: torch.Tensor,
    attention_mask: torch.Tensor,
) -> torch.Tensor:
    """Attention-mask-weighted mean pooling over token embeddings."""
    mask_expanded = attention_mask.unsqueeze(-1).expand(last_hidden_state.size()).float()
    sum_embeddings = torch.sum(last_hidden_state * mask_expanded, dim=1)
    sum_mask = torch.clamp(mask_expanded.sum(dim=1), min=1e-9)
    return sum_embeddings / sum_mask


class EndpointHandler:
    """Hugging Face Inference Endpoints custom handler for EmbeddingGemma 2."""

    def __init__(self, path: str = MODEL_ID) -> None:
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        # Selective text-only loading (matches EmbeddingModelManager)
        config = AutoConfig.from_pretrained(
            path,
            vision_config=None,
            audio_config=None,
        )
        self.tokenizer = AutoTokenizer.from_pretrained(path)
        self.model = AutoModel.from_pretrained(path, config=config)
        self.model.to(self.device)
        self.model.eval()

    def __call__(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Generate 768d L2-normalized embeddings from {"inputs": ...} or {"query": ...}."""
        if "inputs" in data:
            raw_inputs = data["inputs"]
        elif "query" in data:
            raw_inputs = QUERY_PROMPT_TEMPLATE.format(query=str(data["query"]).strip())
        else:
            raise ValueError("Request payload must include 'inputs' or 'query'.")

        is_single = isinstance(raw_inputs, str)
        texts: List[str] = [raw_inputs] if is_single else [str(t) for t in raw_inputs]
        if not texts or any(not t.strip() for t in texts):
            raise ValueError("Input text must not be empty.")

        encoded = self.tokenizer(
            texts,
            padding=True,
            truncation=True,
            max_length=MAX_LENGTH,
            return_tensors="pt",
        )
        encoded = {
            k: v.to(self.device) if hasattr(v, "to") else v for k, v in encoded.items()
        }

        with torch.inference_mode():
            outputs = self.model(**encoded)
            pooled = _mean_pooling(outputs.last_hidden_state, encoded["attention_mask"])
            normalized = F.normalize(pooled, p=2, dim=1)

            if normalized.shape[-1] != EXPECTED_EMBEDDING_DIM:
                raise ValueError(
                    f"Expected embedding dimension {EXPECTED_EMBEDDING_DIM}, "
                    f"got {normalized.shape[-1]}"
                )

            vectors = normalized.cpu().tolist()

        if is_single:
            return {"embedding": vectors[0]}
        return {"embeddings": vectors}
