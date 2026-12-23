"""Reproducible LongMemEval-Lite + Bilingual (ZH/EN) Benchmark for Memory Sidecar v4.0.

Evaluates 4 core capabilities inspired by LongMemEval & LoCoMo:
  1. Multi-session episodic recall (ZH + EN + mixed CJK/ASCII)
  2. Bi-temporal knowledge update accuracy (old fact superseded by newer fact_key)
  3. Procedural / workflow memory recall (ranked by outcome reinforcement)
  4. Abstention accuracy (correctly abstaining when fact is absent or forgotten)
"""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from .lite_store import LiteMemoryStore


def run_longmemeval_lite() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        store = LiteMemoryStore(Path(td) / "bench.db")

        # 1. Seed multi-session bilingual facts
        store.remember("部署架构：NEW服务器运行PostgreSQL 18.7与Hindsight 1.4.1和gbrain 0.60.879.0。", fact_key="infra.stack", source="hermes")
        store.remember("社媒运营策略：抖音双账号分为AI实战账号与萌宠账号，图文联动知乎和公众号。", fact_key="social.strategy", source="openmausbot")
        store.remember("Primary LLM failover chain: DeepSeek -> SenseNova (no-think) -> GPT-6.3-astra.", fact_key="llm.chain", source="kmm")
        store.remember("Weekly backup target is /mnt/data 18TB HDD with 0600 permissions.", fact_key="ops.backup", source="hermes")

        # 2. Seed bi-temporal knowledge updates (old -> new on same fact_key)
        store.remember("Default embedding model was text-embedding-ada-002.", fact_key="embed.model", source="hermes")
        store.remember("Default embedding model updated to intfloat/multilingual-e5-small.", fact_key="embed.model", source="hermes")

        store.remember("主推理网关曾经使用WorkBuddy2API。", fact_key="gateway.primary", source="hermes")
        store.remember("主推理网关已切换为DeepSeek官方API与本地GPT转发。", fact_key="gateway.primary", source="hermes")

        # 3. Seed procedural memories (verified vs failed strategy)
        store.remember(
            "Upgrade gbrain via staged clone DB and gbrain apply-migrations --yes --no-autopilot-install.",
            kind="procedure", fact_key="proc:gbrain_upgrade", title="Safe gbrain upgrade", success_delta=3,
        )
        store.remember(
            "通过pg_dump冷备与并行venv切换实现Hindsight零停机升级，保持systemd unit零pin漂移。",
            kind="procedure", fact_key="proc:hindsight_upgrade", title="Hindsight零停机升级", success_delta=4,
        )

        # 4. Seed a fact and explicitly forget it (tests abstention after forget)
        forgot_res = store.remember("Temporary test token alpha-998811 for staging only.", fact_key="temp.alpha", source="test")
        store.forget(forgot_res["memory_id"], reason="expired_staging_fact")

        latencies_ms: list[float] = []

        def timed_recall(q: str, **kw: Any) -> list[dict[str, Any]]:
            t0 = time.perf_counter()
            res = store.recall(q, **kw)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            return res

        # --- Evaluate 1: Episodic Bilingual Recall (4 cases) ---
        ep_cases = [
            ("PostgreSQL Hindsight版本", "1.4.1"),
            ("抖音双账号 社媒运营", "萌宠账号"),
            ("LLM failover DeepSeek", "SenseNova"),
            ("backup 18TB HDD", "/mnt/data"),
        ]
        ep_hits = sum(1 for q, expected in ep_cases if any(expected in r["text"] for r in timed_recall(q, limit=3)))

        # --- Evaluate 2: Knowledge Update Accuracy (2 cases: must return NEW, NOT superseded OLD) ---
        upd_cases = [
            ("embedding model", "multilingual-e5-small", "ada-002"),
            ("主推理网关", "DeepSeek官方API", "WorkBuddy2API"),
        ]
        upd_hits = 0
        for q, new_tok, old_tok in upd_cases:
            hits = timed_recall(q, limit=3)
            if hits and new_tok in hits[0]["text"] and all(old_tok not in h["text"] for h in hits):
                upd_hits += 1

        # --- Evaluate 3: Procedural Recall (2 cases) ---
        proc_cases = [
            ("gbrain upgrade migrations", "apply-migrations"),
            ("Hindsight零停机升级", "并行venv"),
        ]
        proc_hits = sum(1 for q, expected in proc_cases if any(expected in r["text"] for r in timed_recall(q, kind="procedure", limit=3)))

        # --- Evaluate 4: Abstention Accuracy (3 cases: absent facts + forgotten fact must return 0) ---
        abs_queries = ["火星殖民地发射计划", "quantum_flux_capacitor_999", "alpha-998811"]
        abs_hits = sum(1 for q in abs_queries if len(timed_recall(q, limit=3)) == 0)

        latencies_ms.sort()
        p95 = latencies_ms[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))]
        return {
            "benchmark": "LongMemEval-Lite-Bilingual-v4.0",
            "episodic_recall_at_3": round(ep_hits / len(ep_cases), 4),
            "knowledge_update_accuracy": round(upd_hits / len(upd_cases), 4),
            "procedural_recall_at_3": round(proc_hits / len(proc_cases), 4),
            "abstention_accuracy": round(abs_hits / len(abs_queries), 4),
            "overall_score": round((ep_hits + upd_hits + proc_hits + abs_hits) / (len(ep_cases) + len(upd_cases) + len(proc_cases) + len(abs_queries)), 4),
            "p95_latency_ms": round(p95, 3),
            "total_cases": len(ep_cases) + len(upd_cases) + len(proc_cases) + len(abs_queries),
        }


if __name__ == "__main__":
    print(json.dumps(run_longmemeval_lite(), ensure_ascii=False, indent=2))
