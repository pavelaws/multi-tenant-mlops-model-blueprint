"""UAT checks the model as a service: contract and latency. Accuracy was checked by the pipeline.

Add a load test (for example with Locust) sized to the dashboard's expected peak before the
first production release.
"""
import os
import statistics
import time
from pathlib import Path

import boto3
import pytest

ENDPOINT = f"{os.environ['TENANT_ID']}-dropout-risk"
RUNTIME = boto3.client("sagemaker-runtime", region_name=os.environ["AWS_REGION"])
ROWS = [r for r in (Path(__file__).parent / "reference_rows.csv").read_text().splitlines() if r.strip()]
P95_LIMIT_MS = float(os.environ.get("P95_LIMIT_MS", "300"))


def invoke(row: str) -> tuple[float, float]:
    start = time.perf_counter()
    response = RUNTIME.invoke_endpoint(EndpointName=ENDPOINT, ContentType="text/csv", Body=row)
    elapsed_ms = (time.perf_counter() - start) * 1000
    return float(response["Body"].read().decode().strip().split(",")[0]), elapsed_ms


@pytest.mark.parametrize("row", ROWS)
def test_returns_a_probability(row):
    score, _ = invoke(row)
    assert 0.0 <= score <= 1.0


def test_latency_p95():
    timings = [invoke(ROWS[i % len(ROWS)])[1] for i in range(100)]
    p95 = statistics.quantiles(timings, n=20)[18]
    assert p95 < P95_LIMIT_MS, f"p95 {p95:.0f} ms over {P95_LIMIT_MS:.0f} ms"
