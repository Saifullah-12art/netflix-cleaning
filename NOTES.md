# Netflix viewing events: cleaning notes

## 1. Goal

Clean the Aug–Nov 2026 viewing events, match them to the catalog, and hold out the
final week (10–16 Nov) so the taste model is scored on data it never saw.

Re-run with:

```
python clean_events.py "data/raw/Netflix viewing events export, 17 Aug to 16 Nov 2026.csv" "data/raw/Netflix title catalog, November 2026.csv" data/clean
```

## 2. Prompts

To reproduce: run clean_events.py, then train_two_tower.py, then load_model.py.

2.2–2.4 are quoted word for word from the session.

### 2.1 Cleaning prompt

```
Clean the Netflix viewing events export and split it for a recommendation model.
Start by running `git init` and commit as you go, so the history shows each step.

INPUTS
- data/raw/Netflix viewing events export, 17 Aug to 16 Nov 2026.csv
  (5,000 rows: event_id, member_id, title_id, event_datetime, watch_seconds,
  completed, device_type, country, profile_type)
- data/raw/Netflix title catalog, November 2026.csv (300 titles, TT-0001 to TT-0300)

Read every column as text so blanks stay blanks, and trim whitespace. Stop with
an error if event_id or catalog title_id has duplicates.

CLEANING RULES (apply in this order, one rule per problem)
1. title_id not in the catalog (TT-0347, TT-0412, TT-0588): DROP the row. Save
   dropped rows to removed_events.csv with a removal_reason column. Don't guess
   what the ID was meant to be.
2. watch_seconds blank: keep the row, leave the value empty, and add
   watch_seconds_issue = "blank".
3. watch_seconds over 3,600: keep the row, set the value to empty,
   watch_seconds_issue = "implausible_over_1h". No real value is between 3,600
   and 31,300. Don't fill in averages.
4. completed: convert to true/false. DON'T recalculate it from watch time vs
   runtime (watch_seconds never goes over an hour, even on 2-hour films). Keep the
   reported value and add completed_suspect = true where completed is true AND
   watch_seconds is under 120 or empty.
5. device_type and country blank: fill with "unknown". Don't guess from the
   member's other events.

JOIN
Left-join the catalog on title_id only, never title_name (two pairs of titles share
a name). Bring in title_name, title_type, primary_genre, secondary_genre,
release_date, maturity_rating, runtime_minutes. Every kept row must match.
Add these flags and don't drop the rows:
- pre_release_view: event_datetime is before release_date
- runtime_missing: the title has no runtime_minutes
- kids_profile_mature_title: profile_type is kids and the rating is R or TV-MA

SPLIT
Cutoff = 2026-11-10. Add a split column: "train" if event_datetime < 2026-11-10,
otherwise "holdout". Use exactly those two values, because later stages expect
"holdout". Do all cleaning before the split.

OUTPUTS (folder data/clean/)
events_clean.csv, train.csv, holdout.csv, removed_events.csv, cleaning_log.csv
(one row per rule: action and rows affected). Save the work as a re-runnable
script: clean_events.py <events> <catalog> <out_dir>. Save the run output to
run_output.txt.

CHECKS. Print each one and stop if any fails:
- kept + removed = 5,000; no event_id in both; 4,820 kept, 180 removed
- train = 4,461 rows, 2026-08-17 to 2026-11-09
- holdout = 359 rows, 2026-11-10 to 2026-11-16
- the latest train date is before the earliest holdout date
- split values are exactly "train" and "holdout"
- every holdout member and title also appears in train
- no watch_seconds over 3,600; no blank device_type or country left
Then show me the cleaning log and five example event_ids per rule.
```

### 2.2 Training prompt

