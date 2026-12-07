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

export interface Account {
  name: string;
  kind: string;
  agents: string[];
  status: Health;
  until: number | null;
  reason: string;
  reported_by: string | null;
  usage: Record<Window, Usage>;
}

export interface Attempt {
  id: string; n: number; state: string; stage: string; agent: string | null;
  pr: number | null; pr_url: string | null; branch: string | null; merging: boolean;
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
}

export interface LoopnEvent { seq: number; at: number; entity: string; id: string; action: string; detail: Record<string, unknown> }
export interface Run { agent: string; job: string; started: number; ended: number; status: string }

export interface State {
  now: number;
  project: { name: string; repository: string; base: string | null; autonomy: string | null; url: string | null } | null;
  controller: { running: boolean; last_seen?: number | null; paused: { by: string; at: number | null } | null };
  agents: Agent[];
  accounts: Account[];
  counts: { tasks: Record<string, number>; goals: Record<string, number>; attempts: number; merged: number; prs: number };
  runs: Run[];
  goals: Goal[];
  events: LoopnEvent[];
}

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
  pause: (paused: boolean) => post<{ changed: boolean }>("/api/control", { paused }),
  ready: (agent: string) => post<{ cleared: string[]; agents: string[] }>(`/api/agents/${encodeURIComponent(agent)}/ready`),
};
