# Phase 3 Evaluation Results

Labels evaluated: **100**.
The 100 training labels were not changed. All TECH matches have been recomputed under
the Phase 3.7 weights version; older evaluation tables below are historical.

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

## Phase 3.5 explanation faithfulness (historical)

Revalidated explanations: 100; validator rejection rate: 100.0%; share mentioning a skill absent from `components_json`: 0.0%.

## Latency

| Path | Queries/candidates | p50 ms | p95 ms | Batch total ms |
|---|---:|---:|---:|---:|
| Search | 100 | 186.39 | 243.77 | - |
| Match compute (single-job DB + deterministic scoring) | 100 | 3.1093 | 4.0383 | - |
| Cross-encoder model load | - | - | - | 9677.39 |
| Cross-encoder warm batch inference | 20 | - | - | 17147.77 |

## Skill-extraction annotation status (not pursued)

No extraction-label annotations were collected or modified for Phase 3.7; no
additional manual labeling was requested.

## Blind relabel agreement (not pursued)

No second-pass relabeling was performed and no relabel rows were added.

## Phase 3.5 scoring-quality diagnostics

Component-only AUC uses relevance >= 1 as positive; intervals are paired percentile bootstrap 95% CIs.

| Component | AUC [95% CI] | Spearman [95% CI] | Null |
|---|---:|---:|---:|
| required_skill_coverage | 0.682 [0.546, 0.790] | 0.162 [-0.033, 0.350] | 11.0% |
| nice_to_have_coverage | 0.509 [0.300, 0.679] | -0.073 [-0.442, 0.302] | 78.0% |
| semantic_fit | 0.523 [0.391, 0.635] | 0.113 [-0.064, 0.300] | 0.0% |
| level_fit | 0.560 [0.429, 0.681] | 0.107 [-0.075, 0.297] | 0.0% |
| location_fit | 0.608 [0.506, 0.703] | 0.331 [0.162, 0.489] | 0.0% |

### Strict relevance thresholds

AUC positives are relevance >= 1 or label == 2, respectively.

| Model | Precision@5 >=1 | Precision@5 ==2 | AUC >=1 | AUC ==2 |
|---|---:|---:|---:|---:|
| Keyword-only (BM25) | 1.000 | 0.200 | 0.647 | 0.520 |
| Dense-only | 1.000 | 0.400 | 0.536 | 0.584 |
| Hybrid RRF | 1.000 | 0.600 | 0.619 | 0.562 |
| Hybrid + cross-encoder | 0.800 | 0.000 | 0.649 | 0.577 |
| Full component score (default weights) | 0.800 | 0.400 | 0.671 | 0.593 |
| Full component score (learned weights, OOF) | 1.000 | 0.600 | 0.614 | 0.724 |

### Paired learned-weight deltas

Intervals are bootstrap 95% CIs for learned OOF score minus the comparator; a CI containing zero is not distinguishable at this uncertainty level.

| Comparison | nDCG@10 delta [95% CI] | Spearman delta [95% CI] |
|---|---:|---:|
| Learned vs Keyword-only (BM25) | [-0.137, 0.396] (within CI) | [-0.116, 0.426] (within CI) |
| Learned vs Hybrid RRF | [-0.216, 0.370] (within CI) | [-0.115, 0.399] (within CI) |

### Weight stability and regularization

Unregularized weights use 200 class-stratified bootstrap resamples; intervals are percentile 95% CIs.
Nonnegative L2 (strength=1.0) stratified 5-fold CV AUC: **0.637**.

| Component | Bootstrap mean | 95% interval | L2 nonnegative weight |
|---|---:|---:|---:|
| required_skill_coverage | 0.2749 | [0.0000, 0.5016] | 0.2001 |
| nice_to_have_coverage | 0.0611 | [0.0000, 0.1874] | 0.0460 |
| semantic_fit | 0.0726 | [0.0000, 0.2698] | 0.0744 |
| level_fit | 0.2582 | [0.0000, 0.5571] | 0.2205 |
| location_fit | 0.3333 | [0.1011, 0.5540] | 0.4590 |

### Phase 3.5 skill-match and UI calibration (historical; superseded)

This earlier analysis included nice-to-have coverage and is retained for reproducibility only. Phase 3.6 below supersedes it: the displayed score uses required-skill coverage and semantic fit only; nice-to-have skills are informational, and eligibility stays separate.