```
Train the taste model: a two-tower recommender in PyTorch.

INPUTS
- data/clean/train.csv (17 Aug to 9 Nov 2026) and data/clean/holdout.csv
  (10 to 16 Nov 2026), from the cleaning stage.
- Title features: data/raw/Netflix title catalog, November 2026.csv. Join on
  title_id only (two pairs of titles share a name).

CUTOFF AND SPLITS (no leakage)
- Cutoff 2026-11-10: the model learns only from train.csv.
- Validation = 3 to 9 Nov, taken from train.csv; inner-train = before 3 Nov.
- holdout.csv is read once, at the end, for the final score. Never use it for
  training, early stopping or tuning. Assert that no holdout event_id appears
  in training or validation data, and stop if it does.

LABEL
- A positive is any view (member watched title). Don't use `completed` as the
  label; NOTES.md explains why it's unreliable.

MODEL
- User tower: member_id embedding + profile_type + country.
- Item tower: title_id embedding + title_type, primary_genre, secondary_genre,
  maturity_rating (blank secondary_genre becomes its own "none" value).
- Both towers output 64-dimension vectors, L2-normalised. Score = dot product.
- Loss: softmax over in-batch negatives. Adam, lr 1e-3, batch 256. Seed 42
  for torch, numpy and random.

EPOCHS
- Up to 20. After each epoch, log validation Recall@10, NDCG@10 and HitRate@10.
  Stop when validation Recall@10 hasn't improved for 3 epochs in a row. Keep
  the best epoch.
- Retrain on all of train.csv for that best number of epochs, then score on
  the holdout.

BASELINE
- Popular top 10 from train.csv only, ranked by number of distinct members who
  watched each title.

SCORING (same rules for both)
- For each holdout member, recommend 10 titles, leaving out titles they already
  watched in train.csv. Score against the holdout titles they hadn't watched
  before. Report Recall@10, NDCG@10, HitRate@10, members scored and views scored.

TRACKING
- TensorBoard is the main tracker (runs/): per-epoch loss and the three
  validation metrics.
- W&B also logs: load .env with python-dotenv; if WANDB_API_KEY is empty, run
  wandb in offline mode. Never ask for a key or commit .env.
- Log all choices above (cutoff, dims, epochs cap, patience, lr, batch, seed)
  as config in both.

OUTPUTS
- train_two_tower.py, runnable with one command.
- results/epoch_metrics.csv, results/final_comparison.csv,
  results/training_curves.png.
- Update the Training section of NOTES.md: the settings above, best epoch and
  where it stopped, the model vs baseline table, and one honest line on
  whether the model wins.
- Run it twice and confirm the CSVs are identical. Commit in clear steps,
  push to origin main, and show me git log --oneline -1.
```

What it changed: the existing script was brought to this spec (64-d towers,
Adam lr 1e-3 with no weight decay or dropout, catalog features joined on
title_id, explicit leakage stop). Best epoch 18, but the 20-epoch cap ended
training, not early stopping.

### 2.3 Follow-up: epoch cap raised to 60

```
The best epoch was 18 of 20, so the cap stopped training, not early stopping.
Raise the epoch cap to 60 and keep everything else the same (patience 3 on
validation Recall@10, lr 1e-3, 64 dims, temperature 0.1, seed 42). Decide only
on validation (3-9 Nov). Don't look at the holdout to choose.
Then retrain on all of train.csv for the best epoch count, score the holdout
once, and re-run bootstrap_holdout.py.
In NOTES.md, say the first run hit the 20-epoch cap at best epoch 18, so the
cap was raised to 60, and give the epoch where early stopping triggered. Also
note that weight decay and dropout were removed, so early stopping is the
only guard against overfitting.
Run it twice to confirm identical CSVs, commit, push, show git log --oneline -1.
```

What it changed: only the epoch cap (20 → 60). Early stopping triggered after
epoch 21 with best epoch still 18, so the retrain, holdout scores and bootstrap
intervals stayed the same.

### 2.4 Follow-up: saved model and vectors

