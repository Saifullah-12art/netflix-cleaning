"""Two-tower recommender vs. popular-top-10 baseline on the cleaned Netflix events.

Run:  python train_two_tower.py

Experiment tracking: TensorBoard (runs/) always. W&B as a backup: settings come
from .env (see .env.example). With no WANDB_API_KEY the W&B run is forced offline,
so it never asks for a key.

Pipeline
1. Read data/clean/train.csv only. Split it into inner-train (< 2026-11-03) and
   validation (2026-11-03 .. 2026-11-09).
2. Train on inner-train for up to MAX_EPOCHS, scoring validation Recall@10 /
   NDCG@10 after every epoch; stop after PATIENCE epochs without a Recall@10
   improvement and keep the best epoch number.
3. Retrain from scratch on ALL of train.csv for that best number of epochs.
4. data/clean/holdout.csv is read once, right after train.csv is loaded and
   split, only to run the leakage check before any training (the run stops
   there, with no model or vector file written, if it fails). It is not
   touched again until the final model is trained; then it scores the model and the
   popular-top-10 baseline with identical rules.

Label: every view is a positive. `completed` is NOT used (unreliable, see NOTES.md).
"""

import os
import random
from pathlib import Path

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
import wandb
from dotenv import load_dotenv
from torch.utils.tensorboard import SummaryWriter

from export_training_curves import plot as plot_curves

ROOT = Path(__file__).resolve().parent


def configure_wandb_env() -> str:
    """Load .env (values already set in the shell win), then force offline mode
    when there is no API key. Returns the W&B mode to use."""
    load_dotenv(ROOT / ".env", override=False)
    if not os.environ.get("WANDB_API_KEY", "").strip():
        os.environ["WANDB_MODE"] = "offline"
    return os.environ.setdefault("WANDB_MODE", "offline")
TRAIN_CSV = ROOT / "data" / "clean" / "train.csv"
CATALOG_CSV = ROOT / "data" / "raw" / "Netflix title catalog, November 2026.csv"
HOLDOUT_CSV = ROOT / "data" / "clean" / "holdout.csv"
RESULTS_DIR = ROOT / "results"
MODELS_DIR = ROOT / "models"

CONFIG = {
    "seed": 42,
    "cutoff": "2026-11-10",  # model learns only from events before this (train.csv)
    "val_start": "2026-11-03",  # inner-train < this date <= validation (3-9 Nov)
    "k": 10,
    "embedding_dim": 64,  # output size of both towers (L2-normalised)
    "id_embedding_dim": 32,  # member_id / title_id embeddings
    "feature_embedding_dim": 8,  # each categorical side feature
    "hidden_dim": 128,
    "score": "dot product of the two L2-normalised 64-d tower outputs",
    "loss_temperature": 0.1,  # loss logits = dot / 0.1; ranking uses the plain dot product
    "loss": "softmax over in-batch negatives (cross-entropy)",
    "optimizer": "Adam",
    "batch_size": 256,
    "lr": 1e-3,
    "max_epochs": 60,  # raised from 20: first run peaked at epoch 18 of 20 (cap, not early stop)
    "patience": 3,
    "early_stop_metric": "val_recall@10",
    "positives": "every view row (repeat views of a title count again)",
    "user_features": ["member_id", "profile_type", "country"],
    "item_features": ["title_id", "title_type", "primary_genre", "secondary_genre", "maturity_rating"],
    "member_feature_rule": "most frequent value in the training window (ties: alphabetical)",
    "completed_used": False,
    "baseline": "popular top 10 by distinct members in train.csv",
    "item_features_source": "raw title catalog, joined on title_id only",
}

USER_CAT = ["profile_type", "country"]
ITEM_CAT = ["title_type", "primary_genre", "secondary_genre", "maturity_rating"]


# --------------------------------------------------------------------------- utils
def require(ok, message: str) -> None:
    """Stop the run with an error if a check fails. Unlike `assert`, this still
    runs under `python -O`."""
    if not ok:
        raise SystemExit(f"STOP: {message}")


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.use_deterministic_algorithms(True)
    torch.set_num_threads(1)


