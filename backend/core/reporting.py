"""Snapshot the policy inputs used for an issued release decision."""
from backend.core.release_gate import StratumSummary, wilson_upper_bound
from backend.schemas.entities import ReleaseDecision, RiskContract


def build_release_report(
    *, decision: ReleaseDecision, summaries: list[StratumSummary], contract: RiskContract,
) -> dict:
    by_stratum = {item.stratum: item for item in summaries}
    strata = []
    for name in dict.fromkeys([*contract.sampling.strata, *by_stratum]):
        item = by_stratum.get(name, StratumSummary(stratum=name, valid_trials=0))
        failures = item.noncritical_failures
        strata.append({
            **item.model_dump(mode="json"),
            "upper_bound_95": (
                wilson_upper_bound(n=item.valid_trials, k=failures, confidence=0.95)
                if item.valid_trials else None
            ),
            "confidence": 0.95,
        })
    return {
        "decision": decision.model_dump(mode="json"),
        "contract_digest": contract.contract_digest,
        "contract_id": str(contract.id),
        "contract_version": contract.version,
        "fixture_ref": contract.fixture_ref,
        "fixture_digest": contract.fixture_digest,
        "finding_source": contract.finding_source.model_dump(mode="json") if contract.finding_source else None,
        "strata": strata,
        "limitations": [
            "Bounds describe the tested distribution.",
            "Invalid trials are excluded from valid sample counts.",
            "Per-stratum bounds describe noncritical failures at one-sided 95% confidence. Critical failures are reported separately.",
        ],
        "approvals": ([{
            **contract.approval.model_dump(mode="json"),
            "contract_id": str(contract.id), "contract_version": contract.version,
            "contract_digest": contract.contract_digest,
        }] if contract.approval else []),
        "waivers": None,
    }