```
The stage needs the saved model and vectors in the repo. Right now the weights
are gitignored. Please:
1. Save the final model (the one retrained on all of train.csv for 18 epochs)
   to models/two_tower.pt (state_dict plus a config dict: 64 dims,
   temperature 0.1, seed 42, best epoch 18, cutoff 2026-11-10, and the
   member_id/title_id index mappings).
2. Export the vectors from that model:
   - models/member_vectors.csv: member_id + 64 columns (v0..v63)
   - models/title_vectors.csv: title_id + title_name + 64 columns
   Both L2-normalised, exactly what the recommender uses for the dot product.
3. Remove the model files from .gitignore and mark *.pt as binary in
   .gitattributes. Keep .env ignored.
4. Add load_model.py: loads models/two_tower.pt, recomputes the holdout
   Recall@10 and checks it matches results/final_comparison.csv (0.358).
   Also check that the dot product of the exported vectors gives the same
   top 10 for 5 sample members.
5. Add a "Saved model" part to NOTES.md: file names, sizes, what each holds,
   and how to load them.
Commit, push, and show me git log --oneline -1 and the file sizes.
```

What it changed: the original training prompt didn't ask for the saved model
(the weights were gitignored), so this follow-up added `models/two_tower.pt`,
`models/member_vectors.csv`, `models/title_vectors.csv` and `load_model.py`.

## 3. What was checked

From `data/clean/run_output.txt`. All passed. Outputs are written only if every
check passes.

| Check | Result |
|---|---|
| No duplicate event_id or catalog title_id | PASS |
| kept + removed = 5,000 | PASS: 4,820 + 180 = 5,000 |
| No event_id in both kept and removed | PASS: 0 overlapping |
| 4,820 kept, 180 removed | PASS |
| train = 4,461 rows, 2026-08-17 to 2026-11-09 | PASS |
| holdout = 359 rows, 2026-11-10 to 2026-11-16 | PASS |
| Latest train date is before earliest holdout date | PASS: 2026-11-09 < 2026-11-10 |
| Split values are exactly "train" and "holdout" | PASS |
| Every holdout member appears in train | PASS: 0 holdout-only members |
| Every holdout title appears in train | PASS: 0 holdout-only titles |
| No watch_seconds over 3,600 | PASS: 0 rows |
| No blank device_type or country left | PASS: 0 rows |

## 4. What was changed

From `data/clean/cleaning_log.csv`:

| Rule | Action | Rows affected | Example |
|---|---|---|---|
| 1 | title_id not in catalog (TT-0347, TT-0412, TT-0588): dropped, saved to removed_events.csv | 180 | EV-000002 |
| 2 | watch_seconds blank: kept, left empty, `watch_seconds_issue = "blank"` | 69 | EV-000030 |
| 3 | watch_seconds over 3,600: kept, set to empty, `watch_seconds_issue = "implausible_over_1h"` | 46 | EV-000045 |
| 4 | completed converted to true/false (as reported); `completed_suspect = true` if true and watch_seconds < 120 or empty | 39 flagged | EV-000067 |
| 5 | Blank device_type (132) or country (47) filled with "unknown" | 177 | EV-000037 |

Flags added after the join (rows kept): `pre_release_view` 27, `runtime_missing` 104,
`kids_profile_mature_title` 46.

## 5. Decisions and why

- **completed kept as reported, only flagged.** watch_seconds never goes over an
  hour (max 3,598 s), while films run 84–134 min. Recalculating completion from
  watch time vs runtime would mean no film could ever count as complete.
- **The 27 pre-release views were kept.** They are on three titles: TT-0163 (10),
  TT-0195 (6) and TT-0258 (11). Viewing doesn't start or jump at the catalog
  release date. These titles are watched at a similar or higher daily rate before
  it, from as early as 20 Aug. So the catalog date looks wrong, not the events.
- **Cutoff is 2026-11-10.** It holds out the last 7 full days (10–16 Nov). Every
  holdout member and title also appears in train. The holdout is 359 of 4,820
  events (~7%).

## 6. Open questions for Daniel

1. What are TT-0347, TT-0412 and TT-0588? Together they account for the 180
   dropped events.
2. Is watch_seconds capped at an hour, or is it one session rather than the
   total watch time?
3. What are the correct release dates for TT-0163 (catalog: 2026-10-09),
   TT-0195 (2026-10-30) and TT-0258 (2026-10-30)?
