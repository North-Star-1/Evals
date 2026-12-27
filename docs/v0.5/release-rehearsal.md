# v0.5 release rehearsal and recovery

## Pause and restore

1. Set `EVALS_PAUSE_V05_PRODUCERS=1` on every control-plane process and restart those processes. Pause any separately deployed producers that can submit jobs. Keep the legacy read endpoints available. Verify that v0.5 registration, comparison, verification, trigger dispatch, release publication, and fresh signed bundle export return `503 v05_producers_paused` after authentication.
2. Record pending jobs, decision IDs, publication digests, and the active application revision. Preserve the database, retained artifacts, and authorized trust configuration. Quiesce writers before taking a coordinated snapshot across the database and external artifact storage.
3. Restore to a separate database. Run the current application against the restored copy with the pause still set. Open legacy campaign decisions, frozen investigation plans, and v0.5 signed decision history. Confirm that the signed bytes and aggregate links survive, reliance is disabled, pending jobs stay queued, and foreign tenants remain denied.
4. Check the legacy reader on a separate duplicate of the restored database. Preserve the migrated copy and backup. If an older reader cannot open the duplicate, retain the current paused readers while diagnosing the failure.
5. Verify previously retained signed bundles offline with separately authorized trust. Record any mismatch, expiration, or missing dependency. Resume producers only after the incident owner verifies restored history, checks live authorization and trust, and receives the release approval required for the target scope.

The SQLite rehearsal used a coherent online SQLite backup followed by restoration to a new file. PostgreSQL used database-template cloning in a disposable loopback cluster for the populated control-plane database. The PostgreSQL fixture used an in-memory artifact store. A deployment with external artifact storage needs a coordinated recovery test for that store.

## Measure and verify

Run the full backend suite with the local PostgreSQL and Chromium test profiles available. The A20 focused suite can be rerun with a disposable loopback PostgreSQL cluster. `EVALS_A20_EVIDENCE_DIR` retains the rollback summaries.

```powershell
python -m pytest -q backend/tests
python -m pytest -q backend/tests/test_v05_part20_rehearsal.py
npm run test --workspace @evals/frontend
bun test shared/tests
```

Verify the signed local NO-GO and the archived artifact digests from the repository root.

```powershell
python -m backend.core.release_rehearsal verify docs/v0.5/evidence/part20/gate4-no-go.json --public-key docs/v0.5/evidence/part20/rehearsal-public-key.txt --evidence-dir docs/v0.5/evidence/part20
```

The public key belongs to this rehearsal record. Release decision trust and independent reviewer approval use their separately managed identities. [Acceptance evidence](acceptance-tests.md#a20) · [Profile matrix](evidence/part20/profile-matrix.md)
