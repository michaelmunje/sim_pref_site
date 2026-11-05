import copy

from app.manifest import validate_manifest
from conftest import make_manifest, write


def errs(rep):
    return " | ".join(e["message"] for e in rep.as_dict()["errors"])


def test_valid_manifest(manifest):
    path, _ = manifest
    rep = validate_manifest(path, probe=False)
    assert rep.ok, rep.as_dict()
    assert rep.n_scenarios == 6 and rep.n_clips == 42


def test_schema_version_rejected(tmp_path, manifest):
    path, m = manifest
    m = copy.deepcopy(m); m["schema_version"] = "2.0"
    rep = validate_manifest(write(path.parent, m, "bad.json"), probe=False)
    assert rep.fatal and "schema_version" in errs(rep)
    m["schema_version"] = "1.3"  # additive minor versions accepted
    assert validate_manifest(write(path.parent, m, "ok.json"), probe=False).ok


def test_bad_study_type_and_json(tmp_path, manifest):
    path, m = manifest
    m = copy.deepcopy(m); m["study_type"] = "mixed"
    assert validate_manifest(write(path.parent, m, "b.json"), probe=False).fatal
    (path.parent / "x.json").write_text("{not json")
    assert validate_manifest(path.parent / "x.json", probe=False).fatal
    assert validate_manifest(path.parent / "missing.json", probe=False).fatal


def test_init_hash_mismatch_invalidates_clip(manifest):
    path, m = manifest
    m = copy.deepcopy(m)
    bad = m["scenarios"][0]["clips"][2]
    bad["init_hash"] = "sha256:other"
    rep = validate_manifest(write(path.parent, m, "b.json"), probe=False)
    assert not rep.ok and not rep.fatal
    assert bad["clip_id"] in rep.invalid_clips
    assert "init_hash" in errs(rep)
    assert len(rep.usable_scenarios()) == 6  # rest of scenario still usable


def test_render_hash_mismatch(manifest):
    path, m = manifest
    m = copy.deepcopy(m)
    m["scenarios"][1]["clips"][0]["render_config_hash"] = "sha256:different"
    rep = validate_manifest(write(path.parent, m, "b.json"), probe=False)
    assert m["scenarios"][1]["clips"][0]["clip_id"] in rep.invalid_clips
    assert "render_config_hash" in errs(rep)


def test_duration_or_fps_mismatch_invalidates_scenario(manifest):
    path, m = manifest
    m = copy.deepcopy(m)
    m["scenarios"][2]["clips"][0]["duration_s"] = 6.0
    rep = validate_manifest(write(path.parent, m, "b.json"), probe=False)
    assert m["scenarios"][2]["scenario_id"] in rep.invalid_scenarios
    assert len(rep.usable_scenarios()) == 5
    m2 = copy.deepcopy(manifest[1]); m2["scenarios"][0]["clips"][0]["fps"] = 10
    rep2 = validate_manifest(write(path.parent, m2, "c.json"), probe=False)
    assert "fps" in errs(rep2)


def test_missing_file_and_model_in_name(manifest):
    path, m = manifest
    m = copy.deepcopy(m)
    m["scenarios"][0]["clips"][0]["mp4"] = "clips/does_not_exist.mp4"
    c = m["scenarios"][0]["clips"][1]
    (path.parent / "clips" / f"{c['model']}_x.mp4").write_bytes(b"x")
    c["mp4"] = f"clips/{c['model']}_x.mp4"
    m["scenarios"][0]["clips"][2]["mp4"] = "../../etc/passwd"
    rep = validate_manifest(write(path.parent, m, "b.json"), probe=False)
    e = errs(rep)
    assert "missing or empty" in e and "model name" in e and "escapes" in e


def test_duplicate_clip_id_and_counterfactual_mixing(manifest):
    path, m = manifest
    m = copy.deepcopy(m)
    m["scenarios"][1]["clips"][0]["clip_id"] = m["scenarios"][0]["clips"][0]["clip_id"]
    m["scenarios"][3]["counterfactual"] = {"removed_agent_ids": [3]}
    rep = validate_manifest(write(path.parent, m, "b.json"), probe=False)
    e = errs(rep)
    assert "duplicate clip_id" in e and "mixed" in e


def test_counterfactual_manifest_valid(tmp_path):
    p, _ = make_manifest(tmp_path / "cf", n_scen=3, study_type="counterfactual",
                         models=["stars_steps", "cv", "sfm"])
    assert validate_manifest(p, probe=False).ok


def test_scenario_with_single_model_rejected(tmp_path):
    p, _ = make_manifest(tmp_path / "one", n_scen=2, models=["stars_steps"])
    rep = validate_manifest(p, probe=False)
    assert len(rep.usable_scenarios()) == 0 and "fewer than two" in errs(rep)
