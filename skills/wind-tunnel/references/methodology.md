# Wind Tunnel Methodology & Primary-Source Calibration

Empirical design rules extracted from primary social-simulation research, open-source X ranking code (`xai-org/x-algorithm` and `twitter/the-algorithm`), and live X post calibration benchmarks.

## 1. Silicon Sampling & Anti-Sycophancy Architecture

Naive LLM critique panels fail as distribution predictors for three documented reasons:

1. **RLHF Sycophancy & Social Desirability Bias** (`arXiv:2512.22725`, `arXiv:2602.01002`, `arXiv:2604.10585`): Post-trained models act like helpful editors rather than distracted feed scrollers, inflating approval and degrading probability calibration.
2. **Mode & Variance Collapse** (Bisbee et al. 2024; `arXiv:2607.18310`; `arXiv:2607.28550`): Demographic-tag prompting recovers rough group means while collapsing variance and even flipping regression coefficient signs relative to human ground truth.
3. **Mutually-Exclusive Action Collapse**: Forcing one discrete enum choice across all outcomes suppresses secondary behaviors (for example, collapsing `repost_rate` toward `0%` whenever `bookmark` dominates).

### Applied Mitigations in `wind_tunnel.py`

- **Rich First-Person Persona Grounding** (Park et al., `arXiv:2411.10109`; Argyle et al., `arXiv:2209.06899`): Every simulated reader carries a role, feed context, self-reported browsing habits, explicit attention budget, pet peeves, and conversion bar rather than bare demographic labels.
- **Strict No-Lookahead 3-Second Fold Gate**: Every evaluation splits the draft into the above-the-fold preview (first ~240 characters / 3 lines) and the remaining body. If the persona chooses `scroll_past` on the fold, post-read actions (`p_bookmark`, `p_repost`, `p_share_copy_link`, `p_follow`) are deterministically clamped near zero and `dwell_secs <= 3.0`.
- **Independent Multi-Head Action Propensities**: Mirrors X's Phoenix model (`xai-value-model/phoenix_scores.rs`) by scoring `p_bookmark`, `p_like`, `p_repost`, `p_reply`, `p_quote_debate`, `p_quote_dunk`, `p_share_copy_link`, `p_follow`, `p_negative`, and `dwell_secs` independently rather than forcing one mutually-exclusive bucket.
- **Stratified Sampling + Calibrated Feed Priors**: Panels stratify across 10 archetypes (from `casual_2sec_scroller` and `silent_domain_practitioner` to `ml_eval_skeptic` and `anti_hype_reply_guy`) so rare high-leverage critics are sampled accurately while aggregate Distribution Scores apply realistic feed mixture priors.
- **Dual-Path Virality Realism**: Explicitly separates **save-intent utility** (`p_bookmark`, `p_share_copy_link`) from **broad curiosity / debate amplification** (`p_quote_debate`, `p_reply`) and **true negative friction** (`p_negative`: mute, block, not interested).

## 2. X Phoenix / Heavy-Ranker Distribution Score

Directly grounded in `xai-org/x-algorithm` (`home-mixer/params/param.rs`, `xai-value-model/scoring.rs`, `home-mixer/scorers/vm_ranker_engagement_labels.rs`) and `twitter/the-algorithm` (`OONTweetScalingScorer.scala`):

$$\text{Distribution Score} = \text{SkipGate}(\bar{P}_{\text{stop}}) \cdot \left( \sum_{a \in \text{Actions}} w_a \bar{P}_a + w_{\text{struct}} \right)$$

Key production behaviors modeled:

- **Weights Multiply Probabilities, Not Raw Counts** (`xai-value-model/scoring.rs`): Rare high-signal events (`share_via_copy_link`, `follow`, `bookmark`, `reply`, `quote_debate`) carry much larger multipliers than low-friction likes (`favorite = 0.708`), while negative signals (`not_interested = -55.72`, `mute = -58.8`, `report = -234.0`) apply strong suppression when non-trivial.
- **Engagement-Bait Ineligibility Flags** (`vm_ranker_engagement_labels.rs`): Deterministic detection of `PROMOTES_REPLIES` (*"reply with..."*), `PROMOTES_SHARES` (*"RT to win"*), and `PROMOTES_CLICKS` (*"bookmark this"*) suppresses those respective heads before scoring.
- **Multiplicative Fold & Dwell Gate** (`scoring.rs`): A weak 3-second hook (`stop_rate`) scales down downstream positive engagement via `(0.15 + 0.85 * stop_rate) ** skip_exp`, while reading duration enters via `log1p(dwell_secs)`.
- **Out-of-Network (OON) Sensitivity**: Reports both raw Distribution Score and `oon_multiplier` (`0.75`) adjusted reach score.

## 3. Staged Hill-Climb Protocol & Default Thresholds

