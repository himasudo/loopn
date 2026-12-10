import { useMemo } from "react";
import {
  AlertTriangle, Brain, CheckCircle2, CircleDot, FlaskConical, Gauge, GitMerge, GitPullRequest, Hammer, Inbox, Layers, PauseCircle,
  PowerOff, RefreshCw, RotateCcw, ShieldAlert, Target, Trash2,
} from "lucide-react";
import { api, type Account, type Agent, type Goal, type Run, type State } from "./api";
import { describe, names } from "./events";
import {
  HEALTH, ROLE, ago, awaitsMerge, clock, duration, fullness, kindLabel, planLabel, plural, progress, resetsAt, until, type Tone,
} from "./format";
import type { LiveTarget } from "./Live";
import type { View } from "./App";
import { SignInAgainButton } from "./Logins";
import { Badge, Card, ConfirmButton, Empty, Meter, Steps, Vendor, useAction } from "./ui";

export function Overview({ state, go, watch }: { state: State; go: (v: View) => void; watch: (t: LiveTarget) => void }) {
  const tasks = state.counts.tasks;
  const totalTasks = Object.values(tasks).reduce((a, b) => a + b, 0);
  const judged = state.agents.reduce((a, b) => a + b.judged, 0);
  const merged = state.agents.reduce((a, b) => a + b.merged, 0);
  const activeGoals = ["QUEUED", "PLANNED", "NEEDS_OWNER", "RUNNING"].reduce((a, k) => a + (state.counts.goals[k] || 0), 0);

  return (
    <div className="stack">
      <Attention state={state} go={go} />
      <div className="grid kpis">
        <Kpi icon={<Target size={15} />} label="Active goals" value={activeGoals} sub={`${state.counts.goals.DONE || 0} done`} />
        <Kpi icon={<GitMerge size={15} />} label="Tasks merged" value={tasks.COMPLETED || 0} of={totalTasks}
             sub={`${tasks.ACTIVE || 0} running · ${tasks.BLOCKED || 0} blocked`} />
        <Kpi icon={<GitPullRequest size={15} />} label="Pull requests" value={state.counts.prs} sub={`${plural(state.counts.attempts, "attempt")} in all`} />
        <Kpi icon={<CheckCircle2 size={15} />} label="Accepted work" value={judged ? `${Math.round((100 * merged) / judged)}%` : "—"}
             sub={judged ? `${merged} of ${plural(judged, "judged attempt")} merged` : "no attempt judged yet"} />
      </div>
      <div className="grid two">
        <Card title="Model routing" hint="who plans, who builds, who checks">
          <Routing agents={state.agents} />
        </Card>
        <Card title="Subscriptions" hint="limits of each login" right={<RefreshLimits state={state} />}>
          <Accounts accounts={state.accounts} />
        </Card>
      </div>
      <div className="grid two">
        <Card title="Agent activity" hint="runs per hour, last 24 hours" bodyClass="card-body">
          <ActivityChart runs={state.runs} agents={state.agents} now={state.now} />
        </Card>
        <Card title="Recent events" bodyClass="card-body tight" right={<button className="btn sm ghost" onClick={() => go("activity")}>All</button>}>
          <Events state={state} limit={8} />
        </Card>
      </div>
      <InFlight state={state} watch={watch} go={go} />
    </div>
  );
}

function Kpi({ icon, label, value, of, sub }: { icon: React.ReactNode; label: string; value: React.ReactNode; of?: number; sub: string }) {
  return (
    <div className="card kpi">
      <div className="label">{icon}{label}</div>
      <div className="value">
        {value}
        {of !== undefined && <small> / {of}</small>}
      </div>
      <div className="sub">{sub}</div>
    </div>
  );
}

// ---- what needs the owner -------------------------------------------------------------------------------

/** A task that stops its goal, as opposed to one of a plan that was replaced, which is only history. */
export const stuckTask = (t: { state: string; reason: string | null }) => t.state === "BLOCKED" && t.reason !== "phase superseded";

/** Whether anything of the goal can still need the owner: not done, and not a plan proposed by hand that was replaced. */
export const liveGoal = (g: Goal) =>
  g.state !== "DONE" && !(g.state === "MANUAL" && !["APPROVED", "PAUSED", "AWAITING_APPROVAL"].includes(g.phase?.state || ""));

