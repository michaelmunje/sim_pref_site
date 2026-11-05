// Pure, testable participant-UI logic (no DOM / React).

export type Choice = "A" | "B" | "equal" | "neither";

export const CHOICE_LABELS: Record<Choice, string> = {
  A: "Simulation A",
  B: "Simulation B",
  equal: "Equally realistic",
  neither: "Neither appears realistic",
};

export const CHOICE_KEYS: Record<Choice, string> = { A: "1", B: "2", equal: "3", neither: "4" };

/** Map a KeyboardEvent.key to an action. */
export function keyToAction(
  key: string,
): { kind: "choice"; choice: Choice } | { kind: "toggle" } | { kind: "replay" } | { kind: "submit" } | null {
  switch (key) {
    case "1": case "a": case "A": return { kind: "choice", choice: "A" };
    case "2": case "b": case "B": return { kind: "choice", choice: "B" };
    case "3": case "e": case "E": return { kind: "choice", choice: "equal" };
    case "4": case "n": case "N": return { kind: "choice", choice: "neither" };
    case " ": case "k": case "K": return { kind: "toggle" };
    case "r": case "R": return { kind: "replay" };
    case "Enter": return { kind: "submit" };
    default: return null;
  }
}

export interface PlaybackState {
  loadedA: boolean;
  loadedB: boolean;
  playedA: boolean; // has played to the end at least once
  playedB: boolean;
}

export function bothLoaded(s: PlaybackState): boolean {
  return s.loadedA && s.loadedB;
}

/** Submission is allowed only after both clips loaded and each played through once. */
export function canSubmit(s: PlaybackState, choice: Choice | null, submitting: boolean): boolean {
  return bothLoaded(s) && s.playedA && s.playedB && choice !== null && !submitting;
}

/** Drift correction: return the time to seek B to, or null if in sync. */
export function syncTarget(tA: number, tB: number, tolerance = 0.08): number | null {
  return Math.abs(tA - tB) > tolerance ? tA : null;
}

// localStorage wrappers that never throw (private mode / blocked storage).
export function storeGet(key: string): string | null {
  try { return window.localStorage.getItem(key); } catch { return null; }
}
export function storeSet(key: string, value: string): void {
  try { window.localStorage.setItem(key, value); } catch { /* ignore */ }
}
export function storeDel(key: string): void {
  try { window.localStorage.removeItem(key); } catch { /* ignore */ }
}

export const sessionKey = (studyId: string) => `prefstudy:session:${studyId}`;
export const trialKey = (trialId: string) => `prefstudy:trial:${trialId}`;
