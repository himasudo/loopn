import type { LoopnEvent, State } from "./api";
import { STEPS, STAGES, type Tone } from "./format";

export interface Names { goal: Map<string, string>; task: Map<string, string>; attempt: Map<string, string> }

export function names(state: State): Names {
  const goal = new Map<string, string>();
  const task = new Map<string, string>();
  const attempt = new Map<string, string>();
  for (const g of state.goals) {
    if (g.id) goal.set(g.id, g.text);
    for (const t of g.phase?.tasks || []) {
      task.set(t.id, t.name);
      for (const a of t.attempts) attempt.set(a.id, `${t.name} #${a.n}`);
    }
  }
  return { goal, task, attempt };
}

const short = (text: string, n = 48) => (text.length > n ? text.slice(0, n - 1) + "…" : text);

/** A sentence for one event, and how it should look. */
export function describe(e: LoopnEvent, n: Names): { text: string; tone: Tone } {
  const d = e.detail || {};
  const goal = n.goal.get(e.id);
  const task = n.task.get(e.id);
  const attempt = n.attempt.get(e.id) || "an attempt";
  switch (`${e.entity}.${e.action}`) {
    case "goal.added": return { text: `Goal added: ${short(goal || "")}`, tone: "info" };
    case "goal.planned": return { text: `Plan written for “${short(goal || "a goal")}”`, tone: "info" };
    case "goal.retried": return { text: `Goal sent back to the planner: ${short(goal || "")}`, tone: "info" };
    case "goal.state": {
      const state = String(d.state || "");
      const tone: Tone = state === "DONE" ? "ok" : state === "BLOCKED" ? "bad" : state === "NEEDS_OWNER" ? "warn" : "info";
      return { text: `Goal ${state.toLowerCase().replace("_", " ")}${d.reason ? `: ${short(String(d.reason), 70)}` : ""}`, tone };
    }
    case "phase.proposed": return { text: "Plan proposed", tone: "info" };
    case "phase.approved_again": return { text: "Plan approved again under the current policy", tone: "ok" };
    case "approval.requested": return { text: "Approval requested", tone: "neutral" };
    case "approval.granted": return { text: d.again ? "Plan approved again" : "Plan approved", tone: "ok" };
    case "attempt.claimed": return { text: `Started ${attempt}`, tone: "info" };
    case "attempt.stage": {
      if (d.agent_unavailable) return { text: `${d.agent_unavailable} unavailable; rerouting ${attempt}`, tone: "warn" };
      const i = STAGES.indexOf(String(d.stage));
      const label = i >= 0 ? ["prepared", "agent started", "agent finished; verifying", "verified", "pull request opened", "CI green"][i] : String(d.stage);
      return { text: `${attempt}: ${label}${d.pr_number ? ` (PR #${d.pr_number})` : ""}${d.adapter ? ` · ${d.adapter}` : ""}`, tone: i === 5 || i === 3 ? "ok" : "neutral" };
    }
    case "attempt.verdict": return { text: `${attempt}: verdict recorded`, tone: "neutral" };
    case "attempt.merge_approved": return { text: `${attempt}: ${d.by ? `${d.by} let it merge` : "let merge"}`, tone: "ok" };
    case "attempt.integrating": return { text: `${attempt}: merging`, tone: "info" };
    case "attempt.resumed": return { text: `${attempt} resumed at ${STEPS[STAGES.indexOf(String(d.stage))] || d.stage}`, tone: "info" };
    case "attempt.ended": {
      const state = String(d.state || "");
      return { text: `${attempt} ${state === "DONE" ? "merged" : state.toLowerCase() || "ended"}${d.reason ? `: ${short(String(d.reason), 80)}` : ""}`, tone: state === "DONE" ? "ok" : state === "FAILED" ? "bad" : "neutral" };
    }
    case "task.retried": return { text: `${task || "Task"} retried (${d.how})`, tone: "info" };
    case "task.cancel_requested": return { text: `${task || "Task"} cancelled`, tone: "warn" };
    case "task.hidden_tests_set": return { text: `${task || "Task"}: acceptance tests written`, tone: "neutral" };
    case "task.hidden_tests_dropped": return { text: `${task || "Task"}: acceptance tests dropped${d.by === "owner" ? " by the owner; they will be written again" : ""}`, tone: "neutral" };
    case "agent.unavailable": return { text: `${e.id}: ${String(d.status || "").replace("_", " ")}`, tone: "warn" };
    case "agent.ready": return { text: `${e.id} marked ready`, tone: "ok" };
    case "controller.paused": return { text: `Paused by ${d.by}`, tone: "warn" };
    case "controller.resumed": return { text: `Resumed by ${d.by}`, tone: "ok" };
    case "operation.intent": return { text: `GitHub: ${String(d.kind || "").replace(/_/g, " ")}`, tone: "neutral" };
    case "operation.confirmed": return { text: "GitHub confirmed the operation", tone: "neutral" };
    case "project.registered": return { text: `Project registered: ${d.repository}`, tone: "info" };
    case "project.policy_changed": return { text: "Project policy changed", tone: "warn" };
    default: return { text: `${e.entity} ${e.action.replace(/_/g, " ")}`, tone: "neutral" };
  }
}
