"""Local cross-encoder reranking; no chat API calls or generated JSON."""

import logging
from dataclasses import replace
from functools import lru_cache
from math import isfinite
from threading import Lock
from time import monotonic

from agent.config import AgentConfig
from agent.schemas import AgentError, Deadline, SearchCandidate

# Serialize loading/inference to avoid duplicate model allocations by Flask workers.
_MODEL_LOCK = Lock()
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _load_model(name: str, device: str, max_length: int):
    try:
        import torch
        from sentence_transformers import CrossEncoder
    except ImportError as error:
        raise AgentError(
            "AGENT_CONFIGURATION_ERROR",
            "Установите зависимости реранкера: python -m pip install -e '.[rerank]'",
        ) from error
    try:
        return CrossEncoder(
            name,
            device=device or None,
            max_length=max_length,
            activation_fn=torch.nn.Sigmoid(),
            trust_remote_code=False,
        )
    except Exception as error:
        raise AgentError(
            "MODEL_UNAVAILABLE", "Не удалось загрузить локальный реранкер.", retryable=True
        ) from error


def rerank(
    question: str,
    candidates: list[SearchCandidate],
    config: AgentConfig,
    deadline: Deadline,
) -> list[SearchCandidate]:
    if not candidates or not config.rerank_enabled:
        return candidates[: config.context_chunks]
    selected = candidates[: config.rerank_limit]
    # Bounded pairs, processed in batches; max_length is the token budget per pair.
    pairs = [(question, f"{c.title}\n{c.section}\n{c.content}") for c in selected]
    if not _MODEL_LOCK.acquire(timeout=deadline.remaining()):
        raise AgentError("AGENT_TIMEOUT", "Истекло время ожидания реранкера.", retryable=True)
    started = monotonic()
    try:
        model = _load_model(config.rerank_model, config.rerank_device, config.rerank_max_length)
        deadline.remaining()
        import torch

        scores = []
        offset = 0
        batch_size = config.rerank_batch_size
        while offset < len(pairs):
            deadline.remaining()
            batch = pairs[offset : offset + batch_size]
            try:
                values = model.predict(
                    batch,
                    batch_size=batch_size,
                    show_progress_bar=False,
                    convert_to_numpy=True,
                )
            except torch.OutOfMemoryError:
                if batch_size == 1:
                    raise
                batch_size = max(1, batch_size // 2)
                if model.device.type == "mps":
                    torch.mps.empty_cache()
                elif model.device.type == "cuda":
                    torch.cuda.empty_cache()
                logger.warning("Reranker out of memory; reducing batch_size=%d", batch_size)
                continue
            if len(values) != len(batch):
                raise AgentError("INVALID_AGENT_RESPONSE", "Реранкер вернул некорректные оценки.")
            scores.extend(float(value) for value in values)
            offset += len(batch)
        deadline.remaining()
        if len(scores) != len(selected) or any(not isfinite(v) or not 0 <= v <= 1 for v in scores):
            raise AgentError("INVALID_AGENT_RESPONSE", "Реранкер вернул некорректные оценки.")
    except AgentError:
        raise
    except Exception as error:
        logger.exception("Local reranker failed model=%s", config.rerank_model)
        raise AgentError(
            "MODEL_UNAVAILABLE", "Не удалось выполнить локальное реранжирование.", retryable=True
        ) from error
    finally:
        _MODEL_LOCK.release()
    # Scores retain their original candidate association; ties use RRF order.
    ranked = [replace(c, rerank_score=score) for c, score in zip(selected, scores, strict=True)]
    ranked.sort(key=lambda c: (-(c.rerank_score or 0), -c.score, str(c.id)))
    logger.info(
        "rerank model=%s candidates=%d elapsed_ms=%.0f",
        config.rerank_model,
        len(selected),
        (monotonic() - started) * 1000,
    )
    return [c for c in ranked if c.rerank_score >= config.min_rerank_score][: config.context_chunks]