def read_events(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    df["secondary_genre"] = df["secondary_genre"].replace("", "none")
    return df


def read_catalog(path: Path) -> pd.DataFrame:
    """Title features from the raw catalog. Keyed on title_id only (two pairs of
    titles share a title_name, so the name is never used for joining)."""
    cat = pd.read_csv(path, dtype=str, keep_default_na=False)
    cat = cat.apply(lambda c: c.str.strip())
    if cat["title_id"].duplicated().any():
        raise SystemExit("catalog title_id has duplicates")
    cat["secondary_genre"] = cat["secondary_genre"].replace("", "none")
    return cat[["title_id"] + ITEM_CAT].sort_values("title_id").reset_index(drop=True)


def mode_per_member(df: pd.DataFrame, col: str) -> pd.Series:
    """Most frequent value of `col` per member; ties broken alphabetically."""
    counts = df.groupby(["member_id", col]).size().reset_index(name="n")
    counts = counts.sort_values(["member_id", "n", col], ascending=[True, False, True])
    return counts.drop_duplicates("member_id").set_index("member_id")[col]


class Vocab:
    """String -> index, with 0 reserved for values not seen in the fitting data."""

    def __init__(self, values):
        self.itos = ["<unk>"] + sorted(set(values))
        self.stoi = {s: i for i, s in enumerate(self.itos)}

    @classmethod
    def from_itos(cls, itos):
        v = cls.__new__(cls)
        v.itos = list(itos)
        v.stoi = {s: i for i, s in enumerate(v.itos)}
        return v

    def __len__(self):
        return len(self.itos)

    def __call__(self, values):
        return np.array([self.stoi.get(v, 0) for v in values], dtype=np.int64)


# --------------------------------------------------------------------------- features
class FeatureSpace:
    """Everything is fitted on the training events of the current phase only."""

    def __init__(self, train_df: pd.DataFrame, catalog_df: pd.DataFrame):
        # Items: the catalog columns are constant per title, so any event row works.
        # The candidate set = titles seen in this phase's training data.
        items = catalog_df.drop_duplicates("title_id").sort_values("title_id")
        items = items[items["title_id"].isin(set(train_df["title_id"]))].reset_index(drop=True)
        self.title_ids = items["title_id"].tolist()
        self.title_vocab = Vocab(self.title_ids)
        self.item_vocabs = {c: Vocab(items[c]) for c in ITEM_CAT}
        # item feature matrix indexed by title vocab index (row 0 = <unk>)
        self.item_feats = torch.zeros(len(self.title_vocab), 1 + len(ITEM_CAT), dtype=torch.long)
        idx = self.title_vocab(items["title_id"])
        self.item_feats[idx, 0] = torch.from_numpy(idx)
        for j, c in enumerate(ITEM_CAT, start=1):
            self.item_feats[idx, j] = torch.from_numpy(self.item_vocabs[c](items[c]))

        # Users: member_id + per-member mode of profile_type / country.
        members = sorted(train_df["member_id"].unique())
        self.member_vocab = Vocab(members)
        self.user_attr = {c: mode_per_member(train_df, c) for c in USER_CAT}
        self.user_vocabs = {c: Vocab(self.user_attr[c].values) for c in USER_CAT}

    def user_tensor(self, member_ids) -> torch.Tensor:
        cols = [self.member_vocab(member_ids)]
        for c in USER_CAT:
            vals = [self.user_attr[c].get(m, "<unk>") for m in member_ids]
            cols.append(self.user_vocabs[c](vals))
        return torch.from_numpy(np.stack(cols, axis=1))

    def item_index(self, title_ids) -> torch.Tensor:
        return torch.from_numpy(self.title_vocab(title_ids))

    def mappings(self) -> dict:
        """Plain lists/dicts, so torch.load(weights_only=True) can read them."""
        return {
            "member_id_index": self.member_vocab.itos,  # position = embedding row; 0 = <unk>
            "title_id_index": self.title_vocab.itos,
            "candidate_title_ids": self.title_ids,
            "user_feature_index": {c: self.user_vocabs[c].itos for c in USER_CAT},
            "item_feature_index": {c: self.item_vocabs[c].itos for c in ITEM_CAT},
            "member_features": {c: self.user_attr[c].to_dict() for c in USER_CAT},
        }

    @classmethod
    def from_mappings(cls, mp: dict, item_feats: torch.Tensor) -> "FeatureSpace":
        """Rebuild from a saved checkpoint, without refitting on any data."""
        fs = cls.__new__(cls)
        fs.member_vocab = Vocab.from_itos(mp["member_id_index"])
        fs.title_vocab = Vocab.from_itos(mp["title_id_index"])
        fs.title_ids = list(mp["candidate_title_ids"])
        fs.user_vocabs = {c: Vocab.from_itos(v) for c, v in mp["user_feature_index"].items()}
        fs.item_vocabs = {c: Vocab.from_itos(v) for c, v in mp["item_feature_index"].items()}
        fs.user_attr = {c: pd.Series(v) for c, v in mp["member_features"].items()}
        fs.item_feats = item_feats.clone()
        return fs


# --------------------------------------------------------------------------- model
class Tower(nn.Module):
    def __init__(self, cardinalities, id_dim, feat_dim, hidden, out_dim):
        super().__init__()
        dims = [id_dim] + [feat_dim] * (len(cardinalities) - 1)
        self.embs = nn.ModuleList(nn.Embedding(n, d) for n, d in zip(cardinalities, dims))
        self.mlp = nn.Sequential(
            nn.Linear(sum(dims), hidden), nn.ReLU(), nn.Linear(hidden, out_dim)
        )

    def forward(self, x):  # x: [B, n_fields] long
        h = torch.cat([emb(x[:, j]) for j, emb in enumerate(self.embs)], dim=1)
        return F.normalize(self.mlp(h), dim=1)


class TwoTower(nn.Module):
    def __init__(self, fs: FeatureSpace, cfg: dict):
        super().__init__()
        args = (cfg["id_embedding_dim"], cfg["feature_embedding_dim"], cfg["hidden_dim"],
                cfg["embedding_dim"])
        self.user_tower = Tower([len(fs.member_vocab)] + [len(fs.user_vocabs[c]) for c in USER_CAT], *args)
        self.item_tower = Tower([len(fs.title_vocab)] + [len(fs.item_vocabs[c]) for c in ITEM_CAT], *args)
        self.temperature = cfg["loss_temperature"]
        self.register_buffer("item_feats", fs.item_feats)

    def user_emb(self, u):
        return self.user_tower(u)

    def item_emb(self, item_idx):
        return self.item_tower(self.item_feats[item_idx])


def train_one_epoch(model, users, items, cfg, gen) -> float:
    """Softmax over in-batch negatives. Other rows in the batch that are the SAME
    title as the positive are masked so they don't count as negatives."""
    model.train()
    opt = model._opt
    perm = torch.randperm(len(users), generator=gen)
    total, n = 0.0, 0
    for start in range(0, len(perm), cfg["batch_size"]):
        b = perm[start:start + cfg["batch_size"]]
        u, i = users[b], items[b]
        logits = model.user_emb(u) @ model.item_emb(i).T / model.temperature  # [B, B]
        same_item = i.unsqueeze(0) == i.unsqueeze(1)
        same_item.fill_diagonal_(False)
        logits = logits.masked_fill(same_item, float("-inf"))
        loss = F.cross_entropy(logits, torch.arange(len(b)))
        opt.zero_grad()
        loss.backward()
        opt.step()
        total += loss.item() * len(b)
        n += len(b)
    return total / n


# --------------------------------------------------------------------------- scoring
def build_eval_set(history: pd.DataFrame, future: pd.DataFrame):
    """Members with views in `future`; relevant = future titles not watched in `history`."""
    seen = history.groupby("member_id")["title_id"].apply(set).to_dict()
    relevant, n_views_scored = {}, 0
    for m, grp in future.groupby("member_id"):
        new = grp[~grp["title_id"].isin(seen.get(m, set()))]
        if len(new):
            relevant[m] = set(new["title_id"])
            n_views_scored += len(new)
    stats = {
        "members_with_views": future["member_id"].nunique(),
        "views_total": len(future),
        "members_scored": len(relevant),
        "views_scored": n_views_scored,  # views of titles the member had not watched before
        "relevant_pairs": sum(len(v) for v in relevant.values()),
    }
    return relevant, seen, stats


def metrics_at_k(recs: dict, relevant: dict, k: int) -> dict:
    rec_l, ndcg_l, hit_l = [], [], []
    disc = 1.0 / np.log2(np.arange(2, k + 2))
    for m, rel in relevant.items():
        top = recs[m][:k]
        gains = np.array([1.0 if t in rel else 0.0 for t in top])
        hits = gains.sum()
        rec_l.append(hits / len(rel))
        dcg = float((gains * disc[: len(gains)]).sum())
        idcg = float(disc[: min(len(rel), k)].sum())
        ndcg_l.append(dcg / idcg)
        hit_l.append(1.0 if hits > 0 else 0.0)
    return {"recall@10": float(np.mean(rec_l)), "ndcg@10": float(np.mean(ndcg_l)),
            "hitrate@10": float(np.mean(hit_l))}


@torch.no_grad()
def model_recs(model, fs: FeatureSpace, members, seen: dict, k: int) -> dict:
    model.eval()
    cand_idx = fs.item_index(fs.title_ids)
    item_e = model.item_emb(cand_idx)
    user_e = model.user_emb(fs.user_tensor(list(members)))
    scores = (user_e @ item_e.T).numpy()
    titles = np.array(fs.title_ids)
    out = {}
    for row, m in enumerate(members):
        s = scores[row].copy()
        s[np.isin(titles, list(seen.get(m, set())))] = -np.inf
        order = np.argsort(-s, kind="stable")
        out[m] = [t for t in titles[order] if t not in seen.get(m, set())][:k]
    return out


@torch.no_grad()
def export_vectors(model, fs: FeatureSpace, raw_catalog_path: Path):
    """L2-normalised 64-d vectors, exactly the ones the dot-product score uses."""
    model.eval()
    members = fs.member_vocab.itos[1:]  # skip <unk>
    u = model.user_emb(fs.user_tensor(members)).numpy()
    titles = fs.title_ids
    v = model.item_emb(fs.item_index(titles)).numpy()
    cols = [f"v{j}" for j in range(u.shape[1])]
    mem = pd.concat([pd.DataFrame({"member_id": members}), pd.DataFrame(u, columns=cols)], axis=1)
    names = pd.read_csv(raw_catalog_path, dtype=str, keep_default_na=False)
    names = names.assign(title_id=names["title_id"].str.strip(),
                         title_name=names["title_name"].str.strip()).set_index("title_id")["title_name"]
    tit = pd.concat([pd.DataFrame({"title_id": titles, "title_name": names.loc[titles].values}),
                     pd.DataFrame(v, columns=cols)], axis=1)
    return mem, tit


def popular_ranking(train_df: pd.DataFrame) -> list:
    """Titles ranked by number of DISTINCT members; ties by title_id."""
    pop = train_df.groupby("title_id")["member_id"].nunique().reset_index(name="members")
    pop = pop.sort_values(["members", "title_id"], ascending=[False, True])
    return pop["title_id"].tolist()


def popular_recs(ranking: list, members, seen: dict, k: int) -> dict:
    return {m: [t for t in ranking if t not in seen.get(m, set())][:k] for m in members}


# --------------------------------------------------------------------------- phases
def fit(train_df, catalog, cfg, epochs, val=None, log_prefix="", run=None, tb=None):
    """Train a fresh model. If `val` is given, score it every epoch and early-stop."""
    set_seed(cfg["seed"])
    fs = FeatureSpace(train_df, catalog)
    model = TwoTower(fs, cfg)
    model._opt = torch.optim.Adam(model.parameters(), lr=cfg["lr"])
    users = fs.user_tensor(train_df["member_id"].tolist())
    items = fs.item_index(train_df["title_id"].tolist())
    gen = torch.Generator().manual_seed(cfg["seed"])

    rows, best = [], {"epoch": 0, "recall@10": -1.0, "ndcg@10": None}
    since_best = 0
    for epoch in range(1, epochs + 1):
        loss = train_one_epoch(model, users, items, cfg, gen)
        row = {"phase": log_prefix, "epoch": epoch, "train_loss": loss}
        if val is not None:
            relevant, seen = val
            m = metrics_at_k(model_recs(model, fs, list(relevant), seen, cfg["k"]), relevant, cfg["k"])
            row.update({"val_recall@10": m["recall@10"], "val_ndcg@10": m["ndcg@10"],
                        "val_hitrate@10": m["hitrate@10"]})
            if m["recall@10"] > best["recall@10"]:
                best, since_best = {"epoch": epoch, **m}, 0
            else:
                since_best += 1
        rows.append(row)
        if run is not None:
            run.log({f"{log_prefix}/{k_}": v for k_, v in row.items() if k_ not in ("phase",)})
        if tb is not None:  # TensorBoard: one scalar per metric, x-axis = epoch
            for k_, v in row.items():
                if k_ not in ("phase", "epoch"):
                    tb.add_scalar(f"{log_prefix}/{k_}", v, epoch)
            tb.flush()
        msg = f"[{log_prefix}] epoch {epoch:2d}  loss {loss:.4f}"
        if val is not None:
            msg += f"  val R@10 {row['val_recall@10']:.4f}  NDCG@10 {row['val_ndcg@10']:.4f}"
        print(msg)
        if val is not None and since_best >= cfg["patience"]:
            print(f"[{log_prefix}] early stop: no val Recall@10 gain for {cfg['patience']} epochs")
            break
    return model, fs, rows, best


def main():
    wandb_mode = configure_wandb_env()
    cfg = CONFIG

    # ---- train.csv only -------------------------------------------------------
    train = read_events(TRAIN_CSV)
    catalog = read_catalog(CATALOG_CSV)
    require((train["split"] == "train").all(), 'train.csv has rows whose split is not "train"')
    require(train["event_datetime"].max() < cfg["cutoff"], "train.csv has events on/after the cutoff")
    # every training title must be in the catalog, and the catalog features must
    # agree with the columns already joined (on title_id) by the cleaning stage
    joined = train.drop_duplicates("title_id").set_index("title_id")[ITEM_CAT].sort_index()
    require(set(joined.index) <= set(catalog["title_id"]), "train.csv has title_ids missing from the catalog")
    require(joined.equals(catalog.set_index("title_id").loc[joined.index, ITEM_CAT]),
            "catalog title features differ from the ones joined into train.csv")
    inner = train[train["event_datetime"] < cfg["val_start"]].copy()
    val = train[train["event_datetime"] >= cfg["val_start"]].copy()
    require(len(inner) + len(val) == len(train), "inner-train + validation != train.csv")
    require(inner["event_datetime"].max() < val["event_datetime"].min(),
            "inner-train and validation dates overlap")
    print(f"train.csv {len(train)} views | inner-train {len(inner)} "
          f"({inner.event_datetime.min()}..{inner.event_datetime.max()}) | "
          f"validation {len(val)} ({val.event_datetime.min()}..{val.event_datetime.max()})")

    # ---- leakage guard BEFORE any training -----------------------------------
    # holdout.csv is read once, here. It is used only for this check until the
    # final model is trained; nothing below trains, stops early or tunes on it.
    holdout = read_events(HOLDOUT_CSV)
    used_ids = set(inner["event_id"]) | set(val["event_id"]) | set(train["event_id"])
    overlap = used_ids & set(holdout["event_id"])
    require(not overlap, f"{len(overlap)} holdout event_ids are in training/validation data, "
                         f"e.g. {sorted(overlap)[:5]}")
    require(holdout["event_datetime"].min() >= cfg["cutoff"], "holdout has events before the cutoff")
    print(f"leakage check PASS: 0 of {len(holdout)} holdout event_ids in train/validation data")

    RESULTS_DIR.mkdir(exist_ok=True)
    MODELS_DIR.mkdir(exist_ok=True)
    print(f"W&B mode: {wandb_mode}")
    run = wandb.init(project="zero-netflix-two-tower", mode=wandb_mode, config=cfg, dir=str(ROOT))
    # TensorBoard alongside W&B; one sub-folder per run, named after the W&B run id.
    tb = SummaryWriter(log_dir=str(ROOT / "runs" / f"two_tower_{run.id}"))
    tb.add_text("config", "\n".join(f"- {k_}: {v}" for k_, v in cfg.items()))

    # ---- phase 1: inner-train + validation, early stopping ---------------------
    val_relevant, val_seen, val_stats = build_eval_set(inner, val)
    print(f"validation: {val_stats}")
    _, _, epoch_rows, best = fit(inner, catalog, cfg, cfg["max_epochs"], val=(val_relevant, val_seen),
                                 log_prefix="select", run=run, tb=tb)
    stopped_early = len(epoch_rows) < cfg["max_epochs"]
    print(f"best epoch {best['epoch']}  val R@10 {best['recall@10']:.4f}  NDCG@10 {best['ndcg@10']:.4f}")

    pop_val = metrics_at_k(popular_recs(popular_ranking(inner), list(val_relevant), val_seen, cfg["k"]),
                           val_relevant, cfg["k"])
    print(f"popular top 10 on validation (built from inner-train): {pop_val}")

    # ---- phase 2: retrain on ALL of train.csv for best_epoch epochs ------------
    final_model, final_fs, retrain_rows, _ = fit(train, catalog, cfg, best["epoch"], val=None,
                                                 log_prefix="retrain", run=run, tb=tb)
    torch.save({
        "state_dict": final_model.state_dict(),
        "config": {**cfg, "best_epoch": best["epoch"], "trained_on": "all of train.csv"},
        "mappings": final_fs.mappings(),
    }, MODELS_DIR / "two_tower.pt")
    mem_vec, title_vec = export_vectors(final_model, final_fs, CATALOG_CSV)
    # %.9g round-trips float32 exactly
    mem_vec.to_csv(MODELS_DIR / "member_vectors.csv", index=False, float_format="%.9g")
    title_vec.to_csv(MODELS_DIR / "title_vectors.csv", index=False, float_format="%.9g")

    # ---- score the holdout (loaded and checked before training) ----------------
    ho_relevant, ho_seen, ho_stats = build_eval_set(train, holdout)
    members = list(ho_relevant)
    model_m = metrics_at_k(model_recs(final_model, final_fs, members, ho_seen, cfg["k"]), ho_relevant, cfg["k"])
    pop_m = metrics_at_k(popular_recs(popular_ranking(train), members, ho_seen, cfg["k"]), ho_relevant, cfg["k"])

    # ---- outputs ---------------------------------------------------------------
    pd.DataFrame(epoch_rows + retrain_rows).to_csv(RESULTS_DIR / "epoch_metrics.csv", index=False,
                                                   float_format="%.6f")
    final = pd.DataFrame([
        {"recommender": "two_tower", **model_m, **ho_stats, "best_epoch": best["epoch"]},
        {"recommender": "popular_top10", **pop_m, **ho_stats, "best_epoch": None},
    ])
    final["best_epoch"] = final["best_epoch"].astype("Int64")
    final.to_csv(RESULTS_DIR / "final_comparison.csv", index=False, float_format="%.6f")

    # training curves PNG, drawn from the same per-epoch rows that go to TensorBoard
    curves = pd.DataFrame(epoch_rows + retrain_rows).assign(run=f"two_tower_{run.id}")
    plot_curves(curves, f"two_tower_{run.id}", RESULTS_DIR / "training_curves.png")

    for name, m in (("two_tower", model_m), ("popular_top10", pop_m)):
        for key, v in m.items():
            run.summary[f"holdout/{name}/{key}"] = v
    run.log({f"holdout/{n}/{k_}": v for n, m in (("two_tower", model_m), ("popular_top10", pop_m))
             for k_, v in m.items()})
    run.summary.update({
        "best_epoch": best["epoch"], "best_val_recall@10": best["recall@10"],
        "best_val_ndcg@10": best["ndcg@10"], "stopped_early": stopped_early,
        "epochs_run_selection": len(epoch_rows),
        "val_popular_top10/recall@10": pop_val["recall@10"], "val_popular_top10/ndcg@10": pop_val["ndcg@10"],
        **{f"holdout/{k_}": v for k_, v in ho_stats.items()},
    })
    run.finish()
    tb.close()

    print("\nHOLDOUT (10-16 Nov 2026)")
    print(f"scored: {ho_stats}")
    print(final[["recommender", "recall@10", "ndcg@10", "hitrate@10"]].to_string(index=False))


if __name__ == "__main__":
    main()
