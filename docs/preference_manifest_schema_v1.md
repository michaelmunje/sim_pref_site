# Preference-study media manifest, schema v1.0

Produced by the STARS evaluation (`results/<run>/preference_export/manifest.json`), consumed by
`stars-simulator-preference-study`. All paths are relative to the manifest's directory. Breaking
changes bump `schema_version`; additive fields are allowed within 1.x.

```json
{
  "schema_version": "1.0",
  "benchmark_run_id": "ethucy_2026-11-05_ab12cd3",
  "created_utc": "2026-11-05T19:00:00Z",
  "study_type": "factual",                  // "factual" | "counterfactual" (never mixed in one manifest)
  "render": {                               // identical for every clip in the manifest
    "width": 960, "height": 720, "fps": 12, "trail_s": 2.0,
    "show_goals": false, "show_ids": false, "background": "#ffffff",
    "render_config_hash": "sha256:..."      // hash of every rendering setting
  },
  "scenarios": [
    {
      "scenario_id": "eth-0412",            // stable, unique
      "dataset": "eth",                     // eth | hotel | univ | zara1 | zara2
      "recording": "seq_eth",
      "start_frame": 4120, "start_time_s": 164.8,
      "num_pedestrians": 9,
      "horizon_s": 8.0, "sim_dt": 0.4,
      "goal_rule": "last observed position in the continuous recording (oracle)",
      "bounds_m": [-2.0, -1.5, 14.0, 10.5], // xmin, ymin, xmax, ymax: same view for every clip
      "init_hash": "sha256:...",            // hash of initial states + goals + agent ids
      "counterfactual": null,               // or {"removed_agent_ids": [17]} for study_type counterfactual
      "clips": [
        {
          "clip_id": "c_7f3a91",            // opaque; the only id the participant-facing app may expose
          "model": "stars_steps",           // PRIVATE: never sent to participants
          "seed": 0,
          "mp4": "clips/c_7f3a91.mp4",      // primary study medium (H.264, yuv420p)
          "gif": "clips/c_7f3a91.gif",      // demo / publication only
          "duration_s": 8.0, "fps": 12,
          "init_hash": "sha256:...",        // must equal the scenario's
          "render_config_hash": "sha256:..."// must equal render.render_config_hash
        }
      ]
    }
  ]
}
```

Model names used by the evaluation: `ground_truth` (real replay), `stars_steps` (STEPS-only checkpoint,
zero-shot), `stars_pooled` (six-dataset checkpoint, in-domain), `stars_steps_goal` / `stars_pooled_goal`
(inference-time goal-steering adapter, if used), `cv`, `goal_straight`, `sfm`, `orca`.
Clip files are named by `clip_id` only, never by model. Media must carry no model labels.
