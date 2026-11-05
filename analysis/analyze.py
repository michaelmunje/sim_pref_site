#!/usr/bin/env python3
"""Analyse an exported preference-study CSV/JSON (from /api/admin/studies/<id>/export.csv).

Everything is computed separately per study_type (factual vs counterfactual are never pooled).

Outcomes (STARS perspective, for trials comparing a stars_* model with another model):
  win      participant chose the STARS clip
  loss     participant chose the other clip
  tie      "Equally realistic"
  neither  "Neither appears realistic"
Reported rates use all four outcomes as denominator. Two summary scores:
  decisive_win_rate = win / (win + loss)
  pref_score        = (win + 0.5 * tie) / (win + loss + tie)       ("neither" excluded)
  (0.5 = no preference.)

Confidence intervals: percentile cluster bootstrap (default B=2000), three variants
  ci_participant  resample participants with replacement (all their trials move together)
  ci_scenario     resample scenarios with replacement
  ci_twoway       resample participants AND scenarios independently; a trial gets weight
                  (#times its participant drawn) x (#times its scenario drawn)  [conservative;
                  accounts for crossed clustering]. Use ci_twoway as the headline CI.

Bradley-Terry (--bt): strengths for all models in a study type, fitted with the MM algorithm
(Hunter 2004) on all completed pairs. Ties ("Equally realistic") count as half a win for each
side; "Neither appears realistic" is EXCLUDED from BT (it is not a comparative judgement).
A pseudo-count of 0.5 wins per direction for every observed model pair regularises zero-win
models. log-strengths are centred to mean 0; CIs by participant-cluster bootstrap.

ADE correlation (--metrics-csv, columns: scenario_id, model, ade [, study_type]): for every
(stars_model, opponent, scenario) cell, the per-scenario pref_score is correlated (Spearman and
Pearson, weighted by nothing) with delta_ade = ade(opponent) - ade(stars). Secondary/exploratory.

    python analysis/analyze.py runs/export_demo-factual.csv --out analysis_out --bt \
        [--metrics-csv metrics.csv] [--boot 2000] [--seed 0]
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", message="All-NaN slice")
OUTCOMES = ["win", "tie", "neither", "loss"]
# Colours: reference categorical slots (blue / orange) for win / loss, neutrals for tie / neither.
OUT_COLORS = {"win": "#2a78d6", "tie": "#c3c2b7", "neither": "#86857f", "loss": "#eb6834"}
INK, INK2, SURFACE = "#0b0b0b", "#52514e", "#fcfcfb"


# --------------------------------------------------------------------------- loading
def load(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    if path.suffix == ".json":
        df = pd.DataFrame(json.loads(path.read_text())["responses"])
    else:
        df = pd.read_csv(path)
    need = {"study_type", "participant_id", "scenario_id", "model_a", "model_b", "choice", "status"}
    missing = need - set(df.columns)
    if missing:
        raise SystemExit(f"export lacks columns {sorted(missing)}")
    return df


def stars_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Completed trials that include exactly one STARS model, with outcome from STARS view."""
    d = df[df["status"] == "completed"].copy()
    sa = d["model_a"].str.startswith("stars_")
    sb = d["model_b"].str.startswith("stars_")
    d = d[sa ^ sb].copy()
    sa = d["model_a"].str.startswith("stars_")
    d["stars_model"] = np.where(sa, d["model_a"], d["model_b"])
    d["opponent_model"] = np.where(sa, d["model_b"], d["model_a"])
    side = np.where(sa, "A", "B")
    d["outcome"] = np.select(
        [d["choice"] == "equal", d["choice"] == "neither", d["choice"] == side],
        ["tie", "neither", "win"], "loss",
    )
    return d


