import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { PlaybackState, syncTarget } from "./logic";

export interface DualPlayerHandle {
  toggle: () => void;
  replay: () => void;
}

interface Props {
  srcA: string;
  srcB: string;
  onState: (s: PlaybackState) => void;
  onReplay: () => void;
  onError: (msg: string) => void;
}

/** Two muted videos, side by side, controlled jointly (no individual controls / scrubbing). */
export const DualPlayer = forwardRef<DualPlayerHandle, Props>(function DualPlayer(
  { srcA, srcB, onState, onReplay, onError }, ref,
) {
  const a = useRef<HTMLVideoElement>(null);
  const b = useRef<HTMLVideoElement>(null);
  const [st, setSt] = useState<PlaybackState>({ loadedA: false, loadedB: false, playedA: false, playedB: false });
  const [playing, setPlaying] = useState(false);
  const raf = useRef<number>(0);

  useEffect(() => { onState(st); }, [st, onState]);

  // reset when the trial (sources) changes
  useEffect(() => {
    setSt({ loadedA: false, loadedB: false, playedA: false, playedB: false });
    setPlaying(false);
  }, [srcA, srcB]);

  const loop = useCallback(() => {
    const va = a.current, vb = b.current;
    if (va && vb && !va.paused && !vb.paused) {
      const t = syncTarget(va.currentTime, vb.currentTime);
      if (t !== null) vb.currentTime = t;
    }
    raf.current = requestAnimationFrame(loop);
  }, []);
  useEffect(() => {
    raf.current = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf.current);
  }, [loop]);

  const ready = st.loadedA && st.loadedB;

  const playBoth = useCallback(async () => {
    const va = a.current, vb = b.current;
    if (!va || !vb) return;
    if (va.ended || vb.ended) { va.currentTime = 0; vb.currentTime = 0; }
    vb.currentTime = va.currentTime;
    try { await Promise.all([va.play(), vb.play()]); setPlaying(true); }
    catch (e) { onError(String(e)); }
  }, [onError]);

  const pauseBoth = useCallback(() => {
    a.current?.pause(); b.current?.pause(); setPlaying(false);
  }, []);

  const toggle = useCallback(() => {
    if (!ready) return;
    const va = a.current;
    if (!va) return;
    if (va.paused || va.ended) {
      if (va.ended) onReplay();
      void playBoth();
    } else pauseBoth();
  }, [ready, playBoth, pauseBoth, onReplay]);

  const replay = useCallback(() => {
    if (!ready || !a.current || !b.current) return;
    a.current.pause(); b.current.pause();
    a.current.currentTime = 0; b.current.currentTime = 0;
    onReplay();
    void playBoth();
  }, [ready, playBoth, onReplay]);

  useImperativeHandle(ref, () => ({ toggle, replay }), [toggle, replay]);

  const onEnded = (side: "A" | "B") => () => {
    setSt((s) => (side === "A" ? { ...s, playedA: true } : { ...s, playedB: true }));
    const other = side === "A" ? b.current : a.current;
    if (!other || other.ended || other.paused) setPlaying(false);
  };
  const onLoaded = (side: "A" | "B") => () =>
    setSt((s) => (side === "A" ? { ...s, loadedA: true } : { ...s, loadedB: true }));

  const video = (side: "A" | "B", src: string, r: React.RefObject<HTMLVideoElement>) => (
    <figure className="clip">
      <figcaption>Simulation {side}</figcaption>
      <video
        ref={r}
        src={src}
        muted
        playsInline
        preload="auto"
        disablePictureInPicture
        controls={false}
        onCanPlayThrough={onLoaded(side)}
        onLoadedData={(e) => { if ((e.target as HTMLVideoElement).readyState >= 3) onLoaded(side)(); }}
        onEnded={onEnded(side)}
        onError={() => onError(`Simulation ${side} failed to load`)}
        onContextMenu={(e) => e.preventDefault()}
      />
    </figure>
  );

  return (
    <div>
      <div className="clips">
        {video("A", srcA, a)}
        {video("B", srcB, b)}
      </div>
      <div className="controls">
        <button onClick={toggle} disabled={!ready}>
          {playing ? "Pause" : st.playedA && st.playedB ? "Play again" : "Play"} <kbd>Space</kbd>
        </button>
        <button onClick={replay} disabled={!ready}>Restart both <kbd>R</kbd></button>
        <span className="status">
          {!ready ? "Loading videos…" : !(st.playedA && st.playedB) ? "Watch both simulations to the end to answer." : "Both watched."}
        </span>
      </div>
    </div>
  );
});