- **Staged Optimization (`hillclimb`)**: Optimizes sequentially (`Title -> Opening Hook -> Full Body` for articles, `Lead -> Thread` for `---` threads) with deterministic slice-and-stitch locking so body tables never subsidize weak 3-second fold hooks, paired matched-panel round A/B at calibrated low judge temperature (`0.2`), repeatable `--gate-cmd` deterministic checks with corrective retries, claim-level red-team auditing (`--red-team`), anti-Goodhart template hygiene (`--max-goodhart 0`), and fresh unseen-seed held-out validation (`--holdout-panel-size 40`) to detect panel Goodharting.
- **Format-Calibrated Default Targets**: Anchored above the `Mid` (`2.5K–45K` impressions) cohort ceiling (`raw` max `18.34`) and aligned with top-decile `Viral` (`100K–2.13M` views) posts (`stop` mean `89.9%` / med `100%`, `dunk` med `2.6%`, `neg` med `3.3%`, top `raw` `16.8–21.4`, top `p_bm` `50%–72%`, top `copy_link` `27%–43%`):
  - `post` & `article`: `min_raw >= 19.5`, `min_stop >= 0.90`, `min_bm >= 0.65`, `min_copy_link >= 0.35`, `max_dunk <= 0.03`, `max_neg <= 0.03`, `max_vuln = 0`, `max_goodhart = 0`
  - `thread`: `min_raw >= 20.5`, `min_stop >= 0.90`, `min_bm >= 0.70`, `min_copy_link >= 0.38`, `max_dunk <= 0.03`, `max_neg <= 0.03`, `max_vuln = 0`, `max_goodhart = 0`
- **Local Audience Profile Calibration (`calibrate.py`)**: Accepts any user-supplied CSV, JSONL, or JSON post history (`text`, `views`/`impressions`, `bookmarks`, `likes`, `replies`, `reposts`), requires `N >= 5` non-zero impression posts (`60/40` stratified train/holdout split when `N >= 10`), fits L2-regularized weights + macro-cohort multipliers on Train only, and exports a standalone `--profile-out` JSON without mutating the skill directory.


## 4. Empirical Calibration Benchmark (60/40 Stratified Split, N=45 Public X Posts)

Evaluated across 45 real technical/AI root X posts spanning `106` to `2.13M` views inside the `400..55K` follower builder band (27 Train / 18 Held-Out Validation, zero author/follower leakage to the simulator; cohort medians: Low `<2.5K` `raw=0.10`/`stop=11.4%`, Mid `2.5K–45K` `raw=1.03`/`stop=29.5%`, Viral `100K–2.13M` `raw=14.69`/`stop=100%`):

| Arm / Split | Train $\rho$ (`log_views`) | Holdout $\rho$ (`log_views`) | Holdout $\rho$ (`log_bookmarks`) | Holdout Top-25% Recall |
| :--- | ---: | ---: | ---: | ---: |
| **Before (Uncalibrated Baseline)** | `-0.393` (`p=0.033`) | `+0.585` (`p=0.004`) | `+0.438` | `0.75` (`0.14` Train) |
| **V2 Prior (`xai` defaults, unfitted)** | `+0.457` (`p=0.010`) | `+0.684` (`p=0.0002`) | `+0.593` | `0.75` (`0.43` Train) |
| **After (Calibrated Wind Tunnel)** | **`+0.588` (`p=0.0003`)** | **`+0.831` (`p<0.0001`)** | **`+0.708`** | **`0.75` (`0.57` Train)** |

Individual simulated heads on Held-Out Validation (`N=18`): `p_share_copy_link` (`rho=+0.851`), `stop_rate` (`rho=+0.849`), `p_like` (`rho=+0.829`), `p_repost` (`rho=+0.825`), `p_reply` (`rho=+0.822`), `p_bookmark` (`rho=+0.781`), `p_negative` (`rho=-0.657`).

## 5. Follower-Conversion & Proof-Artifact Lens (`conversion_efficiency` & `proof_density`)

Raw impressions alone conflate high-intent builder conversion with hollow drive-by reach (empirical X creator benchmark from `@April_Wangtong`: `300K` impressions yielding `10` followers = `0.033/1K`, vs. `83K` impressions yielding `562` followers = `6.77/1K`, a `203.1x` conversion-efficiency gap).

- **Deterministic Proof-Artifact Scoring (`extract_proof_signals`):** Scores verifiable concrete receipts without API calls across four orthogonal dimensions (`proof_density` in `[0, 1]`): specific quantitative measurements/ratios/costs/deltas (`specific_numbers`), repositories/code/CLI commands/tables (`code_or_repo`), attached visual media/playable demos/videos/screenshots (`demo_or_media`), and benchmark/ablation/holdout/parity rigor (`benchmark_rigor`). Long commentary without concrete receipts is diluted, while unbacked hot-takes, prediction hype, and explicit CTA bait raise `impression_bait_risk`.
- **Conversion Signal & Efficiency (`compute_conversion_efficiency`):** Pairs `proof_density` and `impression_bait_risk` with high-intent conversion proxies (`bookmark_to_impression`, `p_follow`, `p_share_copy_link`, gated by `stop_rate` and penalized for shallow like/debate buzz and negative friction) into `conversion_signal` and `conversion_efficiency` (`[0, 1]`), plus `estimated_follows_per_1k`.
- **Empirical Calibration Cohort Diagnostics (`summarize_conversion_diagnostics`):** When calibrating against historical CSV/JSONL exports (`views`, `bookmarks`, `likes`, optional `followers`), reports `bookmark_to_impression`, `bookmark_to_like`, `follows_per_1k_impressions`, and median-split `high_proof_vs_low_proof` conversion lift without perturbing `libwindsim.so` C99/NEON ranker parity.
