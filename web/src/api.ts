// What `GET /api/state` returns (loopn/server.py, Dashboard._state) and the calls that change state.

export type Window = "5h" | "7d";
export interface Usage { runs: number; seconds: number; limited: number; jobs?: Record<string, number> }
export interface Role { role: "plan" | "implement" | "test"; rank: number }
export type Health = "ready" | "quota_exhausted" | "auth_expired" | string;

export interface Agent {
  name: string;
  kind: string;
  model: string | null;
  effort: string | null;
  account: string;
  roles: Role[];
  status: Health;
  until: number | null;
  reason: string;
  reported_by: string | null;
  judged: number;
  merged: number;
  usage: Record<Window, Usage>;
}

/** One of a subscription's limits, as its CLI reports it: `used` is a percentage. */
export interface LimitWindow { name: string; used: number | null; resets_at: number | null; status: string | null }
/** The latest reading of a login's limits: from a run's own output ("run") or a check that costs nothing ("check"). */
export interface Limits { plan: string | null; windows: LimitWindow[]; source: string; at: number }

export interface Account {
  name: string;
  kind: string;
  agents: string[];
  status: Health;
  until: number | null;
  reason: string;
  reported_by: string | null;
  usage: Record<Window, Usage>;
  limits: Limits | null;
}

export interface Attempt {
  id: string; n: number; state: string; stage: string; agent: string | null;
  pr: number | null; pr_url: string | null; branch: string | null; merging: boolean;
  /** It has a change to show (GET /api/attempts/<id>/diff). */
  changed: boolean;
  /** The pull request's head commit, once published. */
  commit: string | null;
  /** The owner let this pull request merge at `commit` (supervised projects). */
  merge_approved: boolean;
  detail: string | null; started: number; ended: number | null; live: boolean;
}

export interface Task {
  id: string; name: string; kind: string; state: string; reason: string | null; after: string[];
  acceptance: string; used: number; max_attempts: number; tests: number; tests_live: boolean; attempts: Attempt[];
}

export interface PlannedTask { name: string; kind: string; after: string[]; acceptance: string }

export interface Phase {
  id: string; revision: number; state: string; hash: string;
  planned: { tasks: PlannedTask[]; limits: Record<string, number>; scope: { paths: string[] } } | null;
  tasks: Task[];
}

export interface Goal {
  id: string | null; text: string; state: string; reason: string | null; created: number | null;
  plan_live: boolean; replannable: boolean; phase: Phase | null;
  /** How many times Loopn planned what was left of the goal by itself. */
  replans: number;
  /** The plans the goal had before it was planned again, that ran, oldest first. */
  earlier: Phase[];
  /** The goals it builds on: it is planned only once each of them is done. */
  needs: Need[];
}

export interface Need { id: string; text: string; state: string; why: string; source: "planner" | "owner" }

export interface LoopnEvent { seq: number; at: number; entity: string; id: string; action: string; detail: Record<string, unknown> }
export interface Run { agent: string; job: string; started: number; ended: number; status: string }

export interface State {
  now: number;
  project: { name: string; repository: string; base: string | null; autonomy: string | null; url: string | null } | null;
  controller: {
    running: boolean; last_seen?: number | null; paused: { by: string; at: number | null } | null;
    /** What changed in loopn.toml that the running controller could not apply, as one line. */
    restart: string[] | null;
    /** When the owner last asked for the limits to be read again. */
    limits_requested: number | null;
  };
  agents: Agent[];
  accounts: Account[];
  counts: { tasks: Record<string, number>; goals: Record<string, number>; attempts: number; merged: number; prs: number };
  runs: Run[];
  goals: Goal[];
  events: LoopnEvent[];
}

export interface DiffFile { path: string; added: number | null; removed: number | null; binary: boolean }
export interface Diff { base: string; head: string; pr: boolean; files: DiffFile[]; diff: string; cut: boolean }

export interface SettingsAgent {
  name: string; kind: string; model: string | null; effort: string | null; account: string; models: string[]; efforts: string[];
}
export interface Settings {
  file: string;
  agents: SettingsAgent[];
  routing: { order: string[]; planners: string[] | null; testers: string[] | null };
  autonomy: "autonomous" | "assisted" | "supervised";
  notify: { desktop: boolean; ntfy: string; desktop_available: boolean };
}
export interface Change { path: string[]; value: unknown }

