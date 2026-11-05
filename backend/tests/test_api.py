import re
import csv
import io
import json
from pathlib import Path

from conftest import ALL_MODEL_NAMES, H, make_manifest

PRIVATE_KEYS = {"model", "model_a", "model_b", "pair_type", "mp4_path", "stars_side", "seed"}


def walk(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield ("key", k)
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)
    elif isinstance(obj, str):
        yield ("val", obj)


def assert_blind(payload):
    for kind, s in walk(payload):
        if kind == "key":
            assert s not in PRIVATE_KEYS, f"private key {s!r} leaked"
        else:
            assert s not in ALL_MODEL_NAMES, f"model name {s!r} leaked"
            for name in ("stars_", "ground_truth", "goal_straight", "/clips/", ".mp4\""):
                assert name not in s or s.startswith("/media/"), f"{name!r} leaked in {s!r}"


def start(client, study="s1"):
    r = client.post("/api/sessions", json={"study_id": study, "consent": True})
    assert r.status_code == 200, r.text
    return r.json()


def answer(client, st, choice="A", **kw):
    t = st["trial"]
    body = {"choice": choice, "played_a": True, "played_b": True, "replay_count": 1,
            "client_duration_ms": 9000} | kw
    return client.post(f"/api/sessions/{st['session_id']}/trials/{t['trial_id']}/response", json=body)


def test_admin_requires_token(client):
    assert client.get("/api/admin/studies").status_code == 401
    assert client.get("/api/admin/studies", headers={"X-Admin-Token": "wrong"}).status_code == 401
    assert client.get("/api/admin/studies", headers=H()).status_code == 200


def test_import_rejects_invalid_with_clear_errors(client, tmp_path):
    p, m = make_manifest(tmp_path / "bad")
    m["scenarios"][0]["clips"][0]["init_hash"] = "sha256:nope"
    p.write_text(json.dumps(m))
    r = client.post("/api/admin/manifests/import", headers=H(), json={"manifest_path": str(p), "probe": False})
    assert r.status_code == 422
    assert any("init_hash" in e["message"] for e in r.json()["report"]["errors"])
    r = client.post("/api/admin/manifests/import", headers=H(),
                    json={"manifest_path": str(p), "probe": False, "allow_partial": True})
    assert r.status_code == 200
    sets = client.get("/api/admin/media_sets", headers=H()).json()
    assert sets[0]["clips_per_model"]["ground_truth"] == 5  # excluded clip
    # re-import of the same manifest is refused
    r = client.post("/api/admin/manifests/import", headers=H(),
                    json={"manifest_path": str(p), "probe": False, "allow_partial": True})
    assert r.status_code == 422 and "already imported" in r.json()["detail"]


def test_consent_required_and_disabled_study(client, study):
    assert client.post("/api/sessions", json={"study_id": study, "consent": False}).status_code == 400
    client.patch(f"/api/admin/studies/{study}", headers=H(), json={"enabled": False})
    assert client.post("/api/sessions", json={"study_id": study, "consent": True}).status_code == 403
    assert client.post("/api/sessions", json={"study_id": "nope", "consent": True}).status_code == 404


def test_full_flow_blind_persisted_and_complete(client, study):
    pub = client.get(f"/api/studies/{study}").json()
    assert_blind(pub)
    st = start(client)
    assert_blind(st)
    assert st["n_trials"] == 8 and st["n_done"] == 0
    seen = []
    while not st["completed"]:
        t = st["trial"]
        assert t["clip_a"]["url"] == f"/media/{t['clip_a']['clip_id']}.mp4"
        seen.append(t["trial_id"])
        r = answer(client, st, choice=["A", "B", "equal", "neither"][len(seen) % 4])
        assert r.status_code == 200, r.text
        st = r.json()
        assert_blind(st)
    assert len(set(seen)) == 8 and st["n_done"] == 8
    stats = client.get(f"/api/admin/studies/{study}/stats", headers=H()).json()
    assert stats["n_completed"] == 1 and stats["n_responses"] == 8 and stats["n_incomplete"] == 0
    assert stats["focal_side_balance"] == {"A": 4, "B": 4}


def test_media_served_by_clip_id_without_private_info(client, study, manifest):
    st = start(client)
    url = st["trial"]["clip_a"]["url"]
    r = client.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert "content-disposition" not in r.headers
    r = client.get(url, headers={"Range": "bytes=0-3"})
    assert r.status_code == 206 and len(r.content) == 4
    assert client.get("/media/c_unknown.mp4").status_code == 404


def test_duplicate_submission_and_order(client, study):
    st = start(client)
    first = st["trial"]
    r1 = answer(client, st)
    assert r1.status_code == 200
    r2 = answer(client, st, choice="B")  # same trial again (double click / retry)
    assert r2.status_code == 409
    assert r2.json()["state"]["n_done"] == 1
    st2 = r1.json()
    # answering a later trial out of order is refused
    sess = client.get(f"/api/sessions/{st['session_id']}").json()
    rows = client.get(f"/api/admin/studies/{study}/export.json?include_pending=true", headers=H()).json()["responses"]
    later = [r for r in rows if r["trial_position"] == 3][0]["trial_id"]
    r3 = client.post(f"/api/sessions/{st['session_id']}/trials/{later}/response",
                     json={"choice": "A", "played_a": True, "played_b": True})
    assert r3.status_code == 409
    exp = client.get(f"/api/admin/studies/{study}/export.json", headers=H()).json()
    assert exp["n_rows"] == 1 and exp["responses"][0]["trial_id"] == first["trial_id"]
    assert exp["responses"][0]["choice"] == "A"
    assert sess["trial"]["trial_id"] == st2["trial"]["trial_id"]