4. Is country the member's home country or where the viewing happened?

## 7. Training

### Training prompts

The prompts used for training are quoted in section 2.2-2.4.

Re-run with `python train_two_tower.py` (needs `pip install -r requirements.txt`).
One command trains, selects the epoch, retrains, scores the holdout and writes
`results/epoch_metrics.csv`, `results/final_comparison.csv` and
`results/training_curves.png`. Console output of the committed run:
`results/run_output.txt`. **Run twice with the 60-epoch cap: both CSVs were
byte-identical**, because seed 42 is set for torch, numpy and random, torch runs
single-threaded with deterministic ops, and batches come from a seeded generator.

### Settings

| Setting | Value |
|---|---|
| Cutoff | 2026-11-10. The model learns only from `train.csv` (17 Aug to 9 Nov) |
| Inner-train / validation | before 3 Nov (4,091 views) / 3 to 9 Nov (370 views), both from `train.csv` |
| Holdout | `holdout.csv` (10 to 16 Nov), read once, before training, for the leakage check only; then used only for the final score |
| Label | every view is a positive (repeat views count again). `completed` is not used |
| User tower | member_id embedding (32) + profile_type and country embeddings (8 each) → MLP 48 → 128 → 64 |
| Item tower | title_id embedding (32) + title_type, primary_genre, secondary_genre (blank → "none"), maturity_rating embeddings (8 each) → MLP 64 → 128 → 64 |
| Item features | raw title catalog, joined on title_id only (checked to match the columns in `train.csv`) |
| Output | 64-d per tower, L2-normalised. Score = dot product |
| Loss | softmax over in-batch negatives. Duplicate titles in a batch are masked, not counted as negatives. Logits divided by 0.1 in the loss only (see below) |
| Optimiser | Adam, lr 1e-3, batch 256. No weight decay, no dropout |
| Seed | 42 (torch, numpy, random) |
| Epochs | up to 60 (raised from 20, see below); stop when validation Recall@10 hasn't improved for 3 epochs; keep the best epoch |
| Final model | retrained from scratch on all of `train.csv` for the best number of epochs |
| Baseline | popular top 10 from `train.csv`, ranked by distinct members who watched each title |

- **Loss temperature (my addition, not in the brief).** With L2-normalised
  vectors the dot product lies in [-1, 1], which is too flat for a softmax over
  256 items to learn from. The loss divides it by 0.1. Ranking is unchanged,
  because it uses the plain dot product.
- **profile_type and country are not stable per member.** 589 of 599 members
  have more than one country in train, 164 more than one profile_type. The user
  tower uses each member's most frequent value in that phase's training data
  (ties: alphabetical). See open question 4.
- Vocabularies and member features are fitted on that phase's training data only.
  The candidate titles are the ones seen in that phase's training data.
- **Leakage check, before any training.** Right after `train.csv` is loaded and
  split, the script reads `holdout.csv` and checks that none of its 359
  event_ids is in inner-train, validation or train. If any is, it stops with an
  error before training, so no model or vector file is written (tested by
  planting one train event_id in a copy of the holdout). Result: 0 overlap. The
  holdout isn't used again until the final model is scored. All data checks use
  explicit errors, not `assert`, so they still run under `python -O`.

### Best epoch and where it stopped

**First run (cap 20):** validation Recall@10 peaked at epoch 18 (0.422). Epochs
19 and 20 were lower, but that is only 2 epochs without improvement, so the
20-epoch cap stopped training, not early stopping.

**So the cap was raised to 60**, with everything else unchanged (patience 3 on
validation Recall@10, lr 1e-3, 64 dims, temperature 0.1, seed 42). The choice
used only validation (3 to 9 Nov); the holdout wasn't looked at to choose.

**Second run (cap 60): early stopping triggered after epoch 21.** The best
epoch is still **18 (validation Recall@10 0.422, NDCG@10 0.200, HitRate@10
0.461)**. Epochs 19, 20 and 21 scored 0.407, 0.379 and 0.406, so 3 epochs
without improvement. Epochs 1 to 20 are identical to the first run (same seed),
so the 18-epoch retrain and the holdout scores below are unchanged.

