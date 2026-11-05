import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { storeGet, storeSet } from "./logic";

// The admin view renders whatever the admin API returns; no model names are hard-coded here,
// so the participant bundle carries no model identities.

type Json = any;

export function AdminPage() {
  const [token, setToken] = useState(storeGet("prefstudy:admin") ?? "");
  const [tokenInput, setTokenInput] = useState(token);
  const [mediaSets, setMediaSets] = useState<Json[]>([]);
  const [studies, setStudies] = useState<Json[]>([]);
  const [stats, setStats] = useState<Record<string, Json>>({});
  const [msg, setMsg] = useState<string>("");
  const [report, setReport] = useState<Json>(null);
  const [path, setPath] = useState("");
  const [allowPartial, setAllowPartial] = useState(false);
  const [form, setForm] = useState({ study_id: "", title: "Pedestrian simulation realism", version: "1", media_set_id: "", trials_per_participant: 12, include_ground_truth: false, max_repeats_per_scenario: 2 });

  const call = useCallback(<T,>(p: string, init: RequestInit = {}) => api<T>(p, init, token), [token]);

  const refresh = useCallback(async () => {
    if (!token) return;
    try {
      const [ms, st] = await Promise.all([call<Json[]>("/api/admin/media_sets"), call<Json[]>("/api/admin/studies")]);
      setMediaSets(ms); setStudies(st);
      const s: Record<string, Json> = {};
      for (const x of st) s[x.study_id] = await call<Json>(`/api/admin/studies/${x.study_id}/stats`);
      setStats(s); setMsg("");
    } catch (e) { setMsg((e as Error).message); }
  }, [token, call]);
  useEffect(() => { void refresh(); }, [refresh]);

  if (!token) {
    return (
      <main className="page narrow"><h1>Admin</h1>
        <section className="card">
          <label>Admin token <input type="password" value={tokenInput} onChange={(e) => setTokenInput(e.target.value)} /></label>
          <button className="primary" onClick={() => { storeSet("prefstudy:admin", tokenInput); setToken(tokenInput); }}>Sign in</button>
        </section></main>
    );
  }

  const doManifest = async (action: "validate" | "import") => {
    setReport(null); setMsg("");
    try {
      const r = await call<Json>(`/api/admin/manifests/${action}`, { method: "POST", body: JSON.stringify({ manifest_path: path, allow_partial: allowPartial }) });
      setReport(r); setMsg(action === "import" ? `Imported as media set ${r.media_set_id}` : r.ok ? "Manifest valid" : "Manifest has errors");
      void refresh();
    } catch (e: any) { setReport(e.body?.report ?? e.body); setMsg(e.message); }
  };
  const createStudy = async () => {
    try {
      await call("/api/admin/studies", { method: "POST", body: JSON.stringify({ ...form, media_set_id: Number(form.media_set_id) }) });
      setMsg(`Study ${form.study_id} created (disabled)`); void refresh();
    } catch (e) { setMsg((e as Error).message); }
  };
  const patch = async (id: string, body: object) => {
    try { await call(`/api/admin/studies/${id}`, { method: "PATCH", body: JSON.stringify(body) }); void refresh(); }
    catch (e) { setMsg((e as Error).message); }
  };
  const revalidate = async (id: number) => {
    try { setReport(await call(`/api/admin/media_sets/${id}/revalidate`, { method: "POST" })); }
    catch (e) { setMsg((e as Error).message); }
  };
  const q = `token=${encodeURIComponent(token)}`;

  return (
    <main className="page admin">
      <h1>Admin <button onClick={() => { storeSet("prefstudy:admin", ""); setToken(""); }}>Sign out</button> <button onClick={refresh}>Refresh</button></h1>
      {msg && <p className="notice">{msg}</p>}

      <section className="card">
        <h2>Import manifest (schema v1.x)</h2>
        <input className="wide" placeholder="/path/to/preference_export/manifest.json" value={path} onChange={(e) => setPath(e.target.value)} />
        <label><input type="checkbox" checked={allowPartial} onChange={(e) => setAllowPartial(e.target.checked)} /> allow partial (exclude invalid clips)</label>
        <button onClick={() => doManifest("validate")}>Validate</button>
        <button className="primary" onClick={() => doManifest("import")}>Import</button>
        {report && <pre className="report">{JSON.stringify(report, null, 1)}</pre>}
      </section>

      <section className="card">
        <h2>Media sets</h2>
        <table><thead><tr><th>id</th><th>run</th><th>type</th><th>scenarios</th><th>clips per model</th><th>warnings</th><th></th></tr></thead>
          <tbody>{mediaSets.map((m) => (
            <tr key={m.media_set_id}><td>{m.media_set_id}</td><td>{m.benchmark_run_id}{m.is_demo && <b> (DEMO)</b>}</td><td>{m.study_type}</td><td>{m.n_scenarios}</td>
              <td>{Object.entries(m.clips_per_model).map(([k, v]) => `${k}:${v}`).join(" ")}</td><td>{m.n_warnings}</td>
              <td><button onClick={() => revalidate(m.media_set_id)}>Re-check files</button></td></tr>))}</tbody></table>
      </section>

      <section className="card">
        <h2>Create study / batch</h2>
        <div className="formgrid">
          <label>Study id (URL slug) <input value={form.study_id} onChange={(e) => setForm({ ...form, study_id: e.target.value })} /></label>
          <label>Title <input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
          <label>Version / batch <input value={form.version} onChange={(e) => setForm({ ...form, version: e.target.value })} /></label>
          <label>Media set <select value={form.media_set_id} onChange={(e) => setForm({ ...form, media_set_id: e.target.value })}>
            <option value="">—</option>{mediaSets.map((m) => <option key={m.media_set_id} value={m.media_set_id}>{m.media_set_id}: {m.benchmark_run_id} ({m.study_type})</option>)}</select></label>
          <label>Trials per participant <input type="number" min={1} value={form.trials_per_participant} onChange={(e) => setForm({ ...form, trials_per_participant: Number(e.target.value) })} /></label>
          <label>Max repeats per scenario <input type="number" min={1} value={form.max_repeats_per_scenario} onChange={(e) => setForm({ ...form, max_repeats_per_scenario: Number(e.target.value) })} /></label>
          <label><input type="checkbox" checked={form.include_ground_truth} onChange={(e) => setForm({ ...form, include_ground_truth: e.target.checked })} /> include ground-truth comparisons</label>
        </div>
        <button className="primary" onClick={createStudy} disabled={!form.study_id || !form.media_set_id}>Create</button>
      </section>

      {studies.map((s) => {
        const st = stats[s.study_id];
        return (
          <section className="card" key={s.study_id}>
            <h2>{s.title} <small>[{s.study_id} v{s.version}, {s.study_type}, media set {s.media_set_id}]</small></h2>
            <p>
              Participant link: <a href={`/study/${s.study_id}`}>/study/{s.study_id}</a> · status <b>{s.enabled ? "ENABLED" : "disabled"}</b>{" "}
              <button onClick={() => patch(s.study_id, { enabled: !s.enabled })}>{s.enabled ? "Disable" : "Enable"}</button>{" "}
              trials/participant <input type="number" min={1} style={{ width: "5em" }} defaultValue={s.trials_per_participant}
                onBlur={(e) => Number(e.target.value) !== s.trials_per_participant && patch(s.study_id, { trials_per_participant: Number(e.target.value) })} />
              <small> (applies to new sessions)</small>
            </p>
            <p>Export: <a href={`/api/admin/studies/${s.study_id}/export.csv?${q}`}>CSV</a> · <a href={`/api/admin/studies/${s.study_id}/export.json?${q}`}>JSON</a></p>
            {st && (
              <>
                <p>Sessions {st.n_sessions} · completed {st.n_completed} · incomplete {st.n_incomplete} · responses {st.n_responses} (skipped {st.n_skipped})</p>
                <p>Focal-model side balance: {JSON.stringify(st.focal_side_balance)} · choices: {JSON.stringify(st.choice_counts)}</p>
                <table><thead><tr><th>comparison</th><th>win</th><th>loss</th><th>tie</th><th>neither</th></tr></thead>
                  <tbody>{Object.entries(st.aggregate_preferences as Record<string, Json>).map(([k, v]) => (
                    <tr key={k}><td>{k}</td><td>{v.win ?? 0}</td><td>{v.loss ?? 0}</td><td>{v.tie ?? 0}</td><td>{v.neither ?? 0}</td></tr>))}</tbody></table>
                {st.incomplete_sessions.length > 0 && (<details><summary>Incomplete sessions</summary><pre className="report">{JSON.stringify(st.incomplete_sessions, null, 1)}</pre></details>)}
                <details><summary>Trials per scenario / per left|right pair</summary><pre className="report">{JSON.stringify({ per_scenario: st.trials_per_scenario, left_right: st.trials_per_model_pair_left_right }, null, 1)}</pre></details>
              </>
            )}
          </section>
        );
      })}
    </main>
  );
}
