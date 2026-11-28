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

Table 4 of the paper (study_v1): participants, judgments, attention-check pass rate (attention scenarios are
flagged in the manifest; a check is passed when the replay is chosen over the degraded clip; participants failing
any check are excluded unless --keep-failed-attention), the pairwise win-rate matrix over Replay / SFM / ORCA /
SocialVAE (iter.) / STREAM, Bradley-Terry scores anchored at Replay (= 0) with 95% participant-bootstrap CIs
(2000 reps by default), and Spearman / Kendall correlations (with p-values) between each automated metric of
--model-metrics and the BT score:

    python analysis/analyze.py <export.csv | -> --table4-manifest study_v1/manifest.json \
        --model-metrics study_v1/model_metrics.csv --out analysis_out/table4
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



# --------------------------------------------------------------------------- Table 4 (study_v1)
# Display names of the study_v1 models (manifest model -> table label); Replay is the Bradley-Terry anchor.
T4_MODELS = {"ground_truth": "Replay", "sfm": "SFM", "orca": "ORCA", "socialvae": "SocialVAE (iter.)",
             "stars_stream_goal": "STREAM"}


def attention_scenarios(manifest: str | Path) -> tuple[set[str], dict]:
    """Attention-check scenario ids and, per scenario, the model of the replay (correct) clip."""
    m = json.loads(Path(manifest).read_text())
    ids = {s["scenario_id"] for s in m["scenarios"] if s.get("attention_check")}
    return ids, {s: "ground_truth" for s in ids}


def attention_report(df: pd.DataFrame, ids: set[str]) -> tuple[pd.DataFrame, dict]:
    """Per participant: attention-check trials answered and passed (chose the replay clip over the degraded one)."""
    a = df[(df["status"] == "completed") & df["scenario_id"].isin(ids)].copy()
    chosen = np.where(a["choice"] == "A", a["model_a"], np.where(a["choice"] == "B", a["model_b"], ""))
    a["passed"] = chosen == "ground_truth"
    per = a.groupby("participant_id")["passed"].agg(["count", "sum"]).rename(columns={"count": "checks", "sum": "passed"})
    per["all_passed"] = per["passed"] == per["checks"]
    summ = {"attention_trials": int(len(a)), "attention_trial_pass_rate": float(a["passed"].mean()) if len(a) else float("nan"),
            "participants_with_checks": int(len(per)),
            "participant_pass_rate": float(per["all_passed"].mean()) if len(per) else float("nan")}
    return per.reset_index(), summ


