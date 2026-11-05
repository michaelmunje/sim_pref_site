import { describe, expect, it } from "vitest";
import { canSubmit, keyToAction, syncTarget } from "./logic";

describe("keyToAction", () => {
  it("maps number and letter shortcuts", () => {
    expect(keyToAction("1")).toEqual({ kind: "choice", choice: "A" });
    expect(keyToAction("b")).toEqual({ kind: "choice", choice: "B" });
    expect(keyToAction("3")).toEqual({ kind: "choice", choice: "equal" });
    expect(keyToAction("N")).toEqual({ kind: "choice", choice: "neither" });
    expect(keyToAction(" ")).toEqual({ kind: "toggle" });
    expect(keyToAction("r")).toEqual({ kind: "replay" });
    expect(keyToAction("Enter")).toEqual({ kind: "submit" });
    expect(keyToAction("x")).toBeNull();
  });
});

describe("canSubmit", () => {
  const full = { loadedA: true, loadedB: true, playedA: true, playedB: true };
  it("requires both loaded, both played, a choice and no in-flight submit", () => {
    expect(canSubmit(full, "A", false)).toBe(true);
    expect(canSubmit(full, null, false)).toBe(false);
    expect(canSubmit(full, "A", true)).toBe(false);
    expect(canSubmit({ ...full, loadedB: false }, "A", false)).toBe(false);
    expect(canSubmit({ ...full, playedA: false }, "equal", false)).toBe(false);
  });
});

describe("syncTarget", () => {
  it("only re-seeks when drift exceeds tolerance", () => {
    expect(syncTarget(1.0, 1.05)).toBeNull();
    expect(syncTarget(1.0, 1.2)).toBe(1.0);
  });
});
