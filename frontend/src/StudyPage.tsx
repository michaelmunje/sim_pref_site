import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, PublicStudy, SessionState } from "./api";
import { DualPlayer, DualPlayerHandle } from "./DualPlayer";
import {
  CHOICE_KEYS, CHOICE_LABELS, Choice, PlaybackState, canSubmit, keyToAction,
  sessionKey, storeDel, storeGet, storeSet, trialKey,
} from "./logic";

const CHOICES: Choice[] = ["A", "B", "equal", "neither"];

export function StudyPage({ studyId }: { studyId: string }) {
  const [study, setStudy] = useState<PublicStudy | null>(null);
  const [state, setState] = useState<SessionState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [agreed, setAgreed] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        setStudy(await api<PublicStudy>(`/api/studies/${encodeURIComponent(studyId)}`));
        const sid = storeGet(sessionKey(studyId));
        if (sid) {
          try { setState(await api<SessionState>(`/api/sessions/${encodeURIComponent(sid)}`)); }
          catch (e) { if (e instanceof ApiError && e.status === 404) storeDel(sessionKey(studyId)); else throw e; }
        }
      } catch (e) { setError((e as Error).message); }
      finally { setLoading(false); }
    })();
  }, [studyId]);

  const start = async () => {
    setError(null);
    try {
      const s = await api<SessionState>("/api/sessions", {
        method: "POST", body: JSON.stringify({ study_id: studyId, consent: true }),
      });
      storeSet(sessionKey(studyId), s.session_id);
      setState(s);
    } catch (e) { setError((e as Error).message); }
  };

  if (loading) return <main className="page"><p>Loading…</p></main>;
  if (!study) return <main className="page"><h1>Study not found</h1><p className="error">{error}</p></main>;

  if (!state) {
    return (
      <main className="page narrow">
        <h1>{study.title}</h1>
        <section className="card">
          <h2>About this study</h2>
          <p className="pre">{study.info_text}</p>
          <h2>What you will do</h2>
          <ul>
            <li>You will see {study.trials_per_participant} pairs of short animations (about 8 seconds each), labelled <b>Simulation A</b> (left) and <b>Simulation B</b> (right).</li>
            <li>Both start from the same situation. Dots are pedestrians seen from above; faint trails show where they walked recently.</li>
            <li>Press <b>Play</b> to start both together. Watch both to the end, then answer: <i>{study.question}</i></li>
            <li>Shortcuts: <kbd>Space</kbd> play/pause, <kbd>R</kbd> restart, <kbd>1</kbd>–<kbd>4</kbd> choose, <kbd>Enter</kbd> submit.</li>
            <li>If you reload the page you will continue where you left off.</li>
          </ul>
          <h2>Consent</h2>
          <p className="pre">{study.consent_text}</p>
          {study.enabled ? (
            <>
              <label className="consent">
                <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
                I have read the information above and agree to take part.
              </label>
              <button className="primary" disabled={!agreed} onClick={start}>Start</button>
            </>
          ) : <p className="error">This study is not currently open.</p>}
          {error && <p className="error">{error}</p>}
        </section>
      </main>
    );
  }

  if (state.completed || !state.trial) {
    return (
      <main className="page narrow">
        <h1>Thank you!</h1>
        <section className="card"><p>You have completed all {state.n_trials} comparisons. Your responses have been recorded. You can now close this window.</p></section>
      </main>
    );
  }
  return <TrialView state={state} onState={setState} />;
}

