import { useMemo, useState } from "react";
import { Ban, Check, ChevronDown, ChevronRight, ExternalLink, Eye, FileDiff, FlaskConical, GitMerge, Inbox, RotateCcw, Send, Sparkles, X } from "lucide-react";
import { api, type Goal, type State, type Task } from "./api";
import type { DiffTarget } from "./Diff";
import { GOAL, TASK, ago, awaitsMerge, plural, progress, safeUrl } from "./format";
import type { LiveTarget } from "./Live";
import { liveGoal, stuckTask } from "./Overview";
import { Badge, Card, ConfirmButton, Empty, Meter, Steps, Vendor, useAction } from "./ui";

type Filter = "all" | "active" | "attention" | "done";
const ACTIVE = new Set(["QUEUED", "PLANNED", "NEEDS_OWNER", "RUNNING", "MANUAL"]);

export function Goals({ state, watch, review, open, setOpen }: {
  state: State; watch: (t: LiveTarget) => void; review: (t: DiffTarget) => void; open: Set<string>;
  setOpen: (fn: (s: Set<string>) => Set<string>) => void;
}) {
  const supervised = state.project?.autonomy === "supervised";
  const [filter, setFilter] = useState<Filter>("all");
  const kinds = useMemo(() => new Map(state.agents.map((a) => [a.name, a.kind])), [state.agents]);
  const needs = (g: Goal) => liveGoal(g) && (g.phase?.state === "AWAITING_APPROVAL" || g.state === "BLOCKED"
    || !!g.phase?.tasks.some((t) => stuckTask(t) || t.attempts.some((a) => awaitsMerge(a, supervised))));
  // Loopn works on the oldest unfinished goal of a project; the others wait their turn in order of age.
  const queue = useMemo(() => state.goals.filter((g) => ACTIVE.has(g.state) && g.id).sort((a, b) => (a.created || 0) - (b.created || 0)),
                        [state.goals]);
  const position = (g: Goal) => queue.findIndex((q) => q.id === g.id);
  const rank = (g: Goal) => (needs(g) && ACTIVE.has(g.state) ? 0 : ACTIVE.has(g.state) ? 1 + Math.max(0, position(g)) / 1000 : g.state === "BLOCKED" ? 2 : 3);
  const goals = state.goals
    .filter((g) => (filter === "all" ? true : filter === "active" ? ACTIVE.has(g.state) : filter === "attention" ? needs(g) : g.state === "DONE"))
    .sort((a, b) => rank(a) - rank(b) || (b.created || 0) - (a.created || 0));
  const toggle = (key: string) =>
    setOpen((s) => {
      const next = new Set(s);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });

  return (
    <div className="stack">
      <Composer disabled={!state.project} />
      <div className="row">
        <div className="segmented" role="tablist">
          {(["all", "active", "attention", "done"] as const).map((f) => (
            <button key={f} className={filter === f ? "on" : ""} onClick={() => setFilter(f)} role="tab" aria-selected={filter === f}>
              {f === "attention" ? "Needs you" : f[0].toUpperCase() + f.slice(1)}
            </button>
          ))}
        </div>
        <span className="grow" />
        <span className="small faint">{goals.length} of {state.goals.length}</span>
      </div>
      {goals.length === 0 && (
        <Card><Empty icon={<Inbox size={22} />}>{state.goals.length ? "No goal matches this filter." : "No goals yet. Describe a change above and Loopn will plan it."}</Empty></Card>
      )}
      {goals.map((g, i) => {
        const key = g.id || `manual-${i}`;
        // Open by default: the goal being worked on, one that needs you, or the only one there is.
        const byDefault = needs(g) || g.state === "RUNNING" || (position(g) === 0 && !!g.phase) || state.goals.length === 1;
        const expanded = open.has("open:" + key) || (byDefault && !open.has("closed:" + key));
        const flip = () => setOpen((s) => {
          const next = new Set(s);
          next.delete(expanded ? "open:" + key : "closed:" + key);
          next.add(expanded ? "closed:" + key : "open:" + key);
          return next;
        });
        return <GoalCard key={key} goal={g} kinds={kinds} watch={watch} review={review} expanded={expanded} toggle={flip} openTasks={open}
                         toggleTask={toggle} position={position(g)} supervised={supervised} goals={state.goals} />;
      })}
    </div>
  );
}