# --------------------------------------------------------------------------- statistics
def _rates(w: np.ndarray, ind: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """w: (B, n) weights; ind: outcome -> (n,) 0/1. Returns metric -> (B,) array."""
    tot = {k: w @ v for k, v in ind.items()}
    n = sum(tot.values())
    with np.errstate(invalid="ignore", divide="ignore"):
        out = {f"{k}_rate": tot[k] / n for k in OUTCOMES}
        out["decisive_win_rate"] = tot["win"] / (tot["win"] + tot["loss"])
        out["pref_score"] = (tot["win"] + 0.5 * tot["tie"]) / (tot["win"] + tot["loss"] + tot["tie"])
    return out


def cluster_weights(codes: np.ndarray, B: int, rng: np.random.Generator) -> np.ndarray:
    k = codes.max() + 1
    counts = rng.multinomial(k, np.full(k, 1.0 / k), size=B)  # (B, k)
    return counts[:, codes].astype(float)


def summarise(g: pd.DataFrame, B: int, rng: np.random.Generator) -> dict:
    ind = {k: (g["outcome"].values == k).astype(float) for k in OUTCOMES}
    point = {k: float(v[0]) for k, v in _rates(np.ones((1, len(g))), ind).items()}
    row = {"n": len(g), "n_participants": g["participant_id"].nunique(),
           "n_scenarios": g["scenario_id"].nunique()}
    row.update({k: int(ind[k].sum()) for k in OUTCOMES})
    row.update(point)
    if B > 0 and len(g) > 1:
        pc = pd.factorize(g["participant_id"])[0]
        sc = pd.factorize(g["scenario_id"])[0]
        wp, ws = cluster_weights(pc, B, rng), cluster_weights(sc, B, rng)
        for name, w in (("participant", wp), ("scenario", ws), ("twoway", wp * ws)):
            bs = _rates(w, ind)
            for m in ("win_rate", "pref_score", "decisive_win_rate"):
                lo, hi = np.nanpercentile(bs[m], [2.5, 97.5])
                row[f"{m}_ci_{name}_lo"] = float(lo)
                row[f"{m}_ci_{name}_hi"] = float(hi)
    return row


def table(d: pd.DataFrame, by: list[str], B: int, rng) -> pd.DataFrame:
    rows = []
    for key, g in d.groupby(by, sort=True):
        key = key if isinstance(key, tuple) else (key,)
        rows.append(dict(zip(by, key)) | summarise(g, B, rng))
    return pd.DataFrame(rows)


def bradley_terry(df: pd.DataFrame, iters: int = 2000, tol: float = 1e-10,
                  pseudo: float = 0.5) -> pd.Series:
    """MM fit. df: completed rows with model_a, model_b, choice. Returns centred log-strength."""
    d = df[df["choice"].isin(["A", "B", "equal"])]
    models = sorted(set(d["model_a"]) | set(d["model_b"]))
    idx = {m: i for i, m in enumerate(models)}
    K = len(models)
    W = np.zeros((K, K))  # W[i, j] = wins of i over j
    for a, b, c in zip(d["model_a"], d["model_b"], d["choice"]):
        i, j = idx[a], idx[b]
        if c == "A":
            W[i, j] += 1
        elif c == "B":
            W[j, i] += 1
        else:
            W[i, j] += 0.5
            W[j, i] += 0.5
    N = W + W.T
    W = W + pseudo * (N > 0)
    N = W + W.T
    p = np.ones(K)
    for _ in range(iters):
        denom = (N / (p[:, None] + p[None, :])).sum(1)
        new = W.sum(1) / denom
        new /= np.exp(np.log(new).mean())
        if np.max(np.abs(new - p)) < tol:
            p = new
            break
        p = new
    lp = np.log(p)
    return pd.Series(lp - lp.mean(), index=models)


def bt_with_ci(df: pd.DataFrame, B: int, rng) -> pd.DataFrame:
    point = bradley_terry(df)
    pids = df["participant_id"].unique()
    boots = []
    groups = {p: g for p, g in df.groupby("participant_id")}
    for _ in range(B):
        sample = rng.choice(pids, size=len(pids), replace=True)
        boots.append(bradley_terry(pd.concat([groups[p] for p in sample])).reindex(point.index))
    out = pd.DataFrame({"model": point.index, "log_strength": point.values})
    if boots:
        bm = pd.concat(boots, axis=1).values
        out["ci_participant_lo"] = np.nanpercentile(bm, 2.5, axis=1)
        out["ci_participant_hi"] = np.nanpercentile(bm, 97.5, axis=1)
    return out.sort_values("log_strength", ascending=False)


def ade_correlation(d: pd.DataFrame, metrics: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    from scipy import stats

    ade = metrics.groupby(["scenario_id", "model"])["ade"].mean()
    rows = []
    for (st, sm, opp, sc), g in d.groupby(["study_type", "stars_model", "opponent_model", "scenario_id"]):
        w, l, t = (g["outcome"] == "win").sum(), (g["outcome"] == "loss").sum(), (g["outcome"] == "tie").sum()
        if w + l + t == 0 or (sc, sm) not in ade.index or (sc, opp) not in ade.index:
            continue
        rows.append({"study_type": st, "stars_model": sm, "opponent_model": opp, "scenario_id": sc,
                     "n": w + l + t, "pref_score": (w + 0.5 * t) / (w + l + t),
                     "delta_ade": ade[(sc, opp)] - ade[(sc, sm)]})
    cells = pd.DataFrame(rows)
    summ = []
    if len(cells):
        for key, g in cells.groupby(["study_type", "stars_model"]):
            if len(g) >= 3:
                rs, ps = stats.spearmanr(g["delta_ade"], g["pref_score"])
                rp, pp = stats.pearsonr(g["delta_ade"], g["pref_score"])
                summ.append({"study_type": key[0], "stars_model": key[1], "n_cells": len(g),
                             "spearman_r": rs, "spearman_p": ps, "pearson_r": rp, "pearson_p": pp})
    return cells, pd.DataFrame(summ)


# --------------------------------------------------------------------------- figures
def _style(ax):
    ax.set_facecolor(SURFACE)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#d6d5cf")
    ax.tick_params(colors=INK2, labelsize=9)
    ax.grid(axis="x", color="#e8e7e2", linewidth=0.8)
    ax.set_axisbelow(True)


def fig_outcomes(t: pd.DataFrame, st: str, out: Path):
    import matplotlib.pyplot as plt

    t = t.sort_values(["stars_model", "opponent_model"])
    labels = [f"{a} vs {b}" for a, b in zip(t["stars_model"], t["opponent_model"])]
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(t) + 1.4), facecolor=SURFACE)
    _style(ax)
    left = np.zeros(len(t))
    y = np.arange(len(t))
    for k in OUTCOMES:
        v = t[f"{k}_rate"].values
        ax.barh(y, v, left=left, color=OUT_COLORS[k], height=0.62, edgecolor=SURFACE,
                linewidth=2, label=k)
        for yi, li, vi in zip(y, left, v):
            if vi >= 0.08:
                ax.text(li + vi / 2, yi, f"{vi:.0%}", ha="center", va="center", fontsize=8,
                        color="#ffffff" if k in ("win", "loss", "neither") else INK)
        left += v
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlim(0, 1)
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:.0%}"))
    ax.set_title(f"Outcome shares from the STARS side ({st})", loc="left", color=INK, fontsize=11)
    ax.legend(ncol=4, loc="upper left", bbox_to_anchor=(0, -0.06 if len(t) > 3 else -0.15),
              frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)


