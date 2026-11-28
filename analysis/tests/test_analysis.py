import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze  # noqa: E402


def synth(n_part=40, n_scen=10, p_win=0.7, study_type="factual", seed=0, opps=("cv", "sfm")):
    rng = np.random.default_rng(seed)
    rows = []
    for p in range(n_part):
        for s in range(n_scen):
            for opp in opps:
                left_is_stars = rng.random() < 0.5
                u = rng.random()
                outcome = "win" if u < p_win else "loss" if u < 0.95 else "equal"
                if outcome == "equal":
                    choice = "equal"
                else:
                    stars_side = "A" if left_is_stars else "B"
                    choice = stars_side if outcome == "win" else ("B" if stars_side == "A" else "A")
                ma, mb = ("stars_steps", opp) if left_is_stars else (opp, "stars_steps")
                rows.append(dict(study_type=study_type, participant_id=f"p{p}", scenario_id=f"s{s}",
                                 dataset="eth" if s % 2 else "zara1", model_a=ma, model_b=mb,
                                 choice=choice, status="completed"))
    return pd.DataFrame(rows)


def test_outcome_mapping_and_rates():
    df = pd.DataFrame([
        dict(study_type="factual", participant_id="p", scenario_id="s", dataset="eth",
             model_a="stars_steps", model_b="cv", choice="A", status="completed"),
        dict(study_type="factual", participant_id="p", scenario_id="s", dataset="eth",
             model_a="cv", model_b="stars_steps", choice="A", status="completed"),
        dict(study_type="factual", participant_id="p", scenario_id="s", dataset="eth",
             model_a="cv", model_b="stars_steps", choice="equal", status="completed"),
        dict(study_type="factual", participant_id="p", scenario_id="s", dataset="eth",
             model_a="cv", model_b="stars_steps", choice="neither", status="completed"),
        dict(study_type="factual", participant_id="p", scenario_id="s", dataset="eth",
             model_a="cv", model_b="stars_steps", choice=None, status="skipped"),
        dict(study_type="factual", participant_id="p", scenario_id="s", dataset="eth",
             model_a="cv", model_b="ground_truth", choice="A", status="completed"),
    ])
    d = analyze.stars_frame(df)
    assert list(d["outcome"]) == ["win", "loss", "tie", "neither"]
    row = analyze.summarise(d, 0, np.random.default_rng(0))
    assert row["win_rate"] == 0.25 and row["neither_rate"] == 0.25
    assert row["decisive_win_rate"] == 0.5
    assert abs(row["pref_score"] - (1 + 0.5) / 3) < 1e-12


def test_bootstrap_cis_cover_and_twoway_is_widest():
    d = analyze.stars_frame(synth(p_win=0.7))
    row = analyze.summarise(d, 1000, np.random.default_rng(1))
    true_pref = (0.7 + 0.5 * 0.05) / 1.0
    for v in ("participant", "scenario", "twoway"):
        assert row[f"pref_score_ci_{v}_lo"] < row["pref_score"] < row[f"pref_score_ci_{v}_hi"]
    assert row["pref_score_ci_twoway_lo"] < true_pref < row["pref_score_ci_twoway_hi"]
    w = lambda v: row[f"pref_score_ci_{v}_hi"] - row[f"pref_score_ci_{v}_lo"]
    assert w("twoway") >= max(w("participant"), w("scenario")) * 0.9


def test_clustering_widens_ci():
    # strongly clustered by participant: each participant always picks the same side
    rows = []
    for p in range(20):
        win = p % 2 == 0
        for s in range(20):
            rows.append(dict(study_type="factual", participant_id=f"p{p}", scenario_id=f"s{s}",
                             dataset="eth", model_a="stars_steps", model_b="cv",
                             choice="A" if win else "B", status="completed"))
    d = analyze.stars_frame(pd.DataFrame(rows))
    r = analyze.summarise(d, 1000, np.random.default_rng(0))
    wp = r["pref_score_ci_participant_hi"] - r["pref_score_ci_participant_lo"]
    ws = r["pref_score_ci_scenario_hi"] - r["pref_score_ci_scenario_lo"]
    assert wp > 0.3 and ws < 0.05  # scenario resampling cannot see participant clustering


