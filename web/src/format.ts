// Small formatting helpers and the vocabulary the page uses for Loopn's states.
import type { Attempt, Task } from "./api";

let skew = 0; // server clock minus this browser's clock, in seconds
export const setSkew = (serverNow: number) => {
  skew = serverNow - Date.now() / 1000;
};
export const now = () => Date.now() / 1000 + skew;

export function ago(ts: number | null | undefined): string {
  if (!ts) return "";
  const s = Math.max(0, now() - ts);
  if (s < 5) return "just now";
  if (s < 90) return `${Math.round(s)}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 129600) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

export function until(ts: number | null | undefined): string {
  if (!ts) return "";
  const s = Math.max(0, ts - now());
  if (s < 90) return `${Math.round(s)}s`;
  if (s < 5400) return `${Math.round(s / 60)}m`;
  return `${(s / 3600).toFixed(1)}h`;
}

/** When a limit resets: the time within the next 20 hours, the day and time within the week, else the date. */
export function resetsAt(ts: number | null | undefined): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const away = ts - now();
  if (away < 20 * 3600) return time;
  if (away < 6 * 86400) return `${d.toLocaleDateString([], { weekday: "short" })} ${time}`;
  return d.toLocaleDateString([], { day: "numeric", month: "short" });
}

/** How full a limit is, as a tone. */
export const fullness = (used: number | null | undefined): Tone =>
  used === null || used === undefined ? "neutral" : used >= 90 ? "bad" : used >= 70 ? "warn" : "ok";

export const planLabel = (plan: string | null | undefined) => (plan ? plan[0].toUpperCase() + plan.slice(1) : "");

export function duration(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

export const plural = (n: number, one: string, many = one + "s") => `${n} ${n === 1 ? one : many}`;
export const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export const safeUrl = (url: string | null | undefined) => (url && /^https?:\/\//.test(url) ? url : undefined);

export type Tone = "neutral" | "info" | "ok" | "warn" | "bad" | "accent";

export const GOAL: Record<string, [string, Tone]> = {
  QUEUED: ["Queued", "neutral"], PLANNED: ["Plan ready", "info"], NEEDS_OWNER: ["Needs you", "warn"],
  RUNNING: ["Running", "info"], DONE: ["Done", "ok"], BLOCKED: ["Blocked", "bad"], MANUAL: ["Manual plan", "neutral"],
};
export const TASK: Record<string, [string, Tone]> = {
  QUEUED: ["Queued", "neutral"], ACTIVE: ["Running", "info"], STOPPING: ["Stopping", "warn"], COMPLETED: ["Merged", "ok"],
  BLOCKED: ["Blocked", "bad"], CANCELLED: ["Cancelled", "neutral"],
};
export const HEALTH: Record<string, [string, Tone]> = {
  ready: ["Ready", "ok"], quota_exhausted: ["Out of quota", "warn"], auth_expired: ["Login expired", "bad"], not_installed: ["CLI not found", "bad"],
};
export const ROLE: Record<string, string> = { plan: "Plan", implement: "Implement", test: "Test" };

export const STEPS = ["Prepare", "Agent", "Verify", "Publish", "CI", "Merge"];
export const STAGES = ["CLAIMED", "WORKSPACE", "FROZEN", "VERIFIED", "PUBLISHED", "CI_GREEN"];
const DOING = [
  "choosing an agent and writing acceptance tests", "the agent is working", "running the project's tests and the acceptance tests",
  "pushing the branch and opening the pull request", "waiting for CI on the pushed commit", "merging the pull request",
];

export type Step = "done" | "active" | "hold" | "failed" | "todo";

/** Whether the owner has to let this attempt's pull request merge: a supervised project, checks passed, not yet let. */
export const awaitsMerge = (a: Attempt | null, supervised: boolean) =>
  !!a && supervised && a.state === "RUNNING" && a.stage === "CI_GREEN" && !a.merge_approved && !!a.commit;

/** Where a task is: its six stage segments and a sentence about what it is doing or why it stopped. */
export function progress(task: Task, siblings: Task[], supervised = false): {
  steps: Step[]; note: string; tone: Tone; running: Attempt | null; last: Attempt | null;
} {
  const last = task.attempts[task.attempts.length - 1] || null;
  const running = last && last.state === "RUNNING" ? last : null;
  const at = (a: Attempt) => Math.max(0, STAGES.indexOf(a.stage));
  let steps: Step[] = STEPS.map(() => "todo");
  let note = "";
  let tone: Tone = "neutral";
  if (task.state === "COMPLETED") {
    steps = steps.map(() => "done");
    note = last?.pr ? `merged as PR #${last.pr} on attempt ${last.n}` : "merged";
    tone = "ok";
  } else if (running) {
    const i = at(running);
    const waiting = (running.detail || "").startsWith("waiting");
    const turn = running.stage === "VERIFIED" && !running.merging;
    const owner = awaitsMerge(running, supervised);
    steps = steps.map((_, j) => (j < i ? "done" : j === i ? (waiting || turn || owner ? "hold" : "active") : "todo"));
    note = waiting ? running.detail || "" : owner ? `PR #${running.pr} passed its checks; waits for you to let it merge`
      : turn ? `attempt ${running.n}: waiting for its turn to merge`
      : running.stage === "CI_GREEN" && supervised ? `attempt ${running.n}: you let it merge; merging` : `attempt ${running.n}: ${DOING[i]}`;
    tone = waiting || turn || owner ? "warn" : "info";
  } else if (task.state === "BLOCKED" && last) {
    const i = at(last);
    steps = steps.map((_, j) => (j < i ? "done" : j === i ? "failed" : "todo"));
    note = task.reason || last.detail || "blocked";
    tone = "bad";
  } else if (task.state === "QUEUED") {
    const waitingOn = task.after.filter((d) => siblings.find((t) => t.name === d)?.state !== "COMPLETED");
    note = waitingOn.length ? `waiting for ${waitingOn.join(", ")}` : last ? `queued for another attempt: ${last.detail || ""}` : "queued";
  } else if (task.state === "CANCELLED") {
    note = task.reason || "cancelled";
  }
  return { steps, note, tone, running, last };
}

export function kindLabel(kind: string): string {
  return kind === "claude" ? "Claude" : kind === "codex" ? "Codex" : kind === "mock" ? "Script" : kind;
}