Skill-match-only metrics: nDCG@10=0.368, Precision@5=0.400, Spearman=0.147, AUC(>=1)=0.628, AUC(==2)=0.529.
UI recommendation: badge the calibrated skill_match, not eligibility or the composite ranking score; eligibility affects ordering separately.
Calibration uses cross-fitted isotonic regression on out-of-fold skill scores; the displayed 0-100 value is expected relevance divided by 2 and scaled to percent.
Frozen full-sample mapping breakpoints (`skill_match` -> badge): 0.023->0.0, 0.029->39.5, 0.121->39.5, 0.125->40.0, 0.206->40.0, 0.209->50.0, 0.234->50.0, 0.237->60.0, 0.268->60.0, 0.271->60.3, 0.670->60.3

| Calibrated skill-match band | Jobs | Mean badge | Mean label | % label 2 |
|---|---:|---:|---:|---:|
| 0-20 | 0 | 0.00 | 0.000 | 0.0% |
| 20-40 | 21 | 37.40 | 1.000 | 28.6% |
| 40-60 | 45 | 48.36 | 1.000 | 33.3% |
| 60-80 | 33 | 62.04 | 1.030 | 24.2% |
| 80-100 | 1 | 100.00 | 0.000 | 0.0% |

This mapping is fitted from only 100 labels; its uncertainty is wide and it is sample-conditional, not a population probability.

### Target-domain filter audit

Post-SWE-exception audit: label 2 jobs outside the default target domains **11 / 29**; label >= 1 jobs outside **27 / 71**. The rule is active: SWE/software-engineering titles in `other` are retained, except explicit security, DevOps, mobile, and hardware-like roles.
The filter keeps **2,538 / 3,297** TECH jobs and removes **759**. Seeded sample of removed `other`-domain titles:

- Data Science Intern (2027 Start)
- Data Science Intern [Summer 2027]
- Data Science, Metrics
- Director, Data Science
- Embedded Software Engineer
- Lead Research Engineer / Scientist, Reinforcement Learning
- Member of Technical Staff (Perplexity Frontier Research)
- Member of Technical Staff (Search Quality Analyst)
- Member of Technical Staff (Secure Intelligence Institute)
- Member of Technical Staff (TPM, Compute)
- Member of Technical Staff (Web Access Engineer, Search Crawler)
- Member of Technical Staff, Agentic Environments
- Research Engineer
- Research Engineer (Reinforcement Learning)
- Research Engineer / Scientist, Pretraining Alignment
- Research Engineer - Benchmarking
- Research Engineer, Intern - Benchmarking
- Research Engineer, Knowledge Team
- Research Engineer, Post-Training Model Evaluations
- Research Engineer, Pretraining Scaling - London
- Research Engineer, RL Engineering
- Research Engineer, Visual Safety
- Senior Network Engineer
- Senior Network Engineer
- Senior Network Engineer (NL, India Remote or Singapore Remote)
- Senior Staff Manager, Data Science
- Specialist Solutions Architect (Data Warehousing)
- Staff Research Engineer, Discovery Team
- Staff Research Engineer, Multi-Agent Scaling
- Test Automation Engineer

### Explanation validator audit (Phase 3.6 regeneration; historical)

The seeded sample contains 100 labeled TECH matches. All 100 explanations were regenerated locally from saved components and stored with provenance `template`; LLM-generated=0. No external LLM request was made (not a rate-limit event). Validator rejected **0 / 100 (0%)** generated explanations; ungrounded-skill share was **0 / 100 (0%)**. LLM-only rejection and grounding rates are N/A because no LLM explanations were generated.

The five examples below are prior blank saved explanations, rejected before regeneration because each contained zero sentences:

| Job ID | Title | Prior value | Rejection reason |
|---:|---|---|---|
| 81 | Frontend Chip Design Engineer | `[empty]` | Explanation must contain 2 or 3 sentences. |
| 83 | Hardware Systems Engineer, Signal Integrity | `[empty]` | Explanation must contain 2 or 3 sentences. |
| 139 | Forward Deployed Software Engineer | `[empty]` | Explanation must contain 2 or 3 sentences. |
| 275 | Applied AI Engineer | `[empty]` | Explanation must contain 2 or 3 sentences. |
| 304 | Senior React Full-stack Developer | `[empty]` | Explanation must contain 2 or 3 sentences. |

## Phase 3.6 scoring cleanup and semantic-fit experiment (historical)

The Phase 3.7 required-skill score below supersedes this scoring definition and its
semantic-fit weight.

The displayed skill-match raw score is `0.85 * required_skill_coverage + 0.15 * semantic_fit`, renormalized over non-null components, then mapped through the saved monotone calibration to 0-100. Nice-to-have skills are excluded from the percentage and shown only as bonus information. `level_fit` and `location_fit` remain separate eligibility outputs. Legacy scoring remains available with `MATCH_SCORE_MODE=legacy`.

