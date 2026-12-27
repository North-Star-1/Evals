"""An operator-installable example for the scalar conformance protocol."""

from statistics import fmean


def describe(_):
    return {"protocol": "evals-extension.scalar.v1", "id": "mean-example", "version": "1.0",
            "profiles": ["local-cpu"], "rights": ["describe", "estimate", "collect", "reduce", "verify"],
            "replay_tolerance": 1e-8}


def estimate(request):
    count = len(request["samples"])
    return {"samples": count, "memory_bytes": 256 * count}


def collect(request):
    return {"observations": [{"sample_index": index, "value": value} for index, value in enumerate(request["samples"])]}


def reduce(batch):
    values = [row["value"] for row in batch["observations"]]
    return {"metric": "mean", "value": fmean(values), "count": len(values)}


def verify(request):
    return {"verified": reduce(request["batch"]) == request["result"]}