**Weight decay and dropout were removed** (the brief lists only Adam with
lr 1e-3), so early stopping on validation Recall@10 is the only guard against
overfitting. Training loss keeps falling (3.01 at epoch 18, 2.91 at epoch 21)
while validation Recall@10 levels off and bounces between about 0.38 and 0.42
from epoch 15 on. With 217 validation members, part of that bounce is noise,
so the exact best epoch is not precise.

For context, popular top 10 built from inner-train scored 0.184 Recall@10 on
validation. The final model was retrained from scratch on all of `train.csv`
for 18 epochs.

![Training curves](results/training_curves.png)

Green dotted line: best epoch (18). Red dashed line: early stop after epoch
21. The orange dashed loss curve is the final
retrain on all of `train.csv`. It has no validation metrics, because validation
is inside its training data.

### Final result: holdout week, 10 to 16 Nov 2026

Both recommenders follow the same rules. Each gives 10 titles per member and
leaves out titles that member watched in `train.csv`. They are scored only on
holdout titles the member hadn't watched before. 281 members had holdout views
(359 views). **215 members and 254 views were scored** (251 distinct
member-title pairs). The other 66 members only rewatched titles from
`train.csv`, so they had nothing new to score (105 of the 359 holdout views are
rewatches).

| Recommender | Recall@10 | NDCG@10 | HitRate@10 | Members scored | Views scored |
|---|---|---|---|---|---|
| Two-tower | **0.358** | **0.181** | **0.381** | 215 | 254 |
| Popular top 10 (distinct members, train.csv) | 0.230 | 0.137 | 0.260 | 215 | 254 |

**The two-tower model beats popular top 10 on all three metrics on the holdout
week (Recall@10 0.358 vs 0.230), but only 215 members are scored, so the size
of the lead is uncertain (bootstrap below).**

### Bootstrap confidence intervals (Recall@10, holdout)

Re-run with `python bootstrap_holdout.py`. It loads the committed
`models/two_tower.pt`. It rebuilds both top-10 lists with the same rules,
checks the point estimates match `results/final_comparison.csv`, then resamples
the 215 scored members with replacement **1,000 times (seed 42)**, using the
same members for both recommenders (paired). Nothing is trained or tuned.
Output: `results/bootstrap_recall_ci.csv` and `results/bootstrap_output.txt`.

| Recall@10 | Point estimate | 95% CI |
|---|---|---|
| Two-tower | 0.358 | 0.293 to 0.423 |
| Popular top 10 | 0.230 | 0.179 to 0.286 |
| Difference (two-tower minus popular) | +0.128 | +0.028 to +0.228 |

The model beat the baseline in 991 of the 1,000 resamples. This only covers
member-sampling noise, not a different week or training seed.

### Experiment tracking

Online dashboard: https://huggingface.co/NazariAI/netflix-two-tower