function Composer({ disabled }: { disabled: boolean }) {
  const [text, setText] = useState("");
  const [busy, run] = useAction();
  const submit = async () => {
    if (!text.trim()) return;
    if (await run(() => api.addGoal(text.trim()), "Goal added; the planner picks it up next")) setText("");
  };
  return (
    <Card title={<span className="row"><Sparkles size={15} /> New goal</span>} hint="Loopn plans it with the planner model, then hands tasks to the workers">
      <div className="composer">
        <textarea
          value={text}
          maxLength={4000}
          placeholder="Describe the change you want, e.g. “Add a --json flag to the export command and document it in the README”"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
          }}
          disabled={disabled}
        />
        <div className="composer-foot">
          <span className="small faint grow">{disabled ? "Register the project first: loopn project add" : "Ctrl/⌘ + Enter to add"}</span>
          <button className="btn primary" disabled={disabled || busy || !text.trim()} onClick={submit}>
            <Send size={14} /> Add goal
          </button>
        </div>
      </div>
    </Card>
  );
}

function GoalCard({ goal, kinds, watch, review, expanded, toggle, openTasks, toggleTask, position, supervised, goals }: {
  goal: Goal; kinds: Map<string, string>; watch: (t: LiveTarget) => void; review: (t: DiffTarget) => void; expanded: boolean;
  toggle: () => void; openTasks: Set<string>; toggleTask: (key: string) => void; position: number; supervised: boolean;
  goals: Goal[];
}) {
  const waiting = (goal.needs || []).filter((n) => n.state !== "DONE");
  const [label, tone] = GOAL[goal.state] || [goal.state, "neutral"];
  const tasks = goal.phase?.tasks || [];
  const done = tasks.filter((t) => t.state === "COMPLETED").length;
  const planning = goal.state === "QUEUED" && goal.plan_live;
  return (
    <section className="card goal">
      <div className="goal-head" onClick={toggle}>
        <span className="faint" style={{ paddingTop: 2 }}>{expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}</span>
        <div className="grow">
          <div className="goal-text">{goal.text}</div>
          <div className="goal-meta">
            <Badge tone={tone} dot={goal.state === "RUNNING"}>{label}</Badge>
            {goal.state === "QUEUED" && position > 0 && <span>{position === 1 ? "next up" : `#${position + 1} in line`}</span>}
            {goal.created && <span>added {ago(goal.created)}</span>}
            {goal.phase && <span>plan v{goal.phase.revision}</span>}
            {goal.state !== "DONE" && waiting.length > 0 && (
              <span className="ellipsis" style={{ maxWidth: 360 }}>
                waits for {waiting.map((n) => `“${n.text.slice(0, 40)}”${n.state === "BLOCKED" ? " (stuck)" : ""}`).join(", ")}
              </span>
            )}
            {goal.reason && goal.state !== "RUNNING" && <span className="ellipsis" style={{ maxWidth: 420 }}>{goal.reason}</span>}
          </div>
        </div>
        {tasks.length > 0 && (
          <div className="goal-progress">
            <Meter value={done} max={tasks.length} />
            <span className="small muted nowrap">{done}/{tasks.length}</span>
          </div>
        )}
        {goal.plan_live && goal.id && (
          <button className="btn sm ghost" onClick={(e) => { e.stopPropagation(); watch({ kind: "plan", id: goal.id!, title: `Planner · ${goal.text.slice(0, 60)}`, running: planning }); }}>
            <Eye size={14} /> {planning ? "Watch planner" : "Planner log"}
          </button>
        )}
      </div>
      {expanded && (
        <div className="goal-body">
          {goal.state === "BLOCKED" && (goal.reason || goal.replannable) && <Blocked goal={goal} />}
          {goal.id && goal.state !== "DONE" && <RunsAfter goal={goal} goals={goals} />}
          {goal.phase?.state === "AWAITING_APPROVAL" && goal.phase.planned && <PlanReview goal={goal} />}
          {tasks.length > 0 && (
            <div>
              {tasks.map((t) => (
                <TaskRow key={t.id} task={t} siblings={tasks} kinds={kinds} watch={watch} review={review} open={openTasks.has(t.id)}
                         toggle={() => toggleTask(t.id)} supervised={supervised} />
              ))}
            </div>
          )}
          {(goal.earlier || []).map((p) => (
            <div key={p.id}>
              <div className="small faint" style={{ padding: "10px 16px 4px" }}>
                Plan v{p.revision}, replaced when what was left of the goal was planned again
              </div>
              {p.tasks.map((t) => (
                <TaskRow key={t.id} task={t} siblings={p.tasks} kinds={kinds} watch={watch} review={review} open={openTasks.has(t.id)}
                         toggle={() => toggleTask(t.id)} supervised={supervised} />
              ))}
            </div>
          ))}
          {!goal.phase && goal.state === "QUEUED" && (
            <Empty>{planning ? "The planner is working on this goal…" : position > 0
              ? "Waiting for the goals before it to finish; Loopn works on one goal of a project at a time."
              : "Waiting for the planner."}</Empty>
          )}
        </div>
      )}
    </section>
  );
}

