"""Small protocol tests. Live worker and GPU runs are a separate explicit command."""
from copy import deepcopy

import pytest

from scripts.semantic_protocol import heldout, summarize
from scripts.worker_evidence import expected_arms


def encode(text):
    return text.split()


def test_frozen_lexical_pairs_are_distinct_and_unseen_in_discovery():
    rows=heldout(encode)
    assert len(rows)==30
    assert len({r["group_id"] for r in rows})==30
    assert len({r[k] for r in rows for k in ("prompt","patch_prompt")})==60
    for r in rows:
        assert r["split"]=="validation"
        assert r["prompt"].split()[3]==r["target_token"].strip()
        assert r["patch_prompt"].split()[3]==r["foil_token"].strip()
        assert r["expected_output"]==r["foil_token"]
        assert r["recipient_token_index"]==r["donor_token_index"]==3


def test_invalid_token_boundary_cannot_be_dropped():
    with pytest.raises(ValueError):
        heldout(lambda text: ["h","ot"] if text==" hot" else encode(text))


def observations():
    return [dict(group=row["group_id"],position=3,control_position=1,clean=1,changed=-1,
                 sham=-1,patched=0.5,random_control=-1) for row in heldout(encode)]


@pytest.mark.parametrize("mode",["missing","duplicate","sham","nonfinite"])
def test_incomplete_or_invalid_study_is_rejected(mode):
    rows=observations()
    if mode=="missing":
        rows.pop()
    elif mode=="duplicate":
        rows[-1]=deepcopy(rows[0])
    elif mode=="sham":
        rows[0]["sham"]=1
    else:
        rows[0]["patched"]=float("nan")
    with pytest.raises(ValueError):
        summarize(rows)


@pytest.mark.parametrize("effect,direction",[(1,"supported"),(-1,"contradicted"),(0,"inconclusive")])
def test_matched_control_is_primary_comparator(effect,direction):
    rows=observations()
    for row in rows:
        row["random_control"]=row["patched"]-effect
    result=summarize(rows)
    assert result["direction"]==direction
    assert result["mean_matched_margin_nats"]==effect
    assert result["flips_to_donor"]==30
    assert result["clean_and_changed_correct"]==30


def test_control_site_cannot_be_replaced_by_primary_site():
    cell={"control_mapping":dict(seed=7,pool_size=4,recipient=3,donor=3)}
    with pytest.raises(AssertionError,match="control mapping"):
        list(expected_arms(heldout(encode)[0],cell,True))
