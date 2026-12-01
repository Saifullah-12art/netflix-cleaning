# Netflix viewing events: cleaning notes

## 1. Goal

Clean the Aug–Nov 2026 viewing events, match them to the catalog, and hold out the
final week (10–16 Nov) so the taste model is scored on data it never saw.

Re-run with:

```
python clean_events.py "data/raw/Netflix viewing events export, 17 Aug to 16 Nov 2026.csv" "data/raw/Netflix title catalog, November 2026.csv" data/clean
```

## 2. Prompt used for the cleaning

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

Re-run with `python train_two_tower.py` (needs `pip install -r requirements.txt`).
Output of the committed run: `results/run_output.txt`. Rerunning gives identical
CSVs (checked twice).

### Setup

- **Label:** every view in `train.csv` is a positive. Repeat views of the same
  title count again. `completed` is not used, not even as a feature.
- **Splits:** inner-train = 17 Aug to 2 Nov (4,091 views), validation = 3 to 9 Nov
  (370 views). `holdout.csv` is only read after the final model is trained. Before
  it is scored, an assert checks that none of its 359 event_ids is in inner-train,
  validation or train (0 overlap).
- **User tower:** member_id embedding (32) + profile_type and country embeddings
  (8 each), then MLP 48 → 64 → 32.
- **Item tower:** title_id embedding (32) + title_type, primary_genre,
  secondary_genre (blank → "none") and maturity_rating embeddings (8 each), then
  MLP 64 → 64 → 32.
- **Score:** dot product of the two 32-d outputs, L2-normalised and divided by a
  temperature of 0.1.
- **Loss: softmax over in-batch negatives.** Each view's title is the positive,
  and the other titles in the batch of 256 are the negatives. If the same title
  appears twice in a batch, that copy is masked so it isn't counted as a negative.
- Adam, lr 5e-3, weight decay 1e-5, dropout 0.1, seed 42, deterministic torch ops.
- **profile_type and country are not stable per member:** 589 of 599 members
  have more than one country in train, and 164 have more than one profile_type.
  The user tower uses each member's most frequent value in the training window
  (ties: alphabetical). See open question 4.
- Vocabularies and member features are fitted on that phase's training data only.
  Members not seen in it get an "unknown" index.

### Best epoch and why it stopped

Validation Recall@10 peaked at **epoch 9 (0.392, NDCG@10 0.177)**. Epochs 10, 11
and 12 didn't beat it (0.372, 0.391, 0.378), so training **stopped early after
epoch 12** (patience 3, limit 20). NDCG@10 was still rising slightly at epoch 11,
but the stopping rule uses Recall@10 only. For context, popular top 10 built from
inner-train scored 0.184 Recall@10 on validation. The final model was retrained
from scratch on all of `train.csv` for 9 epochs.

### Final result: holdout week, 10 to 16 Nov 2026

Both recommenders follow the same rules. Each gives 10 titles per member and
leaves out titles that member watched in `train.csv`. They are scored only on
holdout titles the member hadn't watched before. 281 members had holdout views
(359 views). **215 members and 254 views were scored** (251 distinct
member-title pairs). **Why 215 of 281:** the other 66 members' holdout views
were all titles they had already watched in `train.csv`, so they had nothing new
to recommend or score (281 − 215 = 66; 105 of the 359 holdout views are rewatches).

| Recommender | Recall@10 | NDCG@10 | HitRate@10 |
|---|---|---|---|
| Two-tower | **0.366** | **0.178** | **0.405** |
| Popular top 10 (distinct members, train.csv) | 0.230 | 0.137 | 0.260 |

**The two-tower model beats popular top 10 on the holdout week (Recall@10 0.366
vs 0.230), but with only 215 members scored the gap is noisy.** The bootstrap
interval for the difference (below) is wide but stays above zero. The model did
better for 77 members, worse for 46, and tied for 92.

### Bootstrap confidence intervals (Recall@10, holdout)

Re-run with `python bootstrap_holdout.py`. It needs `models/two_tower.pt`, so run
`train_two_tower.py` first. The script loads the final model and rebuilds both
top-10 lists with the same scoring rules. It checks that the point estimates
match `results/final_comparison.csv`. Then it resamples the 215 scored holdout
members with replacement **1,000 times (seed 42)**. Each resample uses the same
members for both recommenders, so the interval for the difference is paired. The
intervals are the 2.5th and 97.5th percentiles. Nothing is trained or tuned.
Output: `results/bootstrap_recall_ci.csv` and `results/bootstrap_output.txt`.

| Recall@10 | Point estimate | 95% CI |
|---|---|---|
| Two-tower | 0.366 | 0.305 to 0.430 |
| Popular top 10 | 0.230 | 0.179 to 0.286 |
| Difference (two-tower minus popular) | +0.136 | +0.037 to +0.234 |

The difference interval doesn't include zero. The model beat the baseline in 996
of the 1,000 resamples. So the model's lead holds up under resampling members.
The size of the lead is uncertain, anywhere from about 4 to 23 points of Recall@10.
This only covers member-sampling noise. It doesn't cover a different week, or a
different training seed.

### Experiment tracking

- **TensorBoard is the main tracker.** It needs no key or account. Every run
  writes its per-epoch curves to `runs/` (see "Training curves" below).
- **W&B runs offline as a backup**, because my W&B accounts are disabled.
  Settings come from a local `.env`, copied from the committed `.env.example`. The
  real `.env` is gitignored and never committed. If `WANDB_API_KEY` is empty,
  `train_two_tower.py` forces `WANDB_MODE=offline`, so a run never asks for a key.
- **To switch W&B online later:** put the key in `.env` (`WANDB_API_KEY=...`) and
  set `WANDB_MODE=online`. Then upload the earlier offline runs with
  `wandb sync wandb/offline-run-*`. Values already set in the shell take priority
  over `.env`.

### Weights & Biases

W&B accounts are disabled, so the run was logged **offline**
(`wandb.init(project="zero-netflix-two-tower", mode="offline")`). The config holds
every setting. Logged: per-epoch train loss, validation Recall@10, NDCG@10 and HitRate@10,
retrain loss, and final holdout metrics for the model and the baseline. The run
is in `wandb/` (gitignored). Upload it later with:

```
wandb sync wandb/offline-run-*
```

### Training curves (TensorBoard)

W&B accounts were disabled, so the offline W&B run above can't be viewed online
until it is synced. TensorBoard was used instead, so the curves can be seen without
a W&B account. `train_two_tower.py` writes per-epoch train loss and validation
Recall@10, NDCG@10 and HitRate@10 to `runs/`, one folder per run. The event files
of the committed run are in the repo (`runs/two_tower_hvuunmez/`, 4 KB).
`python export_training_curves.py` exports every scalar in them to
`results/training_curves.csv` and plots `results/training_curves.png`.

![Training curves](results/training_curves.png)

Green dotted line: best epoch (9, validation Recall@10 0.392). Red dashed line:
early stop after epoch 12. The orange dashed loss curve is the final retrain on all
of `train.csv` for 9 epochs. That retrain has no validation metrics, because
validation is inside its training data.

To open TensorBoard locally: `pip install tensorboard`, then run
`tensorboard --logdir runs` from the repo root.

Model weights are saved to `models/two_tower.pt` (gitignored). Results are in
`results/epoch_metrics.csv` and `results/final_comparison.csv`.