function Blocked({ goal }: { goal: Goal }) {
  const [busy, run] = useAction();
  return (
    <div style={{ padding: "12px 16px 0" }}>
      <div className="callout bad row" style={{ alignItems: "flex-start" }}>
        <span className="grow">{goal.reason || "Blocked."}</span>
        {goal.replannable && goal.id && (
          <button className="btn sm" disabled={busy} title="Plan what is left of this goal again; what was merged stays"
                  onClick={() => run(() => api.replan(goal.id!), "Goal queued to be planned again")}>
            <RotateCcw size={13} /> Plan again
          </button>
        )}
      </div>
    </div>
  );
}

/** The goals this one builds on: it is planned only once each is done. The planner adds them; the owner can too. */
function RunsAfter({ goal, goals }: { goal: Goal; goals: Goal[] }) {
  const [busy, run] = useAction();
  const needs = goal.needs || [];
  const choices = goals.filter((o) => o.id && o.id !== goal.id && o.state !== "DONE" && o.state !== "MANUAL"
                                      && !needs.some((n) => n.id === o.id));
  if (!needs.length && !choices.length) return null;
  return (
    <div className="row wrap small" style={{ padding: "10px 16px 0", gap: 8 }}>
      <span className="faint">Runs after</span>
      {needs.length === 0 && <span className="faint">no other goal</span>}
      {needs.map((n) => (
        <span key={n.id} className="row" style={{ gap: 4 }} title={`${n.source === "planner" ? "The planner said" : "You said"}: ${n.why}`}>
          <Badge tone={n.state === "DONE" ? "ok" : n.state === "BLOCKED" ? "bad" : "neutral"}>
            {n.text.slice(0, 50)}{n.state === "DONE" ? " · done" : n.state === "BLOCKED" ? " · stuck" : ""}
          </Badge>
          <button className="btn sm ghost" disabled={busy} title="Do not wait for this goal"
                  onClick={() => run(() => api.needs(goal.id!, n.id, false), "The goal no longer waits for it")}>
            <X size={12} />
          </button>
        </span>
      ))}
      {choices.length > 0 && (
        <select value="" disabled={busy} onChange={(e) => {
          const other = e.target.value;
          if (other) run(() => api.needs(goal.id!, other, true), "The goal waits for it now");
        }}>
          <option value="">Add a goal it builds on…</option>
          {choices.map((o) => <option key={o.id!} value={o.id!}>{o.text.slice(0, 70)}</option>)}
        </select>
      )}
    </div>
  );
}

