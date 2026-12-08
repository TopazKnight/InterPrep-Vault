"""Concurrent load generator to populate Prometheus and Grafana metrics."""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
import time
import uuid
from collections import Counter

import httpx

SEED_NOTES = [
    (
        "Migrated payment webhooks to idempotent queue",
        "System Design",
        "Designed an outbox table plus Redis deduplication keys that eliminated double charges "
        "and cut webhook P99 latency from 920ms to 140ms.",
    ),
    (
        "Led zero-downtime PostgreSQL major version upgrade",
        "Technical",
        "Coordinated logical replication cutover across 4 services with automated checksum "
        "verification and completed failover in under 90 seconds.",
    ),
    (
        "Resolved cross-team API contract disagreement",
        "Leadership",
        "Facilitated an RFC review with mobile and backend leads, aligned on versioned GraphQL "
        "fields, and shipped two weeks ahead of launch.",
    ),
]


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = max(0, min(len(sorted_values) - 1, math.ceil(pct * len(sorted_values)) - 1))
    return sorted_values[idx]


def _print_summary(name: str, statuses: list[int], latencies_ms: list[float]) -> bool:
    counts = Counter(statuses)
    ordered = sorted(latencies_ms)
    p50 = _percentile(ordered, 0.50)
    p95 = _percentile(ordered, 0.95)
    min_ms = ordered[0] if ordered else 0.0
    max_ms = ordered[-1] if ordered else 0.0
    print(
        f"{name}: total={len(statuses)} statuses={dict(counts)} "
        f"min={min_ms:.1f}ms p50={p50:.1f}ms p95={p95:.1f}ms max={max_ms:.1f}ms"
    )
    return all(200 <= code < 300 for code in statuses)


async def run_load(
    base_url: str,
    notes_requests: int,
    prep_requests: int,
    concurrency: int,
) -> int:
    run_id = uuid.uuid4().hex[:8]
    email = f"loadtest-{run_id}@example.com"
    password = f"LoadTest!{run_id}"

    async with httpx.AsyncClient(base_url=base_url, timeout=60.0) as client:
        reg = await client.post("/auth/register", json={"email": email, "password": password})
        if reg.status_code != 201:
            print(f"ERROR: register failed ({reg.status_code}): {reg.text}", file=sys.stderr)
            return 1

        for title, category, content in SEED_NOTES:
            res = await client.post(
                "/notes",
                json={"title": title, "category": category, "content": content},
            )
            if res.status_code != 201:
                print(f"ERROR: seed note failed ({res.status_code}): {res.text}", file=sys.stderr)
                return 1

        sem = asyncio.Semaphore(concurrency)

        async def hit_notes() -> tuple[int, float]:
            async with sem:
                t0 = time.perf_counter()
                resp = await client.get("/notes")
                return resp.status_code, (time.perf_counter() - t0) * 1000.0

        async def hit_prep(idx: int) -> tuple[int, float]:
            queries = [
                "Tell me about a time you reduced system latency or prevented duplicate processing.",
                "Describe a high-risk database migration you led with minimal downtime.",
                "How have you resolved technical disagreements across multiple teams?",
            ]
            async with sem:
                t0 = time.perf_counter()
                resp = await client.post(
                    "/prep-answer",
                    json={"query": queries[idx % len(queries)], "top_k": 3},
                )
                return resp.status_code, (time.perf_counter() - t0) * 1000.0

        notes_results = await asyncio.gather(*(hit_notes() for _ in range(notes_requests)))
        prep_results = await asyncio.gather(*(hit_prep(i) for i in range(prep_requests)))

        metrics_resp = await client.get("/metrics")
        metrics_ok = (
            metrics_resp.status_code == 200 and "http_request" in metrics_resp.text
        )

    notes_ok = _print_summary(
        "GET /notes",
        [code for code, _ in notes_results],
        [ms for _, ms in notes_results],
    )
    prep_ok = _print_summary(
        "POST /prep-answer",
        [code for code, _ in prep_results],
        [ms for _, ms in prep_results],
    )
    print(f"GET /metrics: status={metrics_resp.status_code} prometheus_data={metrics_ok}")
    return 0 if (notes_ok and prep_ok and metrics_ok) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Send burst load to InterPrep Vault.")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--notes-requests", type=int, default=30)
    parser.add_argument("--prep-requests", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=5)
    args = parser.parse_args()
    return asyncio.run(
        run_load(
            args.base_url.rstrip("/"),
            args.notes_requests,
            args.prep_requests,
            args.concurrency,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
