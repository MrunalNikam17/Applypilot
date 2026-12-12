# Phase 3 Evaluation Results

Labels evaluated: **100**.
Existing stored matches were evaluated without recomputing the labeled sample.

## Label audit and target-domain filter

| Audit | Count |
|---|---:|
| Total labels | 100 |
| Class 0 | 29 |
| Class 1 | 42 |
| Class 2 | 29 |
| India bucket | 14 |
| Remote bucket | 28 |
| outside_india_onsite bucket | 58 |
| Labeled TECH outside target domains (unchanged) | 53 |
| All TECH jobs removed by target-domain filter | 1577 |

Remote types in the labeled sample (separate from location buckets): `{'hybrid': 11, 'onsite': 60, 'remote': 29}`.

## Protocol and sample caveat

The learned-weight model uses deterministic 5-fold stratified cross-validation (seed 42).
Every learned score in the metrics table is out-of-fold; the final learned weights and
cross-validated AUC are reported separately. Fixed retrieval ablations and default
component scores are not tuned on these labels.
The labels are a stratified, score-aware sample—not a probability sample of all jobs.
nDCG, Precision@5, Spearman, calibration, AUC, and ablation comparisons are all
conditional on these selection strata; none is a population-weighted estimate.
In particular, calibration and precision reflect this sample's relevance prevalence.
Target-domain filtering excludes some already-labeled TECH jobs from future results;
their saved matches remain unchanged and are included in this evaluation.

## Ranking metrics and paired bootstrap 95% confidence intervals

| Model | nDCG@10 CI | Precision@5 CI | Spearman CI | Paired nDCG delta CI |
|---|---:|---:|---:|---:|
| Keyword-only (BM25) | 0.619 [0.376, 0.836] | 1.000 [1.000, 1.000] | 0.156 [-0.045, 0.367] | [-0.100, 0.435] (within CI) |
| Dense-only | 0.560 [0.296, 0.766] | 1.000 [0.600, 1.000] | 0.113 [-0.084, 0.287] | [-0.292, 0.475] (within CI) |
| Hybrid RRF | 0.654 [0.407, 0.867] | 1.000 [1.000, 1.000] | 0.169 [-0.016, 0.359] | [-0.101, 0.503] (within CI) |
| Hybrid + cross-encoder | 0.447 [0.267, 0.666] | 0.800 [0.400, 1.000] | 0.212 [0.031, 0.370] | [-0.321, 0.358] (within CI) |
| Full component score (default weights) | 0.464 [0.130, 0.721] | 0.800 [0.200, 1.000] | 0.247 [0.031, 0.433] | reference |
| Full component score (learned weights, OOF) | 0.708 [0.479, 0.910] | 1.000 [0.600, 1.000] | 0.316 [0.139, 0.476] | [0.007, 0.598] |

Flag a difference when the paired 95% nDCG delta interval includes zero.

## Calibration (default full component score)

| Score bucket | Jobs | Mean score | Mean label | % label 2 |
|---|---:|---:|---:|---:|
| 0-20 | 14 | 15.75 | 0.786 | 21.4% |
| 20-40 | 60 | 29.49 | 1.000 | 28.3% |
| 40-60 | 23 | 47.58 | 1.130 | 34.8% |
| 60-80 | 3 | 66.60 | 1.000 | 33.3% |
| 80-100 | 0 | 0.00 | 0.000 | 0.0% |

## Fit-weight model

Cross-validated AUC (relevance >= 1): **0.651**.

| Component | Default weight | Learned weight |
|---|---:|---:|
| required_skill_coverage | 0.4500 | 0.2804 |
| nice_to_have_coverage | 0.2500 | 0.0515 |
| semantic_fit | 0.1500 | 0.0601 |
| level_fit | 0.1000 | 0.2734 |
| location_fit | 0.0500 | 0.3346 |

## Ten largest label/score disagreements

Disagreement is `abs(label - 2*score/100)`; review the saved match and label.

| Job ID | Company | Title | Label | Score | Disagreement |
|---:|---|---|---:|---:|---:|
| 1572 | Recursion Pharmaceuticals | Senior AI Researcher | 2 | 15.44 | 1.691 |
| 1986 | Instacart | Applied Scientist II - Advertiser Optimization | 2 | 17.63 | 1.647 |
| 4772 | Sarvam AI | Software Development Engineer 3, Data Infrastructure | 2 | 17.89 | 1.642 |
| 3040 | Okta | Manager, Site Reliability Engineer | 2 | 24.25 | 1.515 |
| 2093 | Pinterest | Data Analytics Engineer II | 2 | 24.35 | 1.513 |
| 1951 | Dropbox | Infrastructure Software Engineer | 2 | 24.96 | 1.501 |
| 3907 | CRED | fraud analytics engineer | 2 | 26.64 | 1.467 |
| 1357 | SambaNova Systems | Cloud Platform Engineer Intern (India) | 2 | 26.93 | 1.461 |
| 1848 | Coinbase | Data Analytics Engineer | 2 | 29.86 | 1.403 |
| 2254 | Discord | Senior Software Engineer, Enterprise Platform | 2 | 30.25 | 1.395 |

## Explanation faithfulness

Revalidated explanations: 100; validator rejection rate: 100.0%; share mentioning a skill absent from `components_json`: 0.0%.

## Latency

| Path | Queries/candidates | p50 ms | p95 ms | Batch total ms |
|---|---:|---:|---:|---:|
| Search | 100 | 122.20 | 171.20 | - |
| Match compute (single-job DB + deterministic scoring) | 100 | 2.6194 | 3.5545 | - |
| Cross-encoder batch inference | 20 | - | - | 12998.45 |

## Skill-extraction annotation status

Use `python scripts/label_extraction.py` to hand-label 50 random TECH jobs.
Its `--report` mode computes required/nice-to-have field precision, recall, and F1
for rule-only, LLM-only,
and the union, using `JobSkill.source`.

## Blind relabel agreement

Second-pass labels are pending. Run `python scripts/relabel_check.py` to serve 20
previously labeled jobs without exposing the original answers; the script reports
agreement and Cohen's kappa after the second labels are entered.

## Limitations

- Label count: 100 (minimum reached, but uncertainty remains substantial).
- Single labeler; no inter-annotator reliability estimate is available.
- Score-aware stratified sampling makes metrics sample-conditional.
- Bootstrap intervals do not correct sampling bias.
- Relevance >= 1 defines positives for AUC and Precision@5; nDCG uses graded labels.