function PlanReview({ goal }: { goal: Goal }) {
  const phase = goal.phase!;
  const plan = phase.planned!;
  const [busy, run] = useAction();
  return (
    <div className="plan-review">
      <div className="callout info">
        <Inbox size={16} />
        <div className="grow">
          <strong>This plan needs your approval.</strong> {goal.reason ? <span>({goal.reason})</span> : null} It may change{" "}
          <code>{plan.scope.paths.join(", ")}</code>, with up to {plural(plan.limits.max_attempts, "attempt")} per task.
        </div>
      </div>
      {plan.tasks.map((t, i) => (
        <div className="plan-task" key={t.name}>
          <span className="plan-num">{i + 1}</span>
          <div>
            <div className="row wrap">
              <strong>{t.name}</strong>
              <Badge>{t.kind}</Badge>
              {t.after.length > 0 && <span className="small faint">after {t.after.join(", ")}</span>}
            </div>
            <div className="prose" style={{ marginTop: 4 }}>{t.acceptance}</div>
          </div>
        </div>
      ))}
      <div className="plan-actions">
        <span className="small faint grow mono">plan {phase.hash.slice(0, 12)}</span>
        <ConfirmButton label={<><X size={14} /> Reject</>} confirm="Click again to reject" className="btn danger" disabled={busy}
                       onConfirm={() => run(() => api.decide(phase.id, phase.hash, false), "Plan rejected")} />
        <button className="btn ok" disabled={busy} onClick={() => run(() => api.decide(phase.id, phase.hash, true), "Plan approved; tasks are queued")}>
          <Check size={14} /> Approve plan
        </button>
      </div>
    </div>
  );
}

