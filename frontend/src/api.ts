// Thin fetch wrappers. Participant endpoints never return model identities.

export interface ClipRefPublic { clip_id: string; url: string }
export interface TrialPublic {
  trial_id: string;
  index: number;
  clip_a: ClipRefPublic;
  clip_b: ClipRefPublic;
  duration_s: number;
}
export interface SessionState {
  session_id: string;
  study_id: string;
  study_title: string;
  n_trials: number;
  n_done: number;
  completed: boolean;
  question: string;
  trial: TrialPublic | null;
}
export interface PublicStudy {
  study_id: string;
  title: string;
  enabled: boolean;
  info_text: string;
  consent_text: string;
  trials_per_participant: number;
  question: string;
}

export class ApiError extends Error {
  constructor(public status: number, public body: any) {
    super(typeof body?.detail === "string" ? body.detail : `HTTP ${status}`);
  }
}

export async function api<T>(path: string, init: RequestInit = {}, adminToken?: string): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (adminToken) headers["X-Admin-Token"] = adminToken;
  const res = await fetch(path, { ...init, headers: { ...headers, ...(init.headers as any) } });
  const text = await res.text();
  let body: any = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = { detail: text }; }
  if (!res.ok) throw new ApiError(res.status, body);
  return body as T;
}
