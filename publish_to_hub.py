"""Publish the trained two-tower model and its run record to the Hugging Face Hub.

Hugging Face is the online record while W&B (CoreWeave Forge) is blocked.
Re-run with one command:

    python publish_to_hub.py

It reads HF_TOKEN from the local .env (never printed, never uploaded), creates
the public model repo if needed, builds the model card (README.md, in memory
only) from the committed result CSVs, and uploads in one Hub commit:

    runs/        TensorBoard event files (shown under the Hub's "Metrics" tab)
    models/      two_tower.pt, member_vectors.csv, title_vectors.csv
    results/     metrics CSVs, console output, training curve plot
    README.md    model card

Files on the Hub that are no longer present locally in those folders are deleted,
so the repo mirrors the local run. Nothing is retrained.
"""

import argparse
import csv
import os
import sys
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from dotenv import load_dotenv
from huggingface_hub import CommitOperationAdd, CommitOperationDelete, HfApi

ROOT = Path(__file__).resolve().parent
REPO_ID = "NazariAI/netflix-two-tower"
GITHUB_URL = "https://github.com/Saifullah-12art/netflix-cleaning"
UPLOAD_GLOBS = [
    "runs/*/events.out.tfevents.*",
    "models/two_tower.pt",
    "models/member_vectors.csv",
    "models/title_vectors.csv",
    "results/*",
]
MIRRORED_DIRS = ("runs/", "models/", "results/")


