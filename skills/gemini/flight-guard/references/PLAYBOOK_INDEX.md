# Flight Guard v2 Playbook Index

Maps training symptoms to deterministic Layer-2 probes and curated references listed in `EXTERNAL_ASSETS.json`.
All `CC-BY-SA-4.0` and unverified assets are strictly `link_only` with attribution and zero copied snippets.

| Symptom | First Deterministic Probe | Asset ID | Adoption Mode | License / Attribution |
| --- | --- | --- | --- | --- |
| High step-0 loss or flat initial curve | `check_training_health.py --mode early-check` (CB1-CB3) | `karpathy-recipe` | `link_only` | Andrej Karpathy blog post (2019), NOASSERTION |
| Unstable first 100 steps or bad LR warmup | `check_training_health.py --mode early-check` (CB4-CB10) | `microsoft-mup` | `pattern_only` | MIT, Microsoft mup |
| Plateau or river-valley suspicion | `check_fork_probe.py --mode compare-forks` (WSD decay) | `google-research-tuning-playbook` | `pattern_only` | Apache-2.0, Google Research |
| Temptation to change LR/clip without diagnosis | Fork-probe for root cause before any mitigation | `obra-superpowers-systematic-debugging` | `pattern_only` | MIT, Jesse Vincent (obra) |
| Sudden loss spike or step hang | `check_fork_probe.py --mode spike-triage` | `pytorch-flight-recorder` | `pattern_only` | BSD-3-Clause, PyTorch |
| Distributed resume drift or checkpoint lag | `check_training_health.py --mode preflight` (Gate 4) | `pytorch-torchtitan` | `pattern_only` | BSD-3-Clause, PyTorch TorchTitan |
| Short fixed-budget exploratory scout | `PROBE_RESULT` with `EXPLORATORY` classification | `karpathy-autoresearch` | `pattern_only` | MIT, Andrej Karpathy |
| Silent numerical or NaN masking investigation | `check_eval_integrity.py --mode lint-anti-cheat` | `stas00-the-art-of-debugging` | `link_only` | CC-BY-SA-4.0, Stas Bekman |
| Memory, throughput, or varlen GA debugging | `check_training_health.py --mode preflight` (A4) | `stas00-ml-engineering` | `link_only` | CC-BY-SA-4.0, Stas Bekman |
| PyTorch kernel or profiler lookup | `check_training_health.py --mode monitor` | `meta-pytorch-skills` | `link_only` | NOASSERTION, Meta PyTorch Skills |
| Narrow diagnostic pattern lookup | `check_eval_integrity.py --mode lint-anti-cheat` | `orchestra-research-ai-research-skills` | `pattern_only` | MIT, Orchestra Research (orchestration excluded) |
| Domain library API wrapper check | `check_eval_integrity.py --mode split-gate` | `k-dense-scientific-agent-skills` | `api_only` | MIT, K-Dense AI |
| 3D conformer physical validity canary | `domain_metrics.physical_canary_pass_rate` | `maabuu-posebusters` | `tool_dependency` | BSD-3-Clause, Martin Buttenschoen |
| TS optimization and physics verification | External project pipeline canary | `mdsim-ase-sella-xtb` | `tool_dependency` | LGPL-3.0-or-later, Sella / ASE / xTB |
| Curves, histograms, and dashboard viewing | External tracking UI (non-goal to rebuild) | `wandb-tensorboard-aim` | `tool_dependency` | MIT, W&B / TensorBoard / Aim |

## Attribution Note
- External references are consulted strictly under `QUARANTINE_OVERLAY.md`; Layer-2 scripts never vendor external skill packs or LGPL/CC-BY-SA code.
- Any `link_only` reference is cited by URL and asset ID only in `EXTERNAL_ASSETS.json`.