function TrialView({ state, onState }: { state: SessionState; onState: (s: SessionState) => void }) {
  const trial = state.trial!;
  const [pb, setPb] = useState<PlaybackState>({ loadedA: false, loadedB: false, playedA: false, playedB: false });
  const [choice, setChoice] = useState<Choice | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [videoError, setVideoError] = useState<string | null>(null);
  const player = useRef<DualPlayerHandle>(null);
  const replays = useRef(0);
  const loadedAt = useRef<number | null>(null);
  const inFlight = useRef(false);

  useEffect(() => {
    setChoice(null); setError(null); setVideoError(null);
    loadedAt.current = null;
    const saved = storeGet(trialKey(trial.trial_id));
    replays.current = saved ? Number(JSON.parse(saved).replays || 0) : 0;
  }, [trial.trial_id]);

  const onPb = useCallback((s: PlaybackState) => {
    setPb(s);
    if (s.loadedA && s.loadedB && loadedAt.current === null) loadedAt.current = performance.now();
  }, []);
  const onReplay = useCallback(() => {
    replays.current += 1;
    storeSet(trialKey(trial.trial_id), JSON.stringify({ replays: replays.current }));
  }, [trial.trial_id]);
  const onVideoError = useCallback((m: string) => setVideoError(m), []);

  const send = useCallback(async (body: object) => {
    if (inFlight.current) return; // duplicate-submission guard (server also enforces)
    inFlight.current = true; setSubmitting(true); setError(null);
    try {
      const s = await api<SessionState>(
        `/api/sessions/${encodeURIComponent(state.session_id)}/trials/${encodeURIComponent(trial.trial_id)}/response`,
        { method: "POST", body: JSON.stringify(body) },
      );
      storeDel(trialKey(trial.trial_id));
      onState(s);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.body?.state) { storeDel(trialKey(trial.trial_id)); onState(e.body.state); }
      else setError((e as Error).message);
    } finally { inFlight.current = false; setSubmitting(false); }
  }, [state.session_id, trial.trial_id, onState]);

  const submit = useCallback(() => {
    if (!canSubmit(pb, choice, submitting)) return;
    void send({
      choice, replay_count: replays.current, played_a: pb.playedA, played_b: pb.playedB,
      client_duration_ms: loadedAt.current === null ? null : Math.round(performance.now() - loadedAt.current),
    });
  }, [pb, choice, submitting, send]);

  const skip = () => send({ skipped: true, skip_reason: videoError ?? "participant skipped", replay_count: replays.current });

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      const act = keyToAction(e.key);
      if (!act) return;
      e.preventDefault();
      if (act.kind === "toggle") player.current?.toggle();
      else if (act.kind === "replay") player.current?.replay();
      else if (act.kind === "choice") { if (pb.playedA && pb.playedB) setChoice(act.choice); }
      else if (act.kind === "submit") submit();
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [pb, submit]);

  const watched = pb.playedA && pb.playedB;
  const pct = Math.round((100 * state.n_done) / state.n_trials);
  return (
    <main className="page">
      <header className="progress">
        <span>Comparison {state.n_done + 1} of {state.n_trials}</span>
        <div className="bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><div style={{ width: `${pct}%` }} /></div>
      </header>
      <DualPlayer key={trial.trial_id} ref={player} srcA={trial.clip_a.url} srcB={trial.clip_b.url}
        onState={onPb} onReplay={onReplay} onError={onVideoError} />
      <section className="question card">
        <h2>{state.question}</h2>
        <div className="choices" role="radiogroup">
          {CHOICES.map((c) => (
            <button key={c} role="radio" aria-checked={choice === c} className={choice === c ? "choice selected" : "choice"}
              disabled={!watched || submitting} onClick={() => setChoice(c)}>
              {CHOICE_LABELS[c]} <kbd>{CHOICE_KEYS[c]}</kbd>
            </button>
          ))}
        </div>
        <div className="submitrow">
          <button className="primary" disabled={!canSubmit(pb, choice, submitting)} onClick={submit}>
            {submitting ? "Saving…" : "Submit and continue"} <kbd>Enter</kbd>
          </button>
          {videoError && <button onClick={skip} disabled={submitting}>Videos won't play — skip this pair</button>}
        </div>
        {videoError && <p className="error">{videoError}</p>}
        {error && <p className="error">Could not save: {error}. Please try again.</p>}
      </section>
    </main>
  );
}