def read_csv(name):
    with open(ROOT / "results" / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def model_card(url):
    final = {r["recommender"]: r for r in read_csv("final_comparison.csv")}
    ci = {r["recommender"]: r for r in read_csv("bootstrap_recall_ci.csv")}
    tt, pop = final["two_tower"], final["popular_top10"]
    diff = next(v for k, v in ci.items() if k.startswith("difference"))
    runs = sorted(p.parent.name for p in (ROOT / "runs").glob("*/events.out.tfevents.*"))

    def f3(x):
        return f"{float(x):.3f}"

    def ci_row(label, r, sign=""):
        return (f"| {label} | {sign}{f3(r['point_estimate'])} | "
                f"{sign}{f3(r['ci95_low'])} to {sign}{f3(r['ci95_high'])} |")

    return f"""---
library_name: pytorch
tags:
  - recommender-system
  - two-tower
  - retrieval
  - tensorboard
---

# Netflix two-tower recommender

A two-tower retrieval model trained on a Netflix-style viewing-events dataset
(17 Aug to 9 Nov 2026) and scored once on a holdout week (10 to 16 Nov 2026).

**Code, data cleaning notes and full write-up:** [{GITHUB_URL}]({GITHUB_URL})
(see `NOTES.md`, section 7).

This repo is the online run record while W&B is unavailable. Training curves
are under the **Metrics** tab ([open it]({url}/tensorboard); TensorBoard run: {", ".join(f"`{r}`" for r in runs)}).

## Holdout result (10 to 16 Nov 2026)

Each recommender gives 10 titles per member, leaving out titles the member
watched in training. Scored only on holdout titles the member hadn't watched
before: {tt['members_scored']} members, {tt['views_scored']} views.

| Recommender | Recall@10 | NDCG@10 | HitRate@10 | Members scored | Views scored |
|---|---|---|---|---|---|
| Two-tower (best epoch {tt['best_epoch']}) | **{f3(tt['recall@10'])}** | **{f3(tt['ndcg@10'])}** | **{f3(tt['hitrate@10'])}** | {tt['members_scored']} | {tt['views_scored']} |
| Popular top 10 | {f3(pop['recall@10'])} | {f3(pop['ndcg@10'])} | {f3(pop['hitrate@10'])} | {pop['members_scored']} | {pop['views_scored']} |

Paired bootstrap over scored members ({ci['two_tower']['n_boot']} resamples, seed {ci['two_tower']['seed']}), Recall@10:

| Recall@10 | Point estimate | 95% CI |
|---|---|---|
{ci_row("Two-tower", ci["two_tower"])}
{ci_row("Popular top 10", ci["popular_top10"])}
{ci_row("Difference", diff, "+")}

## Settings

| Setting | Value |
|---|---|
| Cutoff | 2026-11-10 (train 17 Aug to 9 Nov; holdout 10 to 16 Nov) |
| Validation | 3 to 9 Nov, inside the training period; used only to choose the epoch |
| Label | every view is a positive (repeat views count again) |
| User tower | member_id (32) + profile_type, country (8 each) → MLP 48 → 128 → 64 |
| Item tower | title_id (32) + title_type, primary/secondary genre, maturity rating (8 each) → MLP 64 → 128 → 64 |
| Output | 64-d per tower, L2-normalised; score = dot product |
| Loss | softmax over in-batch negatives (duplicates masked), temperature 0.1 |
| Optimiser | Adam, lr 1e-3, batch 256, no weight decay, no dropout |
| Epochs | cap 60, early stopping patience 3 on validation Recall@10; best epoch {tt['best_epoch']} |
| Final model | retrained from scratch on all training data for {tt['best_epoch']} epochs |
| Seed | 42 (torch, numpy, random; deterministic, single-threaded) |

## Files

| Path | What it holds |
|---|---|
| `models/two_tower.pt` | PyTorch checkpoint: `state_dict`, `config`, `mappings` |
| `models/member_vectors.csv` | member tower outputs: `member_id`, `v0`..`v63` |
| `models/title_vectors.csv` | title tower outputs: `title_id`, `title_name`, `v0`..`v63` |
| `results/` | per-epoch metrics, holdout comparison, bootstrap CIs, console output, curve plot |
| `runs/` | TensorBoard event files |

Load with `load_model.py` from the GitHub repo:

```python
from load_model import load
model, fs, config = load()  # reads models/two_tower.pt
```

A member's top 10: dot their vector with every title vector, drop titles they
already watched, take the 10 highest scores.

## Limitations

Only {tt['members_scored']} members are scored on one holdout week, so the
size of the lead over popular top 10 is uncertain (see the CI above). The
bootstrap covers member sampling only, not a different week or seed.
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo-id", default=REPO_ID)
    ap.add_argument("--private", action="store_true", help="create the repo private")
    args = ap.parse_args()

    load_dotenv(ROOT / ".env")
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        sys.exit("HF_TOKEN is empty: put a Hugging Face write token in .env (see .env.example).")

    for p in ["models/two_tower.pt", "models/member_vectors.csv", "models/title_vectors.csv",
              "results/final_comparison.csv", "results/bootstrap_recall_ci.csv"]:
        if not (ROOT / p).is_file():
            sys.exit(f"Missing {p}: run train_two_tower.py and bootstrap_holdout.py first.")
    if not list((ROOT / "runs").glob("*/events.out.tfevents.*")):
        sys.exit("No TensorBoard event files under runs/.")

    local = sorted({p.relative_to(ROOT).as_posix(): p
                    for g in UPLOAD_GLOBS for p in ROOT.glob(g) if p.is_file()}.items())

    api = HfApi(token=token)
    url = api.create_repo(args.repo_id, repo_type="model", private=args.private, exist_ok=True)
    remote = api.list_repo_files(args.repo_id)
    keep = {name for name, _ in local}
    ops = [CommitOperationAdd(path_in_repo=name, path_or_fileobj=str(path)) for name, path in local]
    # The model card is built in memory, so the GitHub repo gets no README side effect.
    ops.append(CommitOperationAdd(path_in_repo="README.md",
                                  path_or_fileobj=model_card(url).encode("utf-8")))
    ops += [CommitOperationDelete(path_in_repo=f) for f in remote
            if f.startswith(MIRRORED_DIRS) and f not in keep]
    commit = api.create_commit(
        repo_id=args.repo_id,
        operations=ops,
        commit_message="Publish two-tower model, TensorBoard run and results",
    )
    print(f"Uploaded {len(local)} files + README.md")
    print(f"Repo:   {url}")
    print(f"Commit: {commit.commit_url}")
    print(f"Metrics tab: {url}/tensorboard")


if __name__ == "__main__":
    main()
