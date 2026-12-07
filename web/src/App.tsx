import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, Bot, ExternalLink, GitBranch, KeyRound, LayoutDashboard, Monitor, Moon, Pause, Play, RefreshCw, Sun, Target } from "lucide-react";
import { AuthError, api, initToken, setToken, type State } from "./api";
import { Agents } from "./Agents";
import { ago, safeUrl, setSkew } from "./format";
import { Goals } from "./Goals";
import { LiveDrawer, type LiveTarget } from "./Live";
import { Events, Overview, attention } from "./Overview";
import { Badge, Card, Toasts, useAction, useTick } from "./ui";

export type View = "overview" | "goals" | "agents" | "activity";
type Theme = "system" | "light" | "dark";

function remembered<T extends string>(key: string, fallback: T, allowed: readonly T[]): T {
  try {
    const value = localStorage.getItem(key) as T | null;
    return value && allowed.includes(value) ? value : fallback;
  } catch {
    return fallback;
  }
}
function remember(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage blocked: the choice lasts until the page is closed */
  }
}

export function App() {
  const [token, setTok] = useState(() => initToken());
  const [gateNote, setGateNote] = useState("");
  useEffect(() => {
    // The address `loopn up` prints carries the token; pasting it into an open tab only changes the fragment.
    const read = () => /[#&]token=/.test(location.hash) && (setTok(initToken()), setGateNote(""));
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  return (
    <Toasts>
      {token ? (
        <Dashboard onAuthFailed={(note) => { setGateNote(note); setTok(""); }} />
      ) : (
        <Gate note={gateNote} onToken={(t) => { setToken(t); setTok(t); setGateNote(""); }} />
      )}
    </Toasts>
  );
}

function Gate({ note, onToken }: { note: string; onToken: (t: string) => void }) {
  const [value, setValue] = useState("");
  return (
    <div className="gate">
      <form className="card" onSubmit={(e) => { e.preventDefault(); if (value.trim()) onToken(value); }}>
        <div className="brand" style={{ padding: 0 }}>
          <span className="brand-mark"><RefreshCw size={16} /></span>
          <div><div className="brand-name">Loopn</div><div className="brand-sub">agent control plane</div></div>
        </div>
        <h1>Access token</h1>
        <p>Open the address <code>loopn up</code> or <code>loopn serve</code> printed (it carries the token), or paste the token here.</p>
        {note && <div className="callout bad">{note}</div>}
        <input type="password" value={value} onChange={(e) => setValue(e.target.value)} placeholder="token" autoFocus aria-label="Access token" />
        <button className="btn primary" type="submit"><KeyRound size={14} /> Open dashboard</button>
      </form>
    </div>
  );
}

function Dashboard({ onAuthFailed }: { onAuthFailed: (note: string) => void }) {
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState("");
  const [updated, setUpdated] = useState(0);
  const [view, setViewRaw] = useState<View>(() => remembered("loopn-view", "overview", ["overview", "goals", "agents", "activity"] as const));
  const [theme, setThemeRaw] = useState<Theme>(() => remembered("loopn-theme", "system", ["system", "light", "dark"] as const));
  const [live, setLive] = useState<LiveTarget | null>(null);
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const failures = useRef(0);
  useTick(1000);

  const setView = (v: View) => { setViewRaw(v); remember("loopn-view", v); window.scrollTo({ top: 0 }); };
  const setTheme = (t: Theme) => { setThemeRaw(t); remember("loopn-theme", t); };

  useEffect(() => {
    if (theme === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
  }, [theme]);

  const refresh = useCallback(async () => {
    try {
      const s = await api.state();
      setSkew(s.now);
      setState(s);
      setUpdated(Date.now());
      setError("");
      failures.current = 0;
    } catch (e) {
      if (e instanceof AuthError) return onAuthFailed(e.message);
      failures.current += 1;
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [onAuthFailed]);

  useEffect(() => {
    let timer = 0;
    let stopped = false;
    const loop = async () => {
      await refresh();
      if (stopped) return;
      const hidden = document.visibilityState === "hidden";
      timer = window.setTimeout(loop, hidden ? 10_000 : Math.min(2000 * 2 ** Math.min(failures.current, 3), 15_000));
    };
    loop();
    const wake = () => document.visibilityState === "visible" && (window.clearTimeout(timer), loop());
    document.addEventListener("visibilitychange", wake);
    return () => { stopped = true; window.clearTimeout(timer); document.removeEventListener("visibilitychange", wake); };
  }, [refresh]);

  useEffect(() => {
    const attentionCount = state ? attention(state).length : 0;
    document.title = `${attentionCount ? `(${attentionCount}) ` : ""}${state?.project?.name || "Loopn"} · Loopn`;
  }, [state]);

  if (!state) {
    return (
      <div className="gate">
        <Card>
          <div className="row"><RefreshCw size={16} className="faint" /> {error ? `Cannot reach Loopn: ${error}` : "Connecting to Loopn…"}</div>
        </Card>
      </div>
    );
  }

  const needs = attention(state).filter((a) => a.view === "goals").length;
  const NAV: { id: View; label: string; icon: React.ReactNode; count?: number }[] = [
    { id: "overview", label: "Overview", icon: <LayoutDashboard size={16} /> },
    { id: "goals", label: "Goals & tasks", icon: <Target size={16} />, count: needs },
    { id: "agents", label: "Agents & plans", icon: <Bot size={16} /> },
    { id: "activity", label: "Activity", icon: <Activity size={16} /> },
  ];
  const TITLES: Record<View, [string, string]> = {
    overview: ["Overview", "What Loopn is doing, what it needs from you, and how much of each subscription it has used."],
    goals: ["Goals & tasks", "Add a goal, approve its plan, and follow each task from agent to merged pull request."],
    agents: ["Agents & subscriptions", "Which model plans, which implements, which writes the hidden tests, and their health."],
    activity: ["Activity", "Everything Loopn recorded, newest first."],
  };

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark"><RefreshCw size={16} /></span>
          <div><div className="brand-name">Loopn</div><div className="brand-sub">agent control plane</div></div>
        </div>
        {NAV.map((n) => (
          <button key={n.id} className={`nav-item${view === n.id ? " active" : ""}`} onClick={() => setView(n.id)} aria-current={view === n.id ? "page" : undefined}>
            {n.icon}{n.label}{n.count ? <span className="count">{n.count}</span> : null}
          </button>
        ))}
        <div className="sidebar-foot">
          <div className="segmented" aria-label="Theme">
            {([["system", <Monitor size={13} key="m" />], ["light", <Sun size={13} key="s" />], ["dark", <Moon size={13} key="d" />]] as const).map(([t, icon]) => (
              <button key={t} className={theme === t ? "on" : ""} onClick={() => setTheme(t)} title={`${t} theme`} aria-label={`${t} theme`}>{icon}</button>
            ))}
          </div>
          <span className="small">{error ? <span style={{ color: "var(--bad)" }}>offline · retrying</span> : `updated ${ago(updated / 1000 + (state.now - Date.now() / 1000))}`}</span>
        </div>
      </aside>
      <div className="main">
        <TopBar state={state} onChanged={refresh} />
        {error && <div className="banner bad">Lost contact with Loopn ({error}). Showing the last state; retrying.</div>}
        <main className="content">
          <div className="page-head">
            <div>
              <h1>{TITLES[view][0]}</h1>
              <p>{TITLES[view][1]}</p>
            </div>
          </div>
          {view === "overview" && <Overview state={state} go={setView} watch={setLive} />}
          {view === "goals" && <Goals state={state} watch={setLive} open={open} setOpen={setOpen} />}
          {view === "agents" && <Agents state={state} />}
          {view === "activity" && <Card bodyClass="card-body tight"><Events state={state} /></Card>}
        </main>
      </div>
      {live && <LiveDrawer target={live} onClose={() => setLive(null)} />}
    </div>
  );
}

function TopBar({ state, onChanged }: { state: State; onChanged: () => void }) {
  const [busy, run] = useAction();
  const c = state.controller;
  const project = state.project;
  const status = c.paused
    ? <Badge tone="warn" dot>Paused</Badge>
    : c.running
      ? <Badge tone="ok" dot>Running</Badge>
      : <Badge tone="bad" dot>Stopped{c.last_seen ? ` · seen ${ago(c.last_seen)}` : ""}</Badge>;
  const repoUrl = safeUrl(project?.url);
  return (
    <header className="topbar">
      <div className="project">
        <span className="project-name">{project?.name || "No project registered"}</span>
        {project && (
          <span className="project-meta">
            {repoUrl ? <a href={repoUrl} target="_blank" rel="noopener noreferrer">{project.repository} <ExternalLink size={11} /></a> : project.repository}
            {project.base && <><span className="sep" /><GitBranch size={12} />{project.base}</>}
            {project.autonomy && <><span className="sep" /><span>{project.autonomy}</span></>}
          </span>
        )}
      </div>
      <span className="spacer" />
      <span title={c.running ? "The controller is working" : "Start it with: loopn up"}>{status}</span>
      {c.paused ? (
        <button className="btn primary" disabled={busy} onClick={() => run(async () => { await api.pause(false); onChanged(); }, "Resumed")}>
          <Play size={14} /> Resume
        </button>
      ) : (
        <button className="btn" disabled={busy} title="Start no new goal or attempt; work in progress goes on to its next wait"
                onClick={() => run(async () => { await api.pause(true); onChanged(); }, "Paused: nothing new will start")}>
          <Pause size={14} /> Pause
        </button>
      )}
    </header>
  );
}
