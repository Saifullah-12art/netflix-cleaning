"""Bootstrap 95% confidence intervals for holdout Recall@10.

Run after train_two_tower.py:  python bootstrap_holdout.py

Loads the final model (models/two_tower.pt), rebuilds the top-10 lists for the
model and the popular-top-10 baseline with exactly the scoring rules of
train_two_tower.py, and resamples the scored holdout members with replacement
N_BOOT times (fixed seed). The SAME resampled members are used for the model and
the baseline in each replicate, so the difference interval is paired.
Percentile intervals (2.5th and 97.5th).

Nothing here trains or tunes anything; the holdout is only scored.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import torch

import train_two_tower as T

N_BOOT = 1000
SEED = 42
RESULTS_DIR = T.RESULTS_DIR


def per_member_recall(recs: dict, relevant: dict, members: list, k: int) -> np.ndarray:
    return np.array([len(set(recs[m][:k]) & relevant[m]) / len(relevant[m]) for m in members])


def main():
    cfg = T.CONFIG
    weights = T.MODELS_DIR / "two_tower.pt"
    if not weights.exists():
        raise SystemExit(f"{weights} not found. Run `python train_two_tower.py` first.")

    train = T.read_events(T.TRAIN_CSV)
    holdout = T.read_events(T.HOLDOUT_CSV)
    assert not set(train["event_id"]) & set(holdout["event_id"])

    ckpt = torch.load(weights, weights_only=True)
    fs = T.FeatureSpace.from_mappings(ckpt["mappings"], ckpt["state_dict"]["item_feats"])
    model = T.TwoTower(fs, ckpt["config"])
    model.load_state_dict(ckpt["state_dict"])

    relevant, seen, stats = T.build_eval_set(train, holdout)
    members = sorted(relevant)
    k = cfg["k"]
    model_r = per_member_recall(T.model_recs(model, fs, members, seen, k), relevant, members, k)
    pop_r = per_member_recall(T.popular_recs(T.popular_ranking(train), members, seen, k), relevant, members, k)
    diff_r = model_r - pop_r

    # The point estimates must match the committed final_comparison.csv.
    final = pd.read_csv(RESULTS_DIR / "final_comparison.csv").set_index("recommender")
    assert np.isclose(model_r.mean(), final.loc["two_tower", "recall@10"], atol=1e-6)
    assert np.isclose(pop_r.mean(), final.loc["popular_top10", "recall@10"], atol=1e-6)

    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(members), size=(N_BOOT, len(members)))
    boots = {"two_tower": model_r[idx].mean(axis=1),
             "popular_top10": pop_r[idx].mean(axis=1),
             "difference (two_tower - popular_top10)": diff_r[idx].mean(axis=1)}
    points = {"two_tower": model_r.mean(), "popular_top10": pop_r.mean(),
              "difference (two_tower - popular_top10)": diff_r.mean()}

    rows = []
    for name, b in boots.items():
        lo, hi = np.percentile(b, [2.5, 97.5])
        rows.append({"metric": "recall@10", "recommender": name, "point_estimate": points[name],
                     "ci95_low": lo, "ci95_high": hi, "bootstrap_se": b.std(ddof=1),
                     "n_boot": N_BOOT, "seed": SEED, "members_scored": len(members),
                     "views_scored": stats["views_scored"]})
    out = pd.DataFrame(rows)
    out.to_csv(RESULTS_DIR / "bootstrap_recall_ci.csv", index=False, float_format="%.6f")

    print(f"Paired bootstrap over {len(members)} holdout members, {N_BOOT} resamples, seed {SEED}")
    print(f"share of resamples where the model beats the baseline: {(boots['difference (two_tower - popular_top10)'] > 0).mean():.3f}")
    print(out[["recommender", "point_estimate", "ci95_low", "ci95_high"]].to_string(index=False))


if __name__ == "__main__":
    main()
