"""Hybrid retrieval with independent lexical and semantic failure domains."""

import logging
from concurrent.futures import ThreadPoolExecutor

from agent.schemas import AgentError
from agent.search.fusion import fuse
from agent.search.lexical import search as lexical_search
from agent.search.semantic import ensure_index
from agent.search.semantic import search as semantic_search

logger = logging.getLogger(__name__)


def retrieve(queries, connect, embeddings, config, deadline):
    queries = list(dict.fromkeys(q.strip() for q in queries if q.strip()))[
        : config.max_search_queries
    ]
    if not queries:
        return []

    def lexical():
        return [lexical_search(q, connect, config, deadline) for q in queries]

    def semantic():
        ensure_index(connect, config, deadline)
        vectors = embeddings.embed(queries, deadline)
        return [
            semantic_search(vector, connect, config, deadline)
            for _, vector in zip(queries, vectors, strict=True)
        ]

    rankings, failures = [], []
    # Each branch owns its connections; Flask's scoped session is never shared.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="retrieval") as executor:
        jobs = [(name, executor.submit(fn)) for name, fn in
                (("lexical", lexical), ("semantic", semantic))]
        for name, job in jobs:
            try:
                rankings.extend(job.result())
            except AgentError as error:
                failures.append(error)
                logger.warning("Retrieval branch failed branch=%s code=%s", name, error.code)
    deadline.remaining()
    # Empty successful results do not disguise an unavailable search backend.
    if not any(rankings) and failures:
        raise failures[0]
    return fuse(rankings, k=config.rrf_k, limit=config.rerank_limit)
