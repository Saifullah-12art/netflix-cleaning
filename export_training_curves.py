"""Export the per-epoch TensorBoard scalars to CSV and plot them.

Run after train_two_tower.py:  python export_training_curves.py

Reads every event file under runs/ (TensorBoard logs written by train_two_tower.py)
and writes:
- results/training_curves.csv : one row per run x phase x epoch, one column per
  scalar (train_loss, val_recall@10, val_ndcg@10, val_hitrate@10)
- results/training_curves.png : left = train loss (selection run and the final
  retrain on all of train.csv); right = validation Recall@10, NDCG@10 and
  HitRate@10, with the best epoch and the early-stop point marked.
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from tensorboard.backend.event_processing.event_accumulator import EventAccumulator  # noqa: E402

ROOT = Path(__file__).resolve().parent
RUNS_DIR = ROOT / "runs"
RESULTS_DIR = ROOT / "results"
MAX_EPOCHS = 60  # same limit as train_two_tower.py CONFIG["max_epochs"]


def load_scalars() -> pd.DataFrame:
    run_dirs = sorted({p.parent for p in RUNS_DIR.rglob("*tfevents*")})
    if not run_dirs:
        raise SystemExit("No TensorBoard event files under runs/. Run train_two_tower.py first.")
    records = []
    for run_dir in run_dirs:
        ea = EventAccumulator(str(run_dir), size_guidance={"scalars": 0})  # 0 = keep every point
        ea.Reload()
        for tag in ea.Tags()["scalars"]:
            phase, metric = tag.split("/", 1)
            for ev in ea.Scalars(tag):
                records.append({"run": run_dir.name, "phase": phase, "epoch": ev.step,
                                "metric": metric, "value": ev.value})
    long = pd.DataFrame(records)
    wide = long.pivot_table(index=["run", "phase", "epoch"], columns="metric", values="value",
                            aggfunc="last").reset_index()
    cols = ["run", "phase", "epoch"] + [c for c in
            ["train_loss", "val_recall@10", "val_ndcg@10", "val_hitrate@10"] if c in wide.columns]
    phase_order = {"select": 0, "retrain": 1}
    wide = wide[cols].sort_values(["run", "phase", "epoch"], key=lambda s: s.map(phase_order)
                                  if s.name == "phase" else s)
    wide.columns.name = None
    return wide.reset_index(drop=True)


def plot(df: pd.DataFrame, run: str, out: Path) -> None:
    sel = df[(df["run"] == run) & (df["phase"] == "select")]
    ret = df[(df["run"] == run) & (df["phase"] == "retrain")]
    best = int(sel.loc[sel["val_recall@10"].idxmax(), "epoch"])  # first max, same rule as training
    last = int(sel["epoch"].max())
    stopped_early = last < MAX_EPOCHS

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.5))

    ax1.plot(sel["epoch"], sel["train_loss"], marker="o", label="selection run (inner-train)")
    if len(ret):
        ax1.plot(ret["epoch"], ret["train_loss"], marker="s", linestyle="--",
                 label=f"final retrain (all of train.csv, {len(ret)} epochs)")
    ax1.set_title("Train loss (in-batch softmax)")
    ax1.set_ylabel("loss")

    for col, label in [("val_recall@10", "Recall@10"), ("val_ndcg@10", "NDCG@10"),
                       ("val_hitrate@10", "HitRate@10")]:
        ax2.plot(sel["epoch"], sel[col], marker="o", label=label)
    best_r = sel.loc[sel["epoch"] == best, "val_recall@10"].iloc[0]
    ax2.annotate(f"best Recall@10 {best_r:.3f}", (best, best_r), textcoords="offset points",
                 xytext=(-12, -115), ha="right", fontsize=9,
                 arrowprops={"arrowstyle": "->", "color": "0.3"})
    ax2.set_title("Validation metrics (3-9 Nov 2026)")
    ax2.set_ylabel("score")

    for ax in (ax1, ax2):
        ax.axvline(best, color="green", linestyle=":", linewidth=1.5, label=f"best epoch ({best})")
        if stopped_early:
            ax.axvline(last, color="red", linestyle="--", linewidth=1.2,
                       label=f"early stop (after epoch {last})")
        ax.set_xlabel("epoch")
        ax.set_xticks(range(1, max(last, len(ret)) + 1))
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)

    fig.suptitle(f"Two-tower training curves (TensorBoard run {run})")
    fig.tight_layout()
    fig.savefig(out, dpi=120)
    plt.close(fig)
    print(f"best epoch {best}, last epoch {last}, stopped early: {stopped_early}")


def main():
    RESULTS_DIR.mkdir(exist_ok=True)
    df = load_scalars()
    df.to_csv(RESULTS_DIR / "training_curves.csv", index=False, float_format="%.6f")
    latest = sorted(df["run"].unique(), key=lambda r: max((RUNS_DIR / r).glob("*tfevents*")).stat().st_mtime)[-1]
    plot(df, latest, RESULTS_DIR / "training_curves.png")
    print(f"wrote results/training_curves.csv ({len(df)} rows, runs: {sorted(df['run'].unique())})")
    print("wrote results/training_curves.png")


if __name__ == "__main__":
    main()
