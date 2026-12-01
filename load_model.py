"""Load the saved two-tower model and check it reproduces the committed results.

Run:  python load_model.py   (after train_two_tower.py, or from the committed files)

1. Loads models/two_tower.pt (state_dict + config + index mappings) without
   refitting anything, and checks the config (64 dims, temperature 0.1, seed 42,
   best epoch 18, cutoff 2026-11-10).
2. Recomputes holdout Recall@10 with the same scoring rules as
   train_two_tower.py and checks it matches results/final_comparison.csv (0.358).
3. Checks that models/member_vectors.csv and models/title_vectors.csv are
   L2-normalised, and that their dot product gives the same top 10 as the loaded
   model for 5 sample members.
"""

import numpy as np
import pandas as pd
import torch

import train_two_tower as T

K = 10


def load(path=T.MODELS_DIR / "two_tower.pt"):
    ckpt = torch.load(path, weights_only=True)
    fs = T.FeatureSpace.from_mappings(ckpt["mappings"], ckpt["state_dict"]["item_feats"])
    model = T.TwoTower(fs, ckpt["config"])
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    return model, fs, ckpt["config"]


def main():
    model, fs, cfg = load()
    expect = {"embedding_dim": 64, "loss_temperature": 0.1, "seed": 42, "best_epoch": 18,
              "cutoff": "2026-11-10"}
    for k, v in expect.items():
        assert cfg[k] == v, f"config {k} = {cfg[k]}, expected {v}"
    print(f"loaded models/two_tower.pt: {len(fs.member_vocab) - 1} members, "
          f"{len(fs.title_ids)} candidate titles; config OK {expect}")

    # 1. holdout Recall@10 from the loaded model
    train = T.read_events(T.TRAIN_CSV)
    holdout = T.read_events(T.HOLDOUT_CSV)
    relevant, seen, stats = T.build_eval_set(train, holdout)
    members = sorted(relevant)
    recs = T.model_recs(model, fs, members, seen, K)
    m = T.metrics_at_k(recs, relevant, K)
    want = pd.read_csv(T.RESULTS_DIR / "final_comparison.csv").set_index("recommender").loc["two_tower", "recall@10"]
    assert np.isclose(m["recall@10"], want, atol=1e-6), (m["recall@10"], want)
    print(f"holdout Recall@10 {m['recall@10']:.6f} matches final_comparison.csv {want:.6f} "
          f"({stats['members_scored']} members, {stats['views_scored']} views)  OK")

    # 2. exported vectors: unit length, and their dot product reproduces the top 10
    cols = [f"v{j}" for j in range(64)]
    mv = pd.read_csv(T.MODELS_DIR / "member_vectors.csv", dtype={"member_id": str}).set_index("member_id")
    tv = pd.read_csv(T.MODELS_DIR / "title_vectors.csv", dtype={"title_id": str, "title_name": str},
                     keep_default_na=False).set_index("title_id")
    assert list(mv.columns) == cols and list(tv.columns) == ["title_name"] + cols
    for name, df in (("member", mv), ("title", tv)):
        assert np.allclose(np.linalg.norm(df[cols].to_numpy(), axis=1), 1.0, atol=1e-5), name
    print(f"member_vectors.csv {len(mv)} x 64, title_vectors.csv {len(tv)} x 64, all unit length  OK")

    titles = tv.index.to_numpy()
    title_mat = tv[cols].to_numpy(dtype=np.float32)
    for mid in members[:: len(members) // 5][:5]:
        s = title_mat @ mv.loc[mid, cols].to_numpy(dtype=np.float32)
        s[np.isin(titles, list(seen.get(mid, set())))] = -np.inf
        top = list(titles[np.argsort(-s, kind="stable")][:K])
        assert top == recs[mid], f"{mid}: vectors {top} != model {recs[mid]}"
        print(f"{mid}: vectors and model give the same top 10 ({', '.join(top[:3])}, ...)  OK")
    print("all checks passed")


if __name__ == "__main__":
    main()
