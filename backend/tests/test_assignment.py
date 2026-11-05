from collections import Counter

from app.assignment import ClipRef, ScenarioRef, assign_trials, candidate_keys
from conftest import MODELS


def refs(n_scen=6, models=MODELS):
    out, pk = [], 0
    for s in range(n_scen):
        clips = []
        for m in models:
            pk += 1
            clips.append(ClipRef(pk, m, 0))
        out.append(ScenarioRef(s + 1, f"sc{s}", tuple(clips)))
    return out


def test_deterministic():
    r = refs()
    a = assign_trials(r, study_seed=5, ordinal=3, n_trials=10)
    b = assign_trials(r, study_seed=5, ordinal=3, n_trials=10)
    c = assign_trials(r, study_seed=5, ordinal=4, n_trials=10)
    assert a == b and a != c


def test_only_stars_vs_baseline_by_default_same_scenario():
    r = refs()
    clip_model = {c.clip_pk: (c.model, s.scenario_pk) for s in r for c in s.clips}
    for t in assign_trials(r, study_seed=1, ordinal=0, n_trials=12):
        assert t.pair_type == "stars_vs_baseline"
        (ma, sa), (mb, sb) = clip_model[t.clip_a_pk], clip_model[t.clip_b_pk]
        assert sa == sb == t.scenario_pk
        assert (ma.startswith("stars_")) != (mb.startswith("stars_"))
        assert "ground_truth" not in (ma, mb)


def test_ground_truth_optional():
    keys = candidate_keys(refs(), include_ground_truth=True)
    types = {k for k in keys}
    assert ("stars_steps", "ground_truth") in types and ("sfm", "ground_truth") in types
    assert ("stars_steps", "ground_truth") not in candidate_keys(refs(), False)


def test_side_counterbalanced_within_participant():
    for ordinal in range(20):
        plan = assign_trials(refs(), study_seed=2, ordinal=ordinal, n_trials=12)
        sides = Counter(t.focal_side for t in plan)
        assert sides["A"] == sides["B"] == 6
    # odd T: odd trial alternates by parity -> balanced across two participants
    s = Counter()
    for ordinal in range(2):
        s.update(t.focal_side for t in assign_trials(refs(), study_seed=2, ordinal=ordinal, n_trials=7))
    assert s["A"] == s["B"] == 7


def test_scenario_cap_and_no_duplicate_pairs():
    for ordinal in range(10):
        plan = assign_trials(refs(), study_seed=3, ordinal=ordinal, n_trials=12,
                             max_repeats_per_scenario=2)
        per = Counter(t.scenario_pk for t in plan)
        assert max(per.values()) <= 2
        assert len(plan) == 12
        assert len({(t.scenario_pk, frozenset((t.model_a, t.model_b))) for t in plan}) == 12


def test_balance_across_methods_and_scenarios():
    r = refs()
    keys, scen, side_by_key = Counter(), Counter(), Counter()
    for ordinal in range(80):
        for t in assign_trials(r, study_seed=4, ordinal=ordinal, n_trials=12):
            fk = frozenset((t.model_a, t.model_b))
            keys[fk] += 1
            scen[t.scenario_pk] += 1
    # 8 stars-vs-baseline keys, 960 trials -> 120 each; allow small deviation
    assert len(keys) == 8
    assert max(keys.values()) - min(keys.values()) <= 0.05 * 120, keys
    assert max(scen.values()) - min(scen.values()) <= 0.15 * 160, scen


def test_request_more_trials_than_possible_is_capped():
    plan = assign_trials(refs(n_scen=2), study_seed=0, ordinal=0, n_trials=50,
                         max_repeats_per_scenario=3)
    assert len(plan) == 6


def test_exact_study_wide_balance_documented_in_readme():
    keys, scen = Counter(), Counter()
    for ordinal in range(60):
        for t in assign_trials(refs(), study_seed=4, ordinal=ordinal, n_trials=12):
            keys[frozenset((t.model_a, t.model_b))] += 1
            scen[t.scenario_pk] += 1
    assert set(keys.values()) == {90} and set(scen.values()) == {120}