def test_bradley_terry_order_and_neither_excluded():
    df = synth(p_win=0.8, opps=("cv",))
    extra = df.iloc[:50].assign(choice="neither")
    bt = analyze.bradley_terry(pd.concat([df, extra]))
    bt2 = analyze.bradley_terry(df)
    assert bt["stars_steps"] > bt["cv"]
    assert np.allclose(bt.values, bt2.values)
    # p(win) implied ~ 0.8 + ties/2
    p = 1 / (1 + np.exp(bt["cv"] - bt["stars_steps"]))
    assert 0.75 < p < 0.9


def test_run_end_to_end_keeps_study_types_separate(tmp_path):
    df = pd.concat([synth(study_type="factual", p_win=0.7),
                    synth(study_type="counterfactual", p_win=0.3, seed=2)])
    exp = tmp_path / "export.csv"
    df.to_csv(exp, index=False)
    metrics = pd.DataFrame([dict(scenario_id=f"s{s}", model=m, ade=(0.5 if m.startswith("stars") else 0.5 + s / 10))
                            for s in range(10) for m in ("stars_steps", "cv", "sfm")])
    mp = tmp_path / "m.csv"
    metrics.to_csv(mp, index=False)
    res = analyze.run(str(exp), str(tmp_path / "out"), boot=200, bt=True, bt_boot=20, metrics_csv=str(mp))
    ov = pd.DataFrame(res["overall"])
    assert set(ov["study_type"]) == {"factual", "counterfactual"}
    f = ov[(ov.study_type == "factual") & (ov.opponent_model == "cv")].iloc[0]
    c = ov[(ov.study_type == "counterfactual") & (ov.opponent_model == "cv")].iloc[0]
    assert f["win_rate"] > 0.6 and c["win_rate"] < 0.4
    assert f["n"] == c["n"] == 400
    for name in ("outcomes_factual.png", "preference_counterfactual.png", "bradley_terry_factual.png",
                 "stars_vs_opponent_by_scenario.csv", "stars_by_participant.csv",
                 "stars_vs_opponent_by_dataset.csv", "ade_correlation.csv"):
        assert (tmp_path / "out" / name).is_file(), name
    assert "ade_correlation" in res


def test_table4_with_and_without_labels(tmp_path):
    import json
    models = list(analyze.T4_MODELS)
    sc = [{"scenario_id": f"s{i}", "source_set": "ethucy" if i < 3 else "steps", "attention_check": False,
           "clips": [{"model": m, "duration_s": 10.0} for m in models]} for i in range(5)]
    sc.append({"scenario_id": "ac0", "source_set": "ethucy", "attention_check": True,
               "clips": [{"model": "ground_truth", "duration_s": 10.0}, {"model": "attention_cv", "duration_s": 10.0}]})
    man = tmp_path / "m.json"
    man.write_text(json.dumps({"scenarios": sc}))
    rng = np.random.default_rng(0)
    rows = []
    for p in range(12):
        rows.append(dict(study_type="factual", participant_id=f"p{p}", scenario_id="ac0", model_a="ground_truth",
                         model_b="attention_cv", choice="B" if p == 0 else "A", status="completed"))
        for s in sc[:5]:
            a, b = rng.choice(models, 2, replace=False)
            rows.append(dict(study_type="factual", participant_id=f"p{p}", scenario_id=s["scenario_id"], model_a=a,
                             model_b=b, choice=rng.choice(["A", "B", "equal"]), status="completed"))
    exp = tmp_path / "e.csv"
    pd.DataFrame(rows).to_csv(exp, index=False)
    mm = tmp_path / "mm.csv"
    pd.DataFrame({"model": models, "ade_8s": [0, 1, 0.9, 1.2, 0.8]}).to_csv(mm, index=False)
    text = analyze.table4(str(exp), str(man), str(tmp_path / "o"), str(mm), bt_boot=20)
    res = json.loads((tmp_path / "o" / "table4.json").read_text())
    assert res["participants"] == 11 and res["excluded_participants"] == 1
    assert abs(res["attention"]["participant_pass_rate"] - 11 / 12) < 1e-9
    assert "Replay | 0.00" in text and (tmp_path / "o" / "table4.tex").exists()
    empty = analyze.table4(None, str(man), str(tmp_path / "o2"), str(mm))
    assert "TBD" in empty and "| 3 / 2 |" in empty