The fixed-weight metric calculation uses deterministic 5-fold stratified evaluation (seed 42); weights are not fit or tuned on these labels. AUC is for relevance >= 1.

| Fixed score | Weights | OOF AUC | OOF Spearman |
|---|---|---:|---:|
| Raw skill match | required=0.85, semantic=0.15 | 0.608 | 0.099 |

The semantic experiment compares three deterministic similarities on the same 100 labels. CIs are 1,000-resample percentile bootstrap 95% intervals. No AUC interval excludes chance (0.5); Spearman intervals all include zero. Keep semantic fit at 0.15.

| Semantic variant | AUC [95% CI] | Spearman [95% CI] | Clears chance? |
|---|---:|---:|---|
| Max over project vectors | 0.581 [0.462, 0.706] | 0.131 [-0.049, 0.319] | No |
| Whole-profile cosine | 0.536 [0.412, 0.647] | 0.113 [-0.080, 0.292] | No |
| Title-only cosine | 0.601 [0.469, 0.717] | 0.135 [-0.057, 0.330] | No |

The safer target-domain rule now keeps label-2 jobs **18 / 29** and label >= 1 jobs **44 / 71**; overall it removes **759 / 3,297 TECH** jobs. Existing labels and the 40 frozen-set rows were not modified; all 40 frozen rows remain unlabeled.

| Explanation provenance | Count | Validator rejection | Ungrounded skills |
|---|---:|---:|---:|
| Template (local regeneration) | 100 | 0 / 100 (0%) | 0 / 100 (0%) |
| LLM | 0 | N/A | N/A |

### Frozen holdout (unchanged; not used in Phase 3.7)

The existing 40 rows remain unlabeled and were not read or changed for this update.
No frozen-set labeling or evaluation was performed.

### Limitations

- Label count: 100; one labeler; no inter-annotator estimate.
- Labels are a stratified, score-aware sample; every metric and the isotonic badge mapping is conditional on those selection strata, not population prevalence.
- Bootstrap intervals quantify resampling uncertainty only, not selection bias.
- Learned weights were unstable across bootstrap resamples; do not treat them as established production weights.
- Nice-to-have coverage was null for 78% of labeled jobs.
- Calibration, fixed-score, and component estimates have wide uncertainty with only 100 labels.

## Phase 3.7 - Required-skill match_pct

Displayed `match_pct` is calibrated IDF-weighted required-skill coverage only. Each required skill's IDF weight is clipped to `[0.5, 3.0]` before coverage is calculated. Semantic fit has score weight 0 but remains stored and available to retrieval; nice-to-have skills are excluded and returned as `bonus_skills_matched`.
The isotonic mapping is fitted to out-of-fold predictions from the existing stratified 100-label sample. No other scoring parameter is fitted on labels. The versioned mapping note is: Rough display scale only; not a calibrated probability.

All TECH jobs are scored. `GET /jobs` applies the configured domain filter by default; pass `domain_filter=false` to disable it.

### Required-skill match_pct metrics (out-of-fold calibration)

Labels: **100**; scored: **89**; null `match_pct`: **11**.

| Metric | Value | n |
|---|---:|---:|
| AUC (label >= 1) | 0.685 | 89 |
| AUC (label == 2) | 0.526 | 89 |
| Spearman | 0.198 | 89 |
| nDCG@10 | 0.394 | 89 |

### Calibration table

| Calibrated match_pct band | Jobs | Mean match_pct | Mean label | % label 2 |
|---|---:|---:|---:|---:|
| 0-20 | 0 | 0.00 | 0.000 | 0.0% |
| 20-40 | 45 | 37.96 | 0.778 | 22.2% |
| 40-60 | 2 | 50.96 | 1.000 | 50.0% |
| 60-80 | 42 | 63.07 | 1.238 | 33.3% |
| 80-100 | 0 | 0.00 | 0.000 | 0.0% |

### Explanation provenance and faithfulness

Seeded sample: **100**; LLM provenance: **15**; template provenance: **85**.
Groq rate-limited the sample; LLM-only rejection and ungrounded-skill faithfulness numbers are **N/A**.

### Limitations

- Single labeler; N=100; stratified sample; no held-out set.
- Semantic fit and nice-to-have showed no signal and are not part of `match_pct`.
- Calibration is a rough display scale conditional on this sample, not a population probability.
- TECH jobs in the current corpus: 3297; null scores remain unavailable rather than being replaced with zero.