def fig_forest(t: pd.DataFrame, st: str, out: Path, label_cols=("stars_model", "opponent_model")):
    import matplotlib.pyplot as plt

    t = t.sort_values(list(label_cols))
    labels = [" vs ".join(str(r[c]) for c in label_cols) for _, r in t.iterrows()]
    fig, ax = plt.subplots(figsize=(7, 0.38 * len(t) + 1.3), facecolor=SURFACE)
    _style(ax)
    y = np.arange(len(t))
    if "pref_score_ci_twoway_lo" in t:
        ax.hlines(y, t["pref_score_ci_twoway_lo"], t["pref_score_ci_twoway_hi"], color=OUT_COLORS["win"], lw=2)
    ax.plot(t["pref_score"], y, "o", color=OUT_COLORS["win"], ms=8, mec=SURFACE, mew=2)
    ax.axvline(0.5, color=INK2, lw=1, ls="--")
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlim(0, 1)
    ax.set_xlabel("preference score = (win + ½ tie) / (win + loss + tie)\n95% CI: two-way cluster bootstrap (participants × scenarios)",
                  color=INK2, fontsize=8)
    ax.set_title(f"Preference for STARS vs each opponent ({st})", loc="left", color=INK, fontsize=11)
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)


def fig_bt(bt: pd.DataFrame, st: str, out: Path):
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(6, 0.38 * len(bt) + 1.3), facecolor=SURFACE)
    _style(ax)
    y = np.arange(len(bt))
    if "ci_participant_lo" in bt:
        ax.hlines(y, bt["ci_participant_lo"], bt["ci_participant_hi"], color=OUT_COLORS["win"], lw=2)
    ax.plot(bt["log_strength"], y, "o", color=OUT_COLORS["win"], ms=8, mec=SURFACE, mew=2)
    ax.axvline(0, color=INK2, lw=1, ls="--")
    ax.set_yticks(y, bt["model"])
    ax.invert_yaxis()
    ax.set_xlabel("Bradley–Terry log-strength (centred; ties = ½ win, 'neither' excluded)", color=INK2, fontsize=8)
    ax.set_title(f"Bradley–Terry realism strength ({st})", loc="left", color=INK, fontsize=11)
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)


def fig_ade(cells: pd.DataFrame, st: str, out: Path):
    import matplotlib.pyplot as plt

    c = cells[cells["study_type"] == st]
    if c.empty:
        return
    fig, ax = plt.subplots(figsize=(6, 4.2), facecolor=SURFACE)
    _style(ax)
    ax.grid(axis="y", color="#e8e7e2", linewidth=0.8)
    ax.scatter(c["delta_ade"], c["pref_score"], s=np.clip(c["n"] * 8, 12, 120),
               color=OUT_COLORS["win"], alpha=0.75, edgecolor=SURFACE, linewidth=1)
    ax.axhline(0.5, color=INK2, lw=1, ls="--")
    ax.axvline(0, color=INK2, lw=1, ls="--")
    ax.set_xlabel("ADE(opponent) − ADE(STARS)  [m]", color=INK2, fontsize=9)
    ax.set_ylabel("per-scenario STARS preference score", color=INK2, fontsize=9)
    ax.set_title(f"Human preference vs ADE advantage ({st}); point size = n", loc="left", color=INK, fontsize=10)
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)