/** A sign-in started from the page: the CLI's own login command, and what it printed. */
export interface LoginRun {
  id: string; kind: "claude" | "codex"; account: string; purpose: "add" | "renew";
  state: "waiting" | "checking" | "done" | "failed" | "cancelled" | "expired";
  link: string | null; code: string | null; message: string; started: number; ended: number | null;
  result: { account?: string; agents?: string[]; cleared?: string[] } | null;
  can_paste: boolean;
}
export interface Logins { runs: LoginRun[]; kinds: Record<"claude" | "codex", { installed: boolean }>; folder: string }

export interface LiveEvent { at: number | null; k: string; x: string }
export interface LiveChunk { events: LiveEvent[]; next: number; age: number | null; reset: boolean; more: boolean }
export type LiveKind = "attempt" | "plan" | "tests";

// ---- access token: from the URL fragment that `loopn serve` prints, kept for this tab only ------------------

const KEY = "loopn-token";
let token = "";

export function initToken(): string {
  const given = /[#&]token=([^&]+)/.exec(location.hash);
  if (given) {
    token = decodeURIComponent(given[1]);
    history.replaceState(null, "", location.pathname + location.search);
  }
  try {
    if (token) sessionStorage.setItem(KEY, token);
    else token = sessionStorage.getItem(KEY) || "";
  } catch {
    /* storage is blocked: the token lives in this page until it is closed */
  }
  return token;
}

export function setToken(value: string) {
  token = value.trim();
  try {
    sessionStorage.setItem(KEY, token);
  } catch {
    /* see above */
  }
}

export class AuthError extends Error {}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...init,
    cache: "no-store",
    signal: AbortSignal.timeout(10_000),
    headers: { ...(init.headers || {}), Authorization: "Bearer " + token },
  });
  let data: unknown = {};
  try {
    data = await res.json();
  } catch {
    /* no body */
  }
  if (res.status === 401) throw new AuthError("That token was not accepted.");
  if (!res.ok) throw new Error((data as { error?: string }).error || res.statusText);
  return data as T;
}

const post = <T>(path: string, body: unknown = {}) =>
  call<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const api = {
  state: () => call<State>("/api/state"),
  live: (kind: LiveKind, id: string, after: number) => call<LiveChunk>(`/api/live/${kind}/${id}?after=${after}`),
  addGoal: (text: string) => post<{ id: string }>("/api/goals", { text }),
  decide: (phase: string, hash: string, approve: boolean) => post<{ result: string }>(`/api/phases/${phase}/decision`, { hash, approve }),
  cancel: (task: string) => post<{ state: string }>(`/api/tasks/${task}/cancel`),
  retry: (task: string, newAttempt = false, newTests = false) =>
    post<{ how: string; n: number; of: number }>(`/api/tasks/${task}/retry`, { new_attempt: newAttempt, new_tests: newTests }),
  replan: (goal: string) => post<{ state: string }>(`/api/goals/${goal}/retry`),
  needs: (goal: string, other: string, wait: boolean) =>
    post<{ needs: string[] }>(`/api/goals/${goal}/needs`, { goal: other, wait }),
  pause: (paused: boolean) => post<{ changed: boolean }>("/api/control", { paused }),
  ready: (agent: string) => post<{ cleared: string[]; agents: string[] }>(`/api/agents/${encodeURIComponent(agent)}/ready`),
  diff: (attempt: string) => call<Diff>(`/api/attempts/${attempt}/diff`),
  merge: (attempt: string, sha: string) => post<{ approved: boolean }>(`/api/attempts/${attempt}/merge`, { sha }),
  settings: () => call<Settings>("/api/settings"),
  saveSettings: (changes: Change[]) =>
    post<{ saved: boolean; policy?: { plans: number; tasks: number; waiting: number } | null }>("/api/settings", { changes }),
  refreshLimits: () => post<{ requested: boolean }>("/api/limits/refresh"),
  testNotice: () => post<{ delivered: Record<string, boolean> }>("/api/notify/test"),
  logins: () => call<Logins>("/api/logins"),
  addLogin: (kind: string, label: string, first: boolean) => post<LoginRun>("/api/logins", { kind, label, first }),
  renewLogin: (account: string) => post<LoginRun>("/api/logins", { account }),
  pasteCode: (run: string, code: string) => post<LoginRun>(`/api/logins/${run}/code`, { code }),
  cancelLogin: (run: string) => post<LoginRun>(`/api/logins/${run}/cancel`),
  removeAccount: (account: string) => post<{ removed: string[] }>("/api/accounts/remove", { account }),
};
