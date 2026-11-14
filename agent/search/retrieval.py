"""Hybrid retrieval with independent lexical and semantic failure domains."""

import logging
from concurrent.futures import wait
from time import monotonic

from agent.execution import ReadExecutor
from agent.schemas import AgentError, Deadline
from agent.search.fusion import fuse
from agent.search.lexical import search as lexical_search
from agent.search.semantic import ensure_index
from agent.search.semantic import search as semantic_search

logger = logging.getLogger(__name__)
_search_workers = ReadExecutor(workers=4)


def retrieve(queries, connect, embeddings, config, deadline):
    queries = list(dict.fromkeys(q.strip() for q in queries if q.strip()))[
        : config.max_search_queries
    ]
    if not queries:
        return []

    # Reserve a little time to merge successful branches before the enclosing node expires.
    branch_deadline = Deadline.after(deadline.remaining() * .9)

    def lexical():
        return [lexical_search(q, connect, config, branch_deadline) for q in queries]

    def semantic():
        ensure_index(connect, config, branch_deadline)
        vectors = embeddings.embed(queries, branch_deadline)
        return [
            semantic_search(vector, connect, config, branch_deadline)
            for _, vector in zip(queries, vectors, strict=True)
        ]

    rankings, failures = [], []
    # Each branch owns its connections; timed-out calls retain a bounded worker slot.
    jobs = {}
    for name, fn in (("lexical", lexical), ("semantic", semantic)):
        try:
            jobs[_search_workers.submit(fn)] = name
        except AgentError as error:
            failures.append(error)
    if jobs:
        done, _ = wait(jobs, timeout=max(0, branch_deadline.expires_at - monotonic()))
        for job in jobs:
            if job not in done:
                job.cancel()
                failures.append(AgentError("AGENT_TIMEOUT", "Поиск не ответил вовремя.", retryable=True))
                continue
            try:
                rankings.extend(job.result())
            except AgentError as error:
                failures.append(error)
                logger.warning("Retrieval branch failed branch=%s code=%s", jobs[job], error.code)
    deadline.remaining()
    # Empty successful results do not disguise an unavailable search backend.
    if not any(rankings) and failures:
        raise failures[0]
    return fuse(rankings, k=config.rrf_k, limit=config.rerank_limit)