type Item = { tone: Tone; icon: React.ReactNode; title: string; detail: string; view: View; replan?: string };

export function attention(state: State) {
  const items: Item[] = [];
  if (state.controller.paused)
    items.push({ tone: "warn", icon: <PauseCircle size={16} />, title: "Loopn is paused", detail: `by ${state.controller.paused.by}; nothing new starts until you resume`, view: "overview" });
  else if (!state.controller.running)
    items.push({ tone: "warn", icon: <PowerOff size={16} />, title: "The controller is not running", detail: "start it with `loopn up` (or `loopn run --watch`)", view: "overview" });
  const supervised = state.project?.autonomy === "supervised";
  for (const g of state.goals) {
    if (!liveGoal(g)) continue;                  // what a done goal or a replaced plan left blocked is history
    if (g.phase?.state === "AWAITING_APPROVAL")
      items.push({ tone: "info", icon: <Inbox size={16} />, title: "A plan is waiting for your approval", detail: g.text, view: "goals" });
    for (const t of g.phase?.tasks || [])
      for (const a of t.attempts)
        if (awaitsMerge(a, supervised))
          items.push({ tone: "info", icon: <GitMerge size={16} />, title: `Pull request #${a.pr} is ready to merge`,
                       detail: `${t.name} passed its checks; look at the change and let it merge`, view: "goals" });
    if (g.state === "BLOCKED") {
      // One item for the goal, with what stopped it and what it holds up; its tasks are not listed one by one.
      const held = state.goals.filter((o) => liveGoal(o) && o.needs?.some((n) => n.id === g.id)).length;
      items.push({ tone: "bad", icon: <AlertTriangle size={16} />, title: `Goal stuck: ${clip(g.text, 80)}`,
                   detail: (g.reason || "blocked") + (held ? ` · ${held === 1 ? "1 goal waits" : `${held} goals wait`} for it` : ""),
                   view: "goals", replan: g.replannable && g.id ? g.id : undefined });
      continue;
    }
    for (const t of g.phase?.tasks || [])
      if (stuckTask(t)) items.push({ tone: "bad", icon: <AlertTriangle size={16} />, title: `Task ${t.name} is blocked`, detail: t.reason || "", view: "goals" });
  }
  for (const a of state.accounts) {
    if (a.status !== "ready") {
      items.push({ tone: "warn", icon: <ShieldAlert size={16} />, title: `${kindLabel(a.kind)} subscription ${HEALTH[a.status]?.[0].toLowerCase() || a.status}`,
                   detail: `back in ${until(a.until)}; work goes to another agent meanwhile`, view: "agents" });
      continue;
    }
    for (const w of a.limits?.windows || [])
      if (w.used !== null && w.used >= 90)
        items.push({ tone: "warn", icon: <Gauge size={16} />, title: `${kindLabel(a.kind)} ${w.name} limit ${Math.round(w.used)}% used`,
                     detail: `${w.resets_at ? `resets ${resetsAt(w.resets_at)}; ` : ""}when it runs out, work goes to the other agents`, view: "agents" });
  }
  return items;
}

function Attention({ state, go }: { state: State; go: (v: View) => void }) {
  const items = attention(state);
  if (!items.length) return null;
  return (
    <Card title="Needs attention" hint={`${items.length}`} bodyClass="attention">
      {items.slice(0, 6).map((item, i) => (
        <div className="attention-item" key={i}>
          <span className={`attention-icon ${item.tone}`}>{item.icon}</span>
          <div className="grow">
            <div style={{ fontWeight: 550 }}>{item.title}</div>
            <div className="small muted ellipsis">{item.detail}</div>
          </div>
          {item.replan && <PlanAgain goal={item.replan} />}
          {item.view !== "overview" && <button className="btn sm" onClick={() => go(item.view)}>Open</button>}
        </div>
      ))}
    </Card>
  );
}