- **Hugging Face is the online record while W&B is blocked** (see W&B status
  below). The public model repo `NazariAI/netflix-two-tower` holds the
  TensorBoard event files from `runs/` (curves under the repo's **Metrics** tab:
  https://huggingface.co/NazariAI/netflix-two-tower/tensorboard),
  `models/two_tower.pt`, both vector CSVs, `results/` and a model card with the
  holdout table, settings and a link back to this GitHub repo. Re-publish with
  `python publish_to_hub.py` (reads `HF_TOKEN` from `.env`; the repo is under the
  token's HF account, NazariAI). It mirrors the local `runs/`, `models/` and
  `results/` and retrains nothing. W&B offline runs are still kept in `wandb/`
  for `wandb sync` later.
- **TensorBoard is the main tracker.** No key or account needed. Each run writes
  the config, per-epoch train loss and validation Recall@10, NDCG@10 and
  HitRate@10 to `runs/two_tower_<run id>/`. The committed run is
  `runs/two_tower_56dsnmes/`. View it with `tensorboard --logdir runs`.
  `python export_training_curves.py` exports the scalars to
  `results/training_curves.csv`.
- **W&B also logs the same config and metrics**, plus holdout metrics, offline.
  Settings come from a local `.env` (copy `.env.example`; the real `.env` is
  gitignored). If `WANDB_API_KEY` is empty, the script forces
  `WANDB_MODE=offline`, so it never asks for a key. To go online later: put the
  key in `.env`, set `WANDB_MODE=online`, and upload earlier runs with
  `wandb sync wandb/offline-run-*`.
- The config logged to both holds every setting above: cutoff, validation start,
  tower dims, epoch cap (60), patience, lr, batch size, seed, loss and temperature.

#### W&B status

- **Accounts are disabled on W&B's side.** W&B is now CoreWeave Forge. Logging
  in shows "Your account has been disabled". Signing up shows "We couldn't
  complete your signup. Please contact Forge Support". Both happen in an
  incognito window with extensions off too.
- **A support ticket is open with Forge.** A HAR file of the failed sign-up was
  sent to them.
- **Until then:** the `.env` key slot is ready (`.env` is gitignored;
  `.env.example` has `WANDB_API_KEY=` and `WANDB_MODE=offline`). Every run is
  logged offline in `wandb/`. TensorBoard (`runs/`) plus `results/` are the
  record of the run, published online to Hugging Face (above).
- **Once access is restored:** put the key in `.env`, set `WANDB_MODE=online`,
  run `wandb sync wandb/offline-run-*` (no retraining needed), and add the
  dashboard link here.

### Saved model

The final model (retrained on all of `train.csv` for 18 epochs) and its vectors
are committed in `models/`. `train_two_tower.py` writes all three files.

| File | Size | What it holds |
|---|---|---|
| `models/two_tower.pt` | 290,590 bytes (284 KB) | PyTorch checkpoint, a dict with `state_dict` (all weights, plus the `item_feats` buffer: each title's feature indices), `config` (every setting, including `embedding_dim` 64, `loss_temperature` 0.1, `seed` 42, `best_epoch` 18, `cutoff` 2026-11-10) and `mappings` (member_id and title_id index lists, where position = embedding row and 0 = unknown; candidate title_ids; profile_type, country and title-feature index lists; each member's profile_type and country) |
| `models/member_vectors.csv` | 505,812 bytes (494 KB) | 599 rows: `member_id`, `v0`..`v63` |
| `models/title_vectors.csv` | 256,733 bytes (251 KB) | 298 rows: `title_id`, `title_name`, `v0`..`v63` |

- The vectors are the user and item tower outputs, L2-normalised, exactly what
  the recommender scores with: score = dot product of a member vector and a
  title vector. Values are written with 9 significant digits, enough to
  round-trip float32.
- 298 titles, not 300: the candidates are the titles watched in `train.csv`.
  Two catalog titles were never watched there.
- To get a member's top 10: dot their vector with every title vector, leave out
  titles they watched in `train.csv`, and take the 10 highest scores.

**Loading the model:**

```python
from load_model import load
model, fs, config = load()          # reads models/two_tower.pt, refits nothing
```

or by hand:

```python
import torch, train_two_tower as T
ckpt = torch.load("models/two_tower.pt", weights_only=True)
fs = T.FeatureSpace.from_mappings(ckpt["mappings"], ckpt["state_dict"]["item_feats"])
model = T.TwoTower(fs, ckpt["config"]); model.load_state_dict(ckpt["state_dict"]); model.eval()
```

**Loading the vectors:** `pd.read_csv("models/title_vectors.csv",
keep_default_na=False)`, so no title name is read as missing.

**Check:** `python load_model.py` loads the checkpoint and checks the config.
It then recomputes holdout Recall@10 (0.358140) and checks that it matches
`results/final_comparison.csv`. It also checks that every exported vector has
unit length, and that the vectors' dot product gives the same top 10 as the
model for 5 sample members (M-10004, M-10114, M-10228, M-10369, M-10484).
All checks pass.
