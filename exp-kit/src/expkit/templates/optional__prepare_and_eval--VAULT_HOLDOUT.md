# Physical Vault Holdout & External Data Sealing (`gpu01` Runbook)

Use OS-level isolation so autonomous coding agents can **never** read final held-out labels or silently swap external dataset files (`.parquet` / `.sdf` / `.csv`).

## 1. Human-Owned Private Vault (`chmod 700`)

Store final test labels and `EXPKIT_RECORDS_ROOT` outside the agent's readable paths:

```bash
# Run once as the human PI account (never exposed to the agent workspace)
mkdir -p ~/vault/{{NAME}}/private_test ~/vault/{{NAME}}/records
chmod 700 ~/vault/{{NAME}} ~/vault/{{NAME}}/private_test ~/vault/{{NAME}}/records
mv data/final_test_labels.parquet ~/vault/{{NAME}}/private_test/
```

Run final evaluation ONLY via human-invoked `expkit eval-test` (which rejects `EXPKIT_AGENT=1` and appends an immutable read audit record to `test_reads.jsonl`).

## 2. Read-Only Container Mount (Apptainer / Singularity)

Expose only public training/validation assets read-only inside agent jobs; never bind `private_test/`:

```bash
apptainer exec \
  --bind /data/{{NAME}}/public:/data:ro \
  --bind "$WORKTREE_DIR":/workspace \
  --env EXPKIT_AGENT=1 \
  /opt/containers/chem_ml.sif \
  python /workspace/train.py --data-dir /data
```

## 3. External Data Sealing (`data_manifest`)

Generate a SHA-256 manifest, place it inside `prepare_and_eval/` (covered by `frozen_paths`), and register `"data_manifest"` in `contract.json`:

```bash
(cd /data/{{NAME}}/public && sha256sum train.parquet val.parquet split_manifest.json) \
  > prepare_and_eval/data.sha256
```

In `contract.json` (before tagging `baseline/{{NAME}}/v1` and running `expkit freeze`):

```json
{
  "frozen_paths": ["contract.json", "prepare_and_eval/", "locked/"],
  "data_manifest": "prepare_and_eval/data.sha256"
}
```

Verify external dataset bytes against the signed baseline tag:

```bash
python -B -O ~/.gemini/config/hooks/baseline_anchor.py \
  --repo . --data-root /data/{{NAME}}/public
```