function PlanAgain({ goal }: { goal: string }) {
  const [busy, run] = useAction();
  return (
    <button className="btn sm" disabled={busy} title="Plan what is left of this goal again; what was merged stays"
            onClick={() => run(() => api.replan(goal), "Goal queued to plan what is left of it again")}>
      <RotateCcw size={13} /> Plan again
    </button>
  );
}

const clip = (text: string, n: number) => (text.length > n ? text.slice(0, n - 1) + "…" : text);

// ---- model routing -----------------------------------------------------------------------------------------

const ROLE_ICON = { plan: <Brain size={14} />, implement: <Hammer size={14} />, test: <FlaskConical size={14} /> };
const ROLE_DESC = { plan: "turns a goal into tasks", implement: "writes the change", test: "writes hidden acceptance tests" };

export function Routing({ agents }: { agents: Agent[] }) {
  const columns = (["plan", "implement", "test"] as const).map((role) => ({
    role,
    members: agents
      .flatMap((a) => a.roles.filter((r) => r.role === role).map((r) => ({ agent: a, rank: r.rank })))
      .sort((x, y) => x.rank - y.rank),
  }));
  return (
    <div className="flow">
      {columns.map(({ role, members }) => (
        <div className="flow-col" key={role}>
          <div className="flow-head"><span className={`bar ${role}`} />{ROLE_ICON[role]} {ROLE[role]}</div>
          <div className="flow-desc">{ROLE_DESC[role]}</div>
          {members.length === 0 && <div className="small faint">no agent (scripted or off)</div>}
          {members.map(({ agent, rank }) => (
            <div className={`agent-pill${agent.status !== "ready" ? " down" : ""}`} key={agent.name} title={agent.status !== "ready" ? HEALTH[agent.status]?.[0] : ""}>
              <Vendor kind={agent.kind} />
              <div style={{ minWidth: 0 }}>
                <div className="name ellipsis">{agent.name}</div>
                <div className="model">{agent.model || "default model"}{agent.effort ? ` · ${agent.effort}` : ""}</div>
              </div>
              <span className="rank" title={rank === 1 ? "tried first" : `tried when the ones before it cannot be used`}>#{rank}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

// ---- subscriptions -------------------------------------------------------------------------------------------

/** Ask the controller to read every login's limits now. Reading them costs no model call. */
export function RefreshLimits({ state }: { state: State }) {
  const [busy, run] = useAction();
  const latest = Math.max(0, ...state.accounts.map((a) => a.limits?.at || 0));
  const pending = !!state.controller.limits_requested && state.controller.limits_requested > latest;
  if (!state.accounts.some((a) => a.kind === "claude" || a.kind === "codex")) return null;
  return (
    <button className="btn sm ghost" disabled={busy || pending || !state.controller.running}
            title={state.controller.running ? "Read each login's limits now (costs no model call)" : "The controller reads the limits; start it with loopn up"}
            onClick={() => run(() => api.refreshLimits(), "Asked: the controller reads them within a few seconds")}>
      <RefreshCw size={13} className={pending ? "spin" : ""} /> {pending ? "Reading…" : "Refresh"}
    </button>
  );
}

export function Accounts({ accounts, detailed }: { accounts: Account[]; detailed?: boolean }) {
  const [busy, run] = useAction();
  const peak = Math.max(1, ...accounts.map((a) => a.usage["5h"].runs));
  if (!accounts.length) return <Empty>No agents configured.</Empty>;
  return (
    <div className="accounts">
      {accounts.map((a) => {
        const [label, tone] = HEALTH[a.status] || [a.status, "warn" as Tone];
        const down = a.status !== "ready";
        return (
          <div className={`account${down ? " down" : ""}`} key={a.name}>
            <div className="account-head">
              <Vendor kind={a.kind} large />
              <div className="grow" style={{ minWidth: 0 }}>
                <div className="title">
                  {kindLabel(a.kind)}{a.limits?.plan && <span className="plan">{planLabel(a.limits.plan)}</span>}
                  <span className="faint small mono"> {a.name !== a.kind ? a.name : ""}</span>
                </div>
                <div className="sub ellipsis">{a.agents.join(" · ")}</div>
              </div>
              <Badge tone={tone} dot>{down ? `${label} · ${until(a.until)}` : label}</Badge>
            </div>
            {a.limits && a.limits.windows.length > 0 ? (
              <>
                <div className="limit-rows">
                  {a.limits.windows.map((w) => (
                    <div className="usage-row" key={w.name} title={w.status === "rejected" ? "used up" : ""}>
                      <span className="k">{w.name}</span>
                      <Meter value={w.used ?? 0} max={100} tone={w.status === "rejected" ? "bad" : fullness(w.used)} />
                      <span className="v">{w.used === null ? "?" : `${Math.round(w.used)}%`} used</span>
                      <span className="v r">{w.resets_at ? `resets ${resetsAt(w.resets_at)}` : ""}</span>
                    </div>
                  ))}
                </div>
                <div className="small faint">
                  {plural(a.usage["5h"].runs, "run")} in 5h · {plural(a.usage["7d"].runs, "run")} in 7d · read {ago(a.limits.at)}
                  {a.limits.source === "run" ? " from a run" : ""}
                </div>
              </>
            ) : (
              <>
                <div className="usage-row">
                  <span className="k">5h</span>
                  <Meter value={a.usage["5h"].runs} max={peak} kind={a.kind} />
                  <span className="v">{plural(a.usage["5h"].runs, "run")} · {duration(a.usage["5h"].seconds)}</span>
                </div>
                <div className="usage-row">
                  <span className="k">7d</span>
                  <Meter value={a.usage["7d"].runs} max={Math.max(peak, a.usage["7d"].runs)} kind={a.kind} />
                  <span className="v">{plural(a.usage["7d"].runs, "run")} · {duration(a.usage["7d"].seconds)}</span>
                </div>
                {(a.kind === "claude" || a.kind === "codex") && <div className="small faint">Limits not read yet; Refresh reads them.</div>}
              </>
            )}
            {(down || detailed) && a.reason && <div className="small muted">{a.reason}</div>}
            {a.usage["5h"].limited > 0 && <div className="small faint">{plural(a.usage["5h"].limited, "limit")} hit in the last 5h</div>}
            {(down || ((a.kind === "claude" || a.kind === "codex") && detailed)) && (
              <div className="account-actions">
                <span className="grow" />
                {(detailed || a.status === "auth_expired") && (
                  <SignInAgainButton account={a} accounts={accounts} prominent={a.status === "auth_expired"} />
                )}
                {down && (
                  <button className="btn sm" disabled={busy} title="Its owner knows the limit has reset or the login works again"
                          onClick={() => run(() => api.ready(a.agents[0]), `${kindLabel(a.kind)} marked ready`)}>
                    Mark ready
                  </button>
                )}
                {detailed && accounts.length > 1 && (
                  <ConfirmButton className="btn sm ghost danger" disabled={busy} icon={<Trash2 size={13} />} label="Remove"
                                 confirm={`Remove ${a.name}?`}
                                 onConfirm={() => run(() => api.removeAccount(a.name), `Removed ${a.name} from Loopn; its login folder is kept`)} />
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

// ---- activity chart ------------------------------------------------------------------------------------------

export function ActivityChart({ runs, agents, now }: { runs: Run[]; agents: Agent[]; now: number }) {
  const kindOf = useMemo(() => new Map(agents.map((a) => [a.name, a.kind])), [agents]);
  const series = useMemo(() => {
    const kinds = [...new Set(agents.map((a) => a.kind))];
    const end = Math.ceil(now / 3600) * 3600;
    const buckets = Array.from({ length: 24 }, (_, i) => ({ start: end - (24 - i) * 3600, by: Object.fromEntries(kinds.map((k) => [k, 0])) as Record<string, number> }));
    for (const r of runs) {
      const i = Math.floor((r.started - (end - 24 * 3600)) / 3600);
      const k = kindOf.get(r.agent) || "mock";
      if (i >= 0 && i < 24) buckets[i].by[k] = (buckets[i].by[k] || 0) + 1;
    }
    return { kinds, buckets };
  }, [runs, agents, now, kindOf]);
  const peak = Math.max(1, ...series.buckets.map((b) => Object.values(b.by).reduce((x, y) => x + y, 0)));
  const W = 600, H = 132, bw = W / 24;
  const color = (k: string) => (k === "claude" ? "var(--claude)" : k === "codex" ? "var(--codex)" : "var(--faint)");
  if (!runs.length) return <Empty icon={<CircleDot size={20} />}>No agent has run in the last 24 hours.</Empty>;
  return (
    <div className="stack" style={{ gap: 10 }}>
      <svg className="chart" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="Agent runs per hour over the last day">
        {[0.5, 1].map((f) => <line key={f} className="gridline" x1={0} x2={W} y1={H - H * f + 0.5} y2={H - H * f + 0.5} vectorEffect="non-scaling-stroke" />)}
        {series.buckets.map((b, i) => {
          let y = H;
          return (
            <g key={i}>
              <title>{`${clock(b.start)}: ${Object.entries(b.by).filter(([, v]) => v).map(([k, v]) => `${kindLabel(k)} ${v}`).join(", ") || "no runs"}`}</title>
              <rect x={i * bw} y={0} width={bw} height={H} fill="transparent" />
              {series.kinds.map((k) => {
                const h = ((H - 4) * (b.by[k] || 0)) / peak;
                y -= h;
                return h > 0 ? <rect key={k} x={i * bw + 2} y={y} width={bw - 4} height={h} fill={color(k)} /> : null;
              })}
            </g>
          );
        })}
      </svg>
      <div className="chart-axis">
        {series.buckets.filter((_, i) => i % 6 === 0).map((b) => <span key={b.start}>{clock(b.start)}</span>)}
        <span>now</span>
      </div>
      <div className="legend">
        {series.kinds.map((k) => (
          <span key={k}><i style={{ background: color(k) }} />{kindLabel(k)}</span>
        ))}
        <span className="faint" style={{ marginLeft: "auto" }}>busiest hour: {peak} run{peak === 1 ? "" : "s"}</span>
      </div>
    </div>
  );
}

// ---- events and work in flight ------------------------------------------------------------------------------------

export function Events({ state, limit }: { state: State; limit?: number }) {
  const n = useMemo(() => names(state), [state]);
  const shown = limit ? state.events.slice(0, limit) : state.events;
  if (!shown.length) return <Empty>Nothing has happened yet.</Empty>;
  return (
    <div className="events">
      {shown.map((e) => {
        const { text, tone } = describe(e, n);
        return (
          <div className="event" key={e.seq}>
            <span className="t">{clock(e.at)}</span>
            <span className={`i ${tone}`}><CircleDot size={12} /></span>
            <span className="ellipsis" title={text}>{text}</span>
          </div>
        );
      })}
    </div>
  );
}

function InFlight({ state, watch, go }: { state: State; watch: (t: LiveTarget) => void; go: (v: View) => void }) {
  const rows = state.goals.flatMap((g) =>
    (g.phase?.tasks || []).filter((t) => t.state === "ACTIVE" || t.state === "STOPPING").map((t) => ({ t, g })),
  );
  return (
    <Card title="In flight" hint={rows.length ? `${rows.length} task${rows.length > 1 ? "s" : ""}` : undefined}
          right={<button className="btn sm ghost" onClick={() => go("goals")}><Layers size={14} /> All goals</button>} bodyClass="">
      {rows.length === 0 && <Empty>No task is running right now.</Empty>}
      {rows.map(({ t, g }) => {
        const p = progress(t, g.phase!.tasks, state.project?.autonomy === "supervised");
        return (
          <div className="task" key={t.id}>
            <div className="task-row" onClick={() => p.running?.live && watch({ kind: "attempt", id: p.running.id, title: `${p.running.agent || "agent"} · ${t.name} · attempt ${p.running.n}`, running: true })}>
              <div className="task-name">
                {p.running?.agent && <Vendor kind={state.agents.find((a) => a.name === p.running!.agent)?.kind || "mock"} />}
                <span className="ellipsis">{t.name}</span>
              </div>
              <div className="steps-wrap"><Steps steps={p.steps} /></div>
              <div className={`task-note ${p.tone}`}>{p.note}</div>
              <div className="task-actions">
                {p.running?.live && <Badge tone="ok" dot>watch</Badge>}
              </div>
            </div>
          </div>
        );
      })}
    </Card>
  );
}
