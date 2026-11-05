"""Deterministic, balanced trial assignment.

ASSIGNMENT_VERSION identifies the algorithm; it is stored with every session so results remain
reproducible if the algorithm changes.

Algorithm ("as-v1"):
 1. Candidate comparisons per scenario (all models within ONE scenario, same init state):
      * stars_vs_baseline: every model starting with "stars_" x every baseline (cv, goal_straight,
        sfm, orca) present in the scenario;
      * optional (include_ground_truth): stars_vs_gt and baseline_vs_gt.
    A comparison key is the unordered model pair, e.g. ("stars_steps", "sfm").
 2. Study-level orderings derived from study_seed: a *key cycle* (seeded shuffle of comparison
    keys; each stars_vs_baseline key appears round(1/gt_weight) times per cycle for every
    appearance of a ground-truth key) and a seeded *scenario permutation*.
 3. Participant k (0-based ordinal in the study, T = trials per participant) reads the key cycle
    from offset k*T, so consecutive participants tile the cycle and keys stay balanced study-wide.
    Each key is paired with the next scenario of the permutation (read from offset k*T + k) that
    contains both models, has not been used with that key by this participant, and is below
    max_repeats_per_scenario. Scenarios are therefore balanced as well, and the +k shift varies
    which key meets which scenario across participants.
 4. Within a participant, trial order is shuffled and the left/right side of the focal model
    (the STARS model, or the baseline in baseline_vs_gt) is counterbalanced: exactly floor(T/2) or
    ceil(T/2) trials on each side, with the odd one alternating by participant parity.
    If several clips (seeds) exist for one model in a scenario, one is picked at random.
All randomness comes from random.Random seeded by (study_seed, ordinal): fully deterministic.
"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from typing import Iterable

from .manifest import BASELINES, GROUND_TRUTH, is_stars

ASSIGNMENT_VERSION = "as-v1"


@dataclass(frozen=True)
class ClipRef:
    clip_pk: int
    model: str
    seed: int | None = None


@dataclass(frozen=True)
class ScenarioRef:
    scenario_pk: int
    scenario_id: str
    clips: tuple[ClipRef, ...]


@dataclass(frozen=True)
class PlannedTrial:
    position: int
    scenario_pk: int
    scenario_id: str
    clip_a_pk: int  # left / "Simulation A"
    clip_b_pk: int  # right / "Simulation B"
    model_a: str
    model_b: str
    pair_type: str
    focal_side: str  # "A" | "B": side of the focal model


def derive_seed(*parts) -> int:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return int(h[:8], 16)  # fits a signed 32-bit-safe int column after masking


def pair_type_of(m1: str, m2: str) -> str | None:
    """Return the pair type for an (unordered) model pair, or None if it is not a study pair."""
    a, b = sorted([m1, m2], key=lambda m: (not is_stars(m), m != GROUND_TRUTH, m))
    if is_stars(a) and b in BASELINES:
        return "stars_vs_baseline"
    if is_stars(a) and b == GROUND_TRUTH:
        return "stars_vs_gt"
    if a == GROUND_TRUTH and b in BASELINES:
        return "baseline_vs_gt"
    return None


def focal_and_other(m1: str, m2: str) -> tuple[str, str]:
    """Focal model = STARS model if present, else the baseline (vs ground truth)."""
    if is_stars(m1) and not is_stars(m2):
        return m1, m2
    if is_stars(m2) and not is_stars(m1):
        return m2, m1
    if m1 == GROUND_TRUTH:
        return m2, m1
    return m1, m2


def candidate_keys(
    scenarios: Iterable[ScenarioRef], include_ground_truth: bool
) -> dict[tuple[str, str], list[ScenarioRef]]:
    keys: dict[tuple[str, str], list[ScenarioRef]] = {}
    for s in scenarios:
        models = sorted({c.model for c in s.clips})
        for i, m1 in enumerate(models):
            for m2 in models[i + 1:]:
                pt = pair_type_of(m1, m2)
                if pt is None or (pt != "stars_vs_baseline" and not include_ground_truth):
                    continue
                keys.setdefault(focal_and_other(m1, m2), []).append(s)
    return keys


def key_cycle(keys: dict, study_seed: int, gt_weight: float = 0.5) -> list[tuple[str, str]]:
    """Study-level cycle of comparison keys. stars_vs_baseline keys appear round(1/gt_weight)
    times per cycle for each appearance of a ground-truth key (default 2:1)."""
    rng = random.Random(derive_seed("keys", study_seed))
    main = sorted(k for k in keys if pair_type_of(*k) == "stars_vs_baseline")
    gt = sorted(k for k in keys if pair_type_of(*k) != "stars_vs_baseline")
    rng.shuffle(main)
    rng.shuffle(gt)
    reps = max(1, round(1.0 / gt_weight)) if gt else 1
    cyc = []
    for r in range(reps):
        cyc += main
        if r == 0:
            cyc += gt
    return cyc


def assign_trials(
    scenarios: list[ScenarioRef],
    *,
    study_seed: int,
    ordinal: int,
    n_trials: int,
    include_ground_truth: bool = False,
    max_repeats_per_scenario: int = 2,
    gt_weight: float = 0.5,
) -> list[PlannedTrial]:
    keys = candidate_keys(scenarios, include_ground_truth)
    if not keys:
        raise ValueError("no valid comparisons available (need STARS + baseline clips per scenario)")
    n_unique = sum(len(v) for v in keys.values())
    n_scen = len({s.scenario_pk for s in scenarios})
    n = min(n_trials, n_unique, max_repeats_per_scenario * n_scen)
    rng = random.Random(derive_seed("participant", study_seed, ordinal))

    # Keys: participant k reads the study key cycle from offset k*T  -> exact balance over keys.
    cyc = key_cycle(keys, study_seed, gt_weight)
    # Scenarios: a study-level permutation, read cyclically from offset k*T + k.
    srng = random.Random(derive_seed("scenarios", study_seed))
    sperm = sorted({s.scenario_pk: s for s in scenarios}.values(), key=lambda s: s.scenario_id)
    srng.shuffle(sperm)
    S = len(sperm)
    supports = {k: {s.scenario_pk for s in v} for k, v in keys.items()}
    kptr = ordinal * n_trials
    sptr = ordinal * n_trials + ordinal
    chosen: list[tuple[tuple[str, str], ScenarioRef]] = []
    used: set[tuple] = set()
    per_scen: dict[int, int] = {}
    misses = 0
    while len(chosen) < n and misses < 2 * len(cyc) + 2:
        k = cyc[kptr % len(cyc)]
        kptr += 1
        pick = None
        for j in range(S):
            s = sperm[(sptr + j) % S]
            if (
                s.scenario_pk in supports[k]
                and (k, s.scenario_pk) not in used
                and per_scen.get(s.scenario_pk, 0) < max_repeats_per_scenario
            ):
                pick = s
                sptr += j + 1
                break
        if pick is None:
            misses += 1
            continue
        chosen.append((k, pick))
        used.add((k, pick.scenario_pk))
        per_scen[pick.scenario_pk] = per_scen.get(pick.scenario_pk, 0) + 1

    rng.shuffle(chosen)
    sides = ["A"] * (len(chosen) // 2) + ["B"] * (len(chosen) // 2)
    if len(chosen) % 2:
        sides.append("A" if ordinal % 2 == 0 else "B")
    rng.shuffle(sides)

    out = []
    for pos, ((focal, other), s) in enumerate(chosen):
        fc = rng.choice(sorted([c for c in s.clips if c.model == focal], key=lambda c: c.clip_pk))
        oc = rng.choice(sorted([c for c in s.clips if c.model == other], key=lambda c: c.clip_pk))
        side = sides[pos]
        a, b = (fc, oc) if side == "A" else (oc, fc)
        out.append(
            PlannedTrial(
                position=pos, scenario_pk=s.scenario_pk, scenario_id=s.scenario_id,
                clip_a_pk=a.clip_pk, clip_b_pk=b.clip_pk, model_a=a.model, model_b=b.model,
                pair_type=pair_type_of(focal, other), focal_side=side,
            )
        )
    return out