def win_rate_matrix(df: pd.DataFrame, models: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Row-over-column preference (%) = (wins + 0.5 ties) / (wins + losses + ties); "neither" excluded. And the
    number of judgments per cell."""
    d = df[df["choice"].isin(["A", "B", "equal"])]
    W = pd.DataFrame(0.0, index=models, columns=models)
    N = pd.DataFrame(0, index=models, columns=models)
    for a, b, c in zip(d["model_a"], d["model_b"], d["choice"]):
        if a not in models or b not in models:
            continue
        N.loc[a, b] += 1
        N.loc[b, a] += 1
        if c == "A":
            W.loc[a, b] += 1
        elif c == "B":
            W.loc[b, a] += 1
        else:
            W.loc[a, b] += 0.5
            W.loc[b, a] += 0.5
    with np.errstate(invalid="ignore", divide="ignore"):
        R = 100 * W / N.replace(0, np.nan)
    return R, N


def bt_anchored(df: pd.DataFrame, B: int, rng, anchor: str = "ground_truth") -> pd.DataFrame:
    """Bradley-Terry log-strengths relative to ``anchor`` (= 0), 95% participant-cluster bootstrap CIs."""
    point = bradley_terry(df)
    point = point - point.get(anchor, 0.0)
    pids = df["participant_id"].unique()
    groups = {p: g for p, g in df.groupby("participant_id")}
    boots = []
    for _ in range(B):
        sample = rng.choice(pids, size=len(pids), replace=True)
        b = bradley_terry(pd.concat([groups[p] for p in sample])).reindex(point.index)
        boots.append(b - b.get(anchor, np.nan))
    out = pd.DataFrame({"model": point.index, "bt_score": point.values})
    if boots:
        bm = pd.concat(boots, axis=1).values
        out["ci_lo"] = np.nanpercentile(bm, 2.5, axis=1)
        out["ci_hi"] = np.nanpercentile(bm, 97.5, axis=1)
    return out


def metric_correlations(bt: pd.DataFrame, model_metrics: pd.DataFrame) -> pd.DataFrame:
    """Spearman rho and Kendall tau (with p-values) between each automated metric (one value per model, e.g. the
    Table 3 rows) and the Bradley-Terry score, over the models present in both."""
    from scipy import stats

    m = model_metrics.set_index("model")
    s = bt.set_index("model")["bt_score"]
    rows = []
    for metric in [c for c in m.columns if c not in ("label",)]:
        common = [k for k in s.index if k in m.index and np.isfinite(m.loc[k, metric])]
        if len(common) < 3:
            rows.append({"metric": metric, "n_models": len(common), "spearman_rho": np.nan, "spearman_p": np.nan,
                         "kendall_tau": np.nan, "kendall_p": np.nan})
            continue
        x, y = m.loc[common, metric].astype(float).values, s.loc[common].values
        rho, rp = stats.spearmanr(x, y)
        tau, tp = stats.kendalltau(x, y)
        rows.append({"metric": metric, "n_models": len(common), "spearman_rho": rho, "spearman_p": rp,
                     "kendall_tau": tau, "kendall_p": tp})
    return pd.DataFrame(rows)


def _f(x, fmt="{:.1f}"):
    return "TBD" if x is None or (isinstance(x, float) and not np.isfinite(x)) else fmt.format(x)


def table4(export: str | None, manifest: str, out: str, model_metrics: str | None = None, bt_boot: int = 2000,
           seed: int = 0, exclude_failed: bool = True) -> str:
    """Table 4 of the paper (preference study) as Markdown + booktabs LaTeX (``table4.md`` / ``table4.tex``) and CSVs.
    Without an export (no labels yet), every numeric cell is TBD; the media counts are filled from the manifest."""
    outd = Path(out)
    outd.mkdir(parents=True, exist_ok=True)
    man = json.loads(Path(manifest).read_text())
    att_ids, _ = attention_scenarios(manifest)
    main = [s for s in man["scenarios"] if not s.get("attention_check")]
    count = lambda pred: sum(len(s["clips"]) for s in main if pred(s))
    media = {"scenarios_ethucy": sum(s.get("source_set") == "ethucy" for s in main),
             "scenarios_steps": sum(s.get("source_set") == "steps" for s in main),
             "clips_ethucy": count(lambda s: s.get("source_set") == "ethucy"),
             "clips_steps": count(lambda s: s.get("source_set") == "steps"),
             "clip_duration_s": sorted({c["duration_s"] for s in man["scenarios"] for c in s["clips"]}),
             "attention_scenarios": len(att_ids),
             "attention_clips": sum(len(s["clips"]) for s in man["scenarios"] if s.get("attention_check"))}
    models = list(T4_MODELS)
    res = {"media": media, "participants": None, "judgments": None, "attention": {}, "excluded_participants": 0}
    R = N = bt = cor = None
    rng = np.random.default_rng(seed)
    if export:
        df = load(export)
        df = df[df["status"] == "completed"]
        per, res["attention"] = attention_report(df, att_ids)
        per.to_csv(outd / "attention_by_participant.csv", index=False)
        if exclude_failed and len(per):
            bad = set(per.loc[~per["all_passed"], "participant_id"])
            res["excluded_participants"] = len(bad)
            df = df[~df["participant_id"].isin(bad)]
        df = df[~df["scenario_id"].isin(att_ids)]
        res["participants"], res["judgments"] = int(df["participant_id"].nunique()), int(len(df))
        R, N = win_rate_matrix(df, models)
        R.to_csv(outd / "win_rate_matrix.csv")
        N.to_csv(outd / "win_rate_counts.csv")
        bt = bt_anchored(df, bt_boot, rng)
        bt.to_csv(outd / "bradley_terry_anchored.csv", index=False)
        if model_metrics:
            cor = metric_correlations(bt, pd.read_csv(model_metrics))
            cor.to_csv(outd / "metric_bt_correlations.csv", index=False)
    elif model_metrics:
        mm = pd.read_csv(model_metrics)
        cor = pd.DataFrame({"metric": [c for c in mm.columns if c not in ("model", "label")]})
    lab = [T4_MODELS[m] for m in models]
    md = ["**Study media and participation**", "", "| Item | Value |", "|---|---|",
          f"| Scenarios (ETH/UCY / STEPS) | {media['scenarios_ethucy']} / {media['scenarios_steps']} |",
          f"| Clips (ETH/UCY / STEPS) | {media['clips_ethucy']} / {media['clips_steps']} |",
          f"| Clip duration (s) | {', '.join(f'{d:g}' for d in media['clip_duration_s'])} |",
          f"| Attention-check scenarios / clips | {media['attention_scenarios']} / {media['attention_clips']} |",
          f"| Participants (after attention exclusion) | {_f(res['participants'], '{:d}') if res['participants'] is not None else 'TBD'} |",
          f"| Pairwise judgments (excl. attention checks) | {res['judgments'] if res['judgments'] is not None else 'TBD'} |",
          f"| Attention-check pass rate, participants (%) | {_f(100 * res['attention'].get('participant_pass_rate', float('nan')))} |",
          f"| Attention-check pass rate, trials (%) | {_f(100 * res['attention'].get('attention_trial_pass_rate', float('nan')))} |",
          "", "**Pairwise win rate (%), row preferred over column (ties count half; 'neither' excluded)**", "",
          "| | " + " | ".join(lab) + " |", "|---|" + "---|" * len(lab)]
    for i, m in enumerate(models):
        cells = ["–" if m == o else (_f(R.loc[m, o]) if R is not None else "TBD") for o in models]
        md.append(f"| {lab[i]} | " + " | ".join(cells) + " |")
    md += ["", "**Bradley–Terry score (log-strength, Replay = 0), 95% participant-bootstrap CI**", "",
           "| Model | BT score | 95% CI |", "|---|---|---|"]
    for m in models:
        if bt is not None and m in set(bt.model):
            r = bt.set_index("model").loc[m]
            md.append(f"| {T4_MODELS[m]} | {r.bt_score:.2f} | [{r.get('ci_lo', np.nan):.2f}, {r.get('ci_hi', np.nan):.2f}] |")
        else:
            md.append(f"| {T4_MODELS[m]} | {'0 (anchor)' if m == 'ground_truth' else 'TBD'} | {'–' if m == 'ground_truth' else 'TBD'} |")
    md += ["", "**Automated metric vs Bradley–Terry score (across models)**", "",
           "| Metric | Spearman ρ | p | Kendall τ | p |", "|---|---|---|---|---|"]
    for _, r in (cor if cor is not None else pd.DataFrame(columns=["metric"])).iterrows():
        g = lambda k: _f(r.get(k, np.nan), "{:.2f}") if k in r else "TBD"
        md.append(f"| {r['metric']} | {g('spearman_rho')} | {g('spearman_p')} | {g('kendall_tau')} | {g('kendall_p')} |")
    text = "\n".join(md) + "\n"
    (outd / "table4.md").write_text(text)
    (outd / "table4.tex").write_text(_booktabs(text))
    (outd / "table4.json").write_text(json.dumps(res, indent=1, default=float))
    return text


def _booktabs(md: str) -> str:
    """Markdown tables of ``md`` -> booktabs tabulars (one per table, preceded by its bold caption line)."""
    out, cap, rows = [], None, []
    esc = lambda s: s.replace("%", r"\%").replace("&", r"\&").replace("_", r"\_").replace("–", "--").replace("ρ", r"$\rho$").replace("τ", r"$\tau$")

    def flush():
        if rows:
            n = len(rows[0])
            out.append(f"% {esc(cap or '')}\n\\begin{{tabular}}{{l{'r' * (n - 1)}}}\n\\toprule")
            out.append(" & ".join(esc(c) for c in rows[0]) + r" \\" + "\n\\midrule")
            out.extend(" & ".join(esc(c) for c in r) + r" \\" for r in rows[1:])
            out.append("\\bottomrule\n\\end{tabular}\n")
            rows.clear()
    for line in md.splitlines():
        if line.startswith("**"):
            flush()
            cap = line.strip("*")
        elif line.startswith("|") and not set(line) <= set("|-: "):
            rows.append([c.strip() for c in line.strip("|").split("|")])
        elif not line.strip():
            continue
    flush()
    return "\n".join(out)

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
    ap.add_argument("--table4-manifest", help="study_v1 manifest: write Table 4 (table4.md/.tex) instead of the "
                    "default analysis; the export may be '-' (no labels yet: numeric cells TBD)")
    ap.add_argument("--model-metrics", help="model,<metric>... (one row per model, e.g. study_v1/model_metrics.csv)")
    ap.add_argument("--keep-failed-attention", action="store_true", help="Table 4: keep participants who failed a check")
    a = ap.parse_args(argv)
    if a.table4_manifest:
        print(table4(None if a.export == "-" else a.export, a.table4_manifest, a.out, a.model_metrics, a.bt_boot * 10,
                     a.seed, not a.keep_failed_attention))
        return 0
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
