"""Stepped write ramp with constant shadow reads: write RPS/latency and read latency under write.

Starts a `load-cs` job, walks the target write rate through the steps (0 = MAX), keeps
`content_reader` at a constant read rate and records, per step:
  - committed documents/s from `content.corpus_counters` (`/api/v1/corpus/statistics`, load-cs delta);
  - batch commit latency (`elapsed_ms` of `Committed batch=...` INFO lines of content_worker);
  - shadow read rate and latency (per-second `content.read_workload_stats` samples).
Afterwards it sets the reader back to 0 and cancels the job; run `cs_ops.py verify` and
`purge --percent 100 --yes` to check and delete the generated documents.

    python -X utf8 tools/load/write_read_ramp.py --url http://localhost:8084 --env-file .env \
        --steps 10,50,100,200,400,800,0 --step-seconds 45 --read-rate 100 \
        --out docs/coursework/stages/final-report/write-read-ramp.json

OPERATOR_TOKEN is read from the environment or the env file and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

COMMITTED = re.compile(r"Committed batch=(\S+) job=(\S+) documents=(\d+) inserted=(\d+) duplicates=\d+ elapsed_ms=([\d.]+)")


def token_from(env_file: str | None) -> str:
    if os.environ.get("OPERATOR_TOKEN"):
        return os.environ["OPERATOR_TOKEN"]
    for line in Path(env_file or ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("OPERATOR_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("OPERATOR_TOKEN is not set")


class Stand:
    def __init__(self, url: str, token: str):
        self.url, self.token = url.rstrip("/"), token

    def call(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        h = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.url + "/api/v1" + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None, headers=h)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, int(round(q / 100 * len(ordered) + 0.5)) - 1))], 1)


def ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://localhost:8084")
    p.add_argument("--env-file", default=".env")
    p.add_argument("--steps", default="10,50,100,200,400,800,0")
    p.add_argument("--step-seconds", type=int, default=45)
    p.add_argument("--warmup-seconds", type=int, default=10, help="discarded at the start of each step")
    p.add_argument("--read-rate", type=int, default=100)
    p.add_argument("--baseline-seconds", type=int, default=40, help="reads without writes before the ramp")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    stand = Stand(a.url, token_from(a.env_file))
    steps = [int(s) for s in a.steps.split(",")]

    def load_count() -> int:
        return stand.call("GET", "/corpus/statistics")["stored_by_scope"].get("load-cs", 0)

    def reader_samples(since: float, until: float) -> list[dict]:
        hist = stand.call("GET", "/read-load")["history"]
        return [h for h in hist if since <= ts(h["at"]) <= until and h.get("reads")]

    def committed(job_id: str, since: float, until: float, seen: set) -> list[tuple[float, int]]:
        q = urllib.parse.urlencode({"service": "content_worker", "q": job_id, "limit": 150})
        out = []
        for item in stand.call("GET", "/logs?" + q)["items"]:
            m = COMMITTED.search(item["message"])
            if m and m.group(2) == job_id and m.group(1) not in seen and since <= ts(item["at"]) <= until:
                seen.add(m.group(1))
                out.append((float(m.group(5)), int(m.group(4))))
        return out

    result = {"url": a.url, "read_rate": a.read_rate, "step_seconds": a.step_seconds,
              "warmup_seconds": a.warmup_seconds, "started_at": datetime.now().astimezone().isoformat(), "steps": []}
    stand.call("PATCH", "/read-load", {"target_rate": a.read_rate})
    time.sleep(5)
    t0 = time.time()
    reads: list[dict] = []
    while time.time() - t0 < a.baseline_seconds:
        time.sleep(10)
        reads += reader_samples(time.time() - 10, time.time())
    result["baseline"] = summarise_reads(reads)
    print("baseline", result["baseline"], flush=True)

    job = stand.call("POST", "/replays", {"snapshot_id": "load-cs", "target_rate": steps[0]},
                     {"Idempotency-Key": f"write-read-ramp-{int(time.time())}"})
    result["job_id"] = job["id"]
    seen: set = set()
    try:
        for i, rate in enumerate(steps):
            if i:
                stand.call("PATCH", f"/replays/{job['id']}/rate", {"target_rate": rate})
            begin = time.time()
            time.sleep(a.warmup_seconds)
            c0, m0 = load_count(), time.time()
            lat: list[tuple[float, int]] = []
            reads = []
            last = m0
            while time.time() - begin < a.step_seconds:
                time.sleep(max(0.1, min(3, a.step_seconds - (time.time() - begin))))
                now = time.time()
                lat += committed(job["id"], last - 2, now, seen)
                reads += reader_samples(last, now)
                last = now
            c1, m1 = load_count(), time.time()
            status = stand.call("GET", f"/replays/{job['id']}")
            step = {"target_rate": rate, "label": "MAX" if rate == 0 else str(rate),
                    "committed_per_sec": round((c1 - c0) / (m1 - m0), 1),
                    "batches": len(lat), "batch_docs_median": statistics.median([d for _, d in lat]) if lat else None,
                    "commit_p50_ms": pct([l for l, _ in lat], 50), "commit_p95_ms": pct([l for l, _ in lat], 95),
                    "backlog_end": status.get("backlog"), "reads": summarise_reads(reads)}
            result["steps"].append(step)
            print(json.dumps(step, ensure_ascii=False), flush=True)
    finally:
        stand.call("PATCH", "/read-load", {"target_rate": 0})
        stand.call("POST", f"/replays/{job['id']}/cancel")
        result["finished_at"] = datetime.now().astimezone().isoformat()
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("saved", a.out, "job", job["id"])


def summarise_reads(samples: list[dict]) -> dict:
    if not samples:
        return {"samples": 0}
    med = lambda k: round(statistics.median([s[k] for s in samples if s.get(k) is not None]), 1)
    return {"samples": len(samples), "reads_per_sec": med("reads_per_sec"), "p50_ms": med("p50_ms"),
            "p95_ms": med("p95_ms"), "p95_worst_ms": max(s["p95_ms"] for s in samples if s.get("p95_ms") is not None),
            "errors": sum(s.get("errors", 0) for s in samples),
            "repeat_ratio_max": max(s.get("repeat_ratio", 0) for s in samples)}


if __name__ == "__main__":
    main()