function TaskRow({ task, siblings, kinds, watch, review, open, toggle, supervised }: {
  task: Task; siblings: Task[]; kinds: Map<string, string>; watch: (t: LiveTarget) => void; review: (t: DiffTarget) => void;
  open: boolean; toggle: () => void; supervised: boolean;
}) {
  const p = progress(task, siblings, supervised);
  const [label, tone] = TASK[task.state] || [task.state, "neutral"];
  const shown = p.running || p.last;
  const [busy, run] = useAction();
  const target: LiveTarget | null = p.running?.live
    ? { kind: "attempt", id: p.running.id, title: `${p.running.agent || "agent"} · ${task.name} · attempt ${p.running.n}`, running: true }
    : p.running && task.tests_live
      ? { kind: "tests", id: task.id, title: `Acceptance tests · ${task.name}`, running: true }
      : shown?.live
        ? { kind: "attempt", id: shown.id, title: `${shown.agent || "agent"} · ${task.name} · attempt ${shown.n}`, running: false }
        : null;
  const pr = safeUrl(shown?.pr_url);
  const changes = (a: { id: string; n: number; agent: string | null }) =>
    review({ attempt: a.id, title: `${task.name} · attempt ${a.n}${a.agent ? ` · ${a.agent}` : ""}` });
  return (
    <div className="task">
      <div className="task-row" onClick={toggle}>
        <div className="task-name">
          {shown?.agent ? <Vendor kind={kinds.get(shown.agent) || "mock"} /> : <span className="dot" />}
          <span className="ellipsis">{task.name}</span>
          <Badge tone={tone} dot={task.state === "ACTIVE"}>{label}</Badge>
        </div>
        <div className="steps-wrap"><Steps steps={p.steps} /></div>
        <div className={`task-note ${p.tone === "bad" || p.tone === "warn" ? p.tone : ""}`} title={p.note}>{p.note}</div>
        <div className="task-actions" onClick={(e) => e.stopPropagation()}>
          <span className="small faint nowrap">{task.used}/{task.max_attempts}</span>
          {shown?.pr && (pr ? (
            <a className="btn sm ghost" href={pr} target="_blank" rel="noopener noreferrer"><ExternalLink size={13} /> #{shown.pr}</a>
          ) : <span className="small faint">#{shown.pr}</span>)}
          {awaitsMerge(shown, supervised) ? (
            <button className="btn sm ok" title="Look at the change, then let it merge" onClick={() => changes(shown!)}>
              <GitMerge size={13} /> Review & merge
            </button>
          ) : shown?.changed && (
            <button className="btn sm ghost" title="What this attempt changed" onClick={() => changes(shown)}><FileDiff size={13} /> Changes</button>
          )}
          {target && <button className="btn sm" onClick={() => watch(target)}><Eye size={13} /> {target.running ? "Watch" : "Log"}</button>}
          {task.state === "BLOCKED" && task.tests > 0 && (
            <button className="btn sm ghost" disabled={busy} title="The acceptance tests, not the work, were wrong: have them written again, then retry"
                    onClick={() => run(() => api.retry(task.id, true, true), `${task.name}: new tests, then a new attempt`)}>
              <FlaskConical size={13} /> New tests
            </button>
          )}
          {task.state === "BLOCKED" && (
            <button className="btn sm" disabled={busy} onClick={() => run(() => api.retry(task.id), `${task.name}: retry queued`)}>
              <RotateCcw size={13} /> Retry
            </button>
          )}
          {(task.state === "QUEUED" || task.state === "ACTIVE") && (
            <ConfirmButton label={<Ban size={13} />} confirm="Cancel?" className="btn sm danger" disabled={busy}
                           onConfirm={() => run(() => api.cancel(task.id), `${task.name}: cancelled`)} />
          )}
        </div>
      </div>
      {open && (
        <div className="task-detail">
          <div>
            <h4>What was asked</h4>
            <div className="prose">{task.acceptance}</div>
            {task.after.length > 0 && <div className="small faint" style={{ marginTop: 8 }}>Runs after {task.after.join(", ")}</div>}
            {task.tests > 0 && <div className="small faint" style={{ marginTop: 4 }}>{task.tests} hidden acceptance test file{task.tests > 1 ? "s" : ""}</div>}
          </div>
          <div>
            <h4>Attempts</h4>
            {task.attempts.length === 0 && <div className="small faint">None yet.</div>}
            <div className="attempts">
              {task.attempts.map((a) => {
                const url = safeUrl(a.pr_url);
                return (
                  <div className="attempt" key={a.id}>
                    <strong>#{a.n}</strong>
                    {a.agent && <><Vendor kind={kinds.get(a.agent) || "mock"} /><span className="muted">{a.agent}</span></>}
                    <span className="grow ellipsis faint" title={a.detail || ""}>{a.detail || a.stage.toLowerCase()}</span>
                    {a.pr && (url ? <a href={url} target="_blank" rel="noopener noreferrer">PR #{a.pr}</a> : <span>PR #{a.pr}</span>)}
                    <Badge tone={a.state === "DONE" ? "ok" : a.state === "FAILED" ? "bad" : a.state === "RUNNING" ? "info" : "neutral"}>
                      {a.state === "DONE" ? "merged" : a.state.toLowerCase()}
                    </Badge>
                    {a.changed && <button className="btn sm ghost icon" title="Show the change" onClick={() => changes(a)}><FileDiff size={13} /></button>}
                    {a.live && <button className="btn sm ghost icon" title="Show log"
                      onClick={() => watch({ kind: "attempt", id: a.id, title: `${a.agent || "agent"} · ${task.name} · attempt ${a.n}`, running: a.state === "RUNNING" })}><Eye size={13} /></button>}
                  </div>
                );
              })}
            </div>
            <div style={{ marginTop: 10 }}><Steps steps={p.steps} labels /></div>
          </div>
        </div>
      )}
    </div>
  );
}
