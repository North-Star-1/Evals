"""Temporary observation of the real spawned child, only for isolated parity fixtures."""
import json
from pathlib import Path


def record_claim(db_path, scope, attempt_id):
    from backend.core.investigation_worker import execute_claim
    from backend.core.forensics_adapter import _score_observer
    import numpy as np

    work = Path(db_path).parent / scope[-1]
    work.mkdir(exist_ok=False)
    with (work / "index.jsonl").open("x",encoding="utf-8") as index:
        count = 0

        def observe(prompt, donor, seed, edit, token, foil, logits, input_ids):
            nonlocal count
            name = f"{count}.npy"
            np.save(work/name, np.asarray(logits,dtype=np.float32),allow_pickle=False)
            print(json.dumps(dict(prompt=prompt, donor=donor, seed=seed, edit=edit,
                                  token=token, foil=foil, input_ids=input_ids, file=name, attempt=attempt_id)),file=index)
            count += 1

        key = _score_observer.set(observe)
        try:
            execute_claim(db_path, scope, attempt_id)
        finally:
            _score_observer.reset(key)
