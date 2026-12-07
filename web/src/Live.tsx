import { useEffect, useRef, useState } from "react";
import { ArrowDown, X } from "lucide-react";
import { api, type LiveEvent, type LiveKind } from "./api";
import { Badge } from "./ui";
import { plural } from "./format";

export interface LiveTarget { kind: LiveKind; id: string; title: string; running: boolean }

const GLYPH: Record<string, string> = { say: "›", tool: "▸", result: "←", error: "✕", note: "•", done: "✓", raw: " " };
const MAX_LINES = 4000;

/** A slide-over that follows one agent run: what it says, the tools it calls and what comes back. */
export function LiveDrawer({ target, onClose }: { target: LiveTarget; onClose: () => void }) {
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [age, setAge] = useState<number | null>(null);
  const [follow, setFollow] = useState(true);
  const [error, setError] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const offset = useRef(0);

  useEffect(() => {
    let stopped = false;
    let timer = 0;
    offset.current = 0;
    setEvents([]);
    setError("");
    const tick = async () => {
      try {
        const chunk = await api.live(target.kind, target.id, offset.current);
        if (stopped) return;
        offset.current = chunk.next;
        setAge(chunk.age);
        setError("");
        if (chunk.reset) setEvents(chunk.events);
        else if (chunk.events.length) setEvents((all) => [...all, ...chunk.events].slice(-MAX_LINES));
        timer = window.setTimeout(tick, chunk.more ? 50 : 1000);
      } catch (e) {
        if (stopped) return;
        setError(e instanceof Error ? e.message : String(e));
        timer = window.setTimeout(tick, 3000);
      }
    };
    tick();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [target.kind, target.id]);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [events, follow]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);

  const active = age !== null && age < 20;
  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={`Live output: ${target.title}`}>
        <header className="drawer-head">
          <div className="grow">
            <div className="title ellipsis">{target.title}</div>
            <div className="small faint">
              {target.kind === "plan" ? "Planner run" : target.kind === "tests" ? "Acceptance-test writer" : "Implementing agent"}
            </div>
          </div>
          {active ? <Badge tone="ok" dot>Live</Badge> : <Badge>{age === null ? "No output yet" : "Finished"}</Badge>}
          <button className="btn icon ghost" type="button" onClick={onClose} aria-label="Close">
            <X size={18} />
          </button>
        </header>
        <div
          className="terminal"
          ref={box}
          onScroll={(e) => {
            const el = e.currentTarget;
            setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
          }}
        >
          {events.length === 0 && (
            <div className="line raw">
              <span className="g" />
              <span className="t">{error || "Waiting for the agent's first output…"}</span>
            </div>
          )}
          {events.map((e, i) => {
            const k = GLYPH[e.k] !== undefined ? e.k : "raw";
            return (
              <div key={i} className={`line ${k}`}>
                <span className="g">{GLYPH[k]}</span>
                <span className="t">{e.x}</span>
              </div>
            );
          })}
        </div>
        <footer className="drawer-foot">
          <span className="grow">{plural(events.length, "event")}{error ? ` · ${error}` : ""}</span>
          {!follow && (
            <button className="btn sm" type="button" onClick={() => setFollow(true)}>
              <ArrowDown size={14} /> Jump to latest
            </button>
          )}
        </footer>
      </aside>
    </>
  );
}