# --------------------------------------------------------------------------- main
def run(export: str, out: str, boot: int = 2000, seed: int = 0, bt: bool = False,
        bt_boot: int = 200, metrics_csv: str | None = None, figures: bool = True) -> dict:
    df = load(export)
    outd = Path(out)
    outd.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    d = stars_frame(df)
    res: dict = {"export": str(export), "n_rows": len(df),
                 "n_completed": int((df["status"] == "completed").sum()),
                 "n_skipped": int((df["status"] == "skipped").sum()),
                 "study_types": sorted(df["study_type"].unique().tolist()),
                 "bootstrap": boot, "seed": seed, "files": []}
    def save(t: pd.DataFrame, name: str):
        p = outd / name
        t.to_csv(p, index=False)
        res["files"].append(str(p))
        return t

    base = ["study_type", "stars_model", "opponent_model"]
    overall = save(table(d, base, boot, rng), "stars_vs_opponent.csv")
    save(table(d, base + ["dataset"], boot, rng), "stars_vs_opponent_by_dataset.csv")
    save(table(d, base + ["scenario_id"], 0, rng), "stars_vs_opponent_by_scenario.csv")
    save(table(d, ["study_type", "participant_id"], 0, rng), "stars_by_participant.csv")
    # pooled over STARS variants, still split by study type and opponent
    save(table(d, ["study_type", "opponent_model"], boot, rng), "stars_any_vs_opponent.csv")
    # left/right sanity check: does side predict choice?
    comp = df[df["status"] == "completed"]
    save(comp.groupby("study_type")["choice"].value_counts(normalize=True).rename("share").reset_index(),
         "choice_shares.csv")
    res["overall"] = overall.to_dict(orient="records")

    for st in sorted(d["study_type"].unique()):
        t = overall[overall["study_type"] == st]
        if figures and len(t):
            fig_outcomes(t, st, outd / f"outcomes_{st}.png")
            fig_forest(t, st, outd / f"preference_{st}.png")
            res["files"] += [str(outd / f"outcomes_{st}.png"), str(outd / f"preference_{st}.png")]
    if bt:
        res["bradley_terry"] = {}
        for st in sorted(comp["study_type"].unique()):
            b = bt_with_ci(comp[comp["study_type"] == st], bt_boot, rng)
            save(b.assign(study_type=st), f"bradley_terry_{st}.csv")
            res["bradley_terry"][st] = b.to_dict(orient="records")
            if figures:
                fig_bt(b, st, outd / f"bradley_terry_{st}.png")
                res["files"].append(str(outd / f"bradley_terry_{st}.png"))
    if metrics_csv:
        m = pd.read_csv(metrics_csv)
        if "study_type" in m.columns:  # use matching study type metrics only
            parts = [ade_correlation(d[d["study_type"] == st], m[m["study_type"] == st])
                     for st in d["study_type"].unique()]
            cells = pd.concat([p[0] for p in parts]); summ = pd.concat([p[1] for p in parts])
        else:
            cells, summ = ade_correlation(d, m)
        save(cells, "ade_cells.csv")
        save(summ, "ade_correlation.csv")
        res["ade_correlation"] = summ.to_dict(orient="records")
        if figures:
            for st in cells["study_type"].unique() if len(cells) else []:
                fig_ade(cells, st, outd / f"ade_vs_preference_{st}.png")
                res["files"].append(str(outd / f"ade_vs_preference_{st}.png"))
    (outd / "summary.json").write_text(json.dumps(res, indent=1, default=float))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", help="export CSV or JSON from the admin API")
    ap.add_argument("--out", default="analysis_out")
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--bt", action="store_true", help="fit Bradley-Terry strengths")
    ap.add_argument("--bt-boot", type=int, default=200)
    ap.add_argument("--metrics-csv", help="scenario_id,model,ade[,study_type] for ADE correlation")
    ap.add_argument("--no-figures", action="store_true")
    a = ap.parse_args(argv)
    res = run(a.export, a.out, a.boot, a.seed, a.bt, a.bt_boot, a.metrics_csv, not a.no_figures)
    cols = ["study_type", "stars_model", "opponent_model", "n", "win_rate", "loss_rate", "tie_rate",
            "neither_rate", "pref_score", "pref_score_ci_twoway_lo", "pref_score_ci_twoway_hi"]
    ov = pd.DataFrame(res["overall"])
    with pd.option_context("display.width", 200, "display.max_columns", 20, "display.precision", 3):
        print(ov[[c for c in cols if c in ov]].to_string(index=False))
    print(f"\nwrote {len(res['files'])} files to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