def test_must_play_both_before_answering_and_skip(client, study):
    st = start(client)
    r = answer(client, st, played_b=False)
    assert r.status_code == 422
    t = st["trial"]
    r = client.post(f"/api/sessions/{st['session_id']}/trials/{t['trial_id']}/response",
                    json={"skipped": True, "skip_reason": "video failed"})
    assert r.status_code == 200 and r.json()["n_done"] == 1
    row = client.get(f"/api/admin/studies/{study}/export.json", headers=H()).json()["responses"][0]
    assert row["status"] == "skipped" and row["choice"] is None and row["skip_reason"] == "video failed"


def test_refresh_resume(client, study):
    st = start(client)
    answer(client, st)
    # "refresh": the client only has the stored session id
    r1 = client.get(f"/api/sessions/{st['session_id']}").json()
    r2 = client.get(f"/api/sessions/{st['session_id']}").json()
    assert r1["trial"]["trial_id"] == r2["trial"]["trial_id"] and r1["n_done"] == 1
    assert_blind(r1)
    assert client.get("/api/sessions/doesnotexist").status_code == 404
    # a second participant gets a different (but deterministic) plan
    other = start(client)
    assert other["session_id"] != st["session_id"]


def test_export_correctness(client, study, manifest):
    _, m = manifest
    truth = {c["clip_id"]: (c["model"], s["scenario_id"], s["dataset"]) for s in m["scenarios"] for c in s["clips"]}
    for _ in range(3):
        st = start(client)
        i = 0
        while not st["completed"]:
            st = answer(client, st, choice=["A", "B", "equal", "neither"][i % 4]).json()
            i += 1
    rows_json = client.get(f"/api/admin/studies/{study}/export.json", headers=H()).json()["responses"]
    text = client.get(f"/api/admin/studies/{study}/export.csv", headers=H()).text
    rows_csv = list(csv.DictReader(io.StringIO(text)))
    assert len(rows_json) == len(rows_csv) == 24
    required = {"participant_id", "session_id", "study_id", "study_version", "trial_id", "scenario_id",
                "clip_a_id", "clip_b_id", "model_a", "model_b", "left_model", "right_model", "choice",
                "trial_first_shown_at", "submitted_at", "replay_count", "client_duration_ms",
                "server_duration_ms", "status", "assignment_seed", "assignment_version", "study_type"}
    assert required <= set(rows_csv[0])
    for r in rows_json:
        ma, sa, ds = truth[r["clip_a_id"]]
        mb, sb, _ = truth[r["clip_b_id"]]
        assert (r["model_a"], r["model_b"], r["scenario_id"], r["dataset"]) == (ma, mb, sa, ds)
        assert sa == sb
        assert r["left_model"] == ma and r["right_model"] == mb
        exp = {"A": ma, "B": mb}.get(r["choice"])
        assert r["chosen_model"] == exp
        if r["choice"] in ("A", "B"):
            assert r["stars_outcome"] == ("win" if exp.startswith("stars_") else "loss")
        assert r["stars_outcome"] == {"equal": "tie", "neither": "neither"}.get(r["choice"], r["stars_outcome"])
        assert r["replay_count"] == 1 and r["client_duration_ms"] == 9000
        assert len(r["session_id"]) == 12  # truncated: export never contains a usable resume token
    assert client.get(f"/api/admin/studies/{study}/export.csv").status_code == 401


def test_built_frontend_has_no_model_names(client):
    r = client.get("/study/s1")
    if r.status_code == 503:
        import pytest
        pytest.skip("frontend not built")
    assert r.status_code == 200 and "<div id=\"root\">" in r.text
    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    for f in list(dist.rglob("*.js")) + list(dist.rglob("*.html")):
        txt = f.read_text(errors="ignore")
        for name in ALL_MODEL_NAMES:
            assert f'"{name}"' not in txt and f"'{name}'" not in txt, (f, name)
        assert "stars_" not in txt
        assert re.search(r"(?<!include_)ground_truth", txt) is None


def test_study_types_kept_separate(client, tmp_path, study):
    p, _ = make_manifest(tmp_path / "cf", n_scen=3, study_type="counterfactual",
                         models=["stars_steps", "cv", "sfm", "orca"])
    ms = client.post("/api/admin/manifests/import", headers=H(), json={"manifest_path": str(p), "probe": False}).json()["media_set_id"]
    s = client.post("/api/admin/studies", headers=H(), json={"study_id": "cf1", "title": "CF", "media_set_id": ms,
                                                            "trials_per_participant": 4, "enabled": True}).json()
    assert s["study_type"] == "counterfactual"
    st = start(client, "cf1")
    while not st["completed"]:
        st = answer(client, st).json()
    rows = client.get("/api/admin/studies/cf1/export.json", headers=H()).json()["responses"]
    assert {r["study_type"] for r in rows} == {"counterfactual"}
    assert client.get(f"/api/admin/studies/{study}/export.json", headers=H()).json()["n_rows"] == 0
