import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowDown, ArrowUp, Bell, Brain, Dices, FlaskConical, Hammer, Minus, Plus, RotateCcw, Save, Send, ShieldCheck } from "lucide-react";
import { api, type Change, type Settings as Shown, type State } from "./api";
import { kindLabel } from "./format";
import { Badge, Card, Empty, Vendor, useAction, useToast } from "./ui";

type Draft = {
  models: Record<string, string>;
  efforts: Record<string, string>;
  order: string[];
  planners: string[] | null;
  testers: string[] | null;
  autonomy: Shown["autonomy"];
  desktop: boolean;
  ntfy: string;
};

const draftOf = (s: Shown): Draft => ({
  models: Object.fromEntries(s.agents.map((a) => [a.name, a.model || ""])),
  efforts: Object.fromEntries(s.agents.map((a) => [a.name, a.effort || ""])),
  order: [...s.routing.order],
  planners: s.routing.planners && [...s.routing.planners],
  testers: s.routing.testers && [...s.routing.testers],
  autonomy: s.autonomy,
  desktop: s.notify.desktop,
  ntfy: s.notify.ntfy,
});

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** The changes the page sends: only what differs from the file as it was read. */
function changes(from: Draft, to: Draft): Change[] {
  const out: Change[] = [];
  for (const name of Object.keys(to.models)) {
    if (to.models[name].trim() !== from.models[name]) out.push({ path: ["agents", name, "model"], value: to.models[name].trim() || null });
    if (to.efforts[name] !== from.efforts[name]) out.push({ path: ["agents", name, "effort"], value: to.efforts[name] || null });
  }
  if (!same(to.order, from.order)) out.push({ path: ["routing", "order"], value: to.order });
  if (to.planners && !same(to.planners, from.planners)) out.push({ path: ["planner", "agents"], value: to.planners });
  if (to.testers && !same(to.testers, from.testers)) out.push({ path: ["tester", "agents"], value: to.testers });
  if (to.autonomy !== from.autonomy) out.push({ path: ["policy", "autonomy", "level"], value: to.autonomy });
  if (to.desktop !== from.desktop) out.push({ path: ["notify", "desktop"], value: to.desktop });
  if (to.ntfy.trim() !== from.ntfy) out.push({ path: ["notify", "ntfy"], value: to.ntfy.trim() || null });
  return out;
}

const LEVELS: { id: Shown["autonomy"]; title: string; text: string }[] = [
  { id: "supervised", title: "Supervised", text: "You approve each plan, and you let each pull request merge after its checks pass." },
  { id: "assisted", title: "Assisted", text: "You approve each plan; Loopn merges pull requests that pass their checks." },
  { id: "autonomous", title: "Autonomous", text: "Plans within the policy's limits start at once, and Loopn merges what passes its checks." },
];

// The public ntfy server, for people with none of their own. It is only text here: the controller posts the notices,
// and this page's policy lets it reach nothing but Loopn itself.
const NTFY = "https://ntfy.sh";

function randomTopic() {
  const bytes = crypto.getRandomValues(new Uint8Array(15));
  return "loopn-" + Array.from(bytes, (b) => "abcdefghijklmnopqrstuvwxyz0123456789"[b % 36]).join("");
}

export function Settings({ state, onSaved }: { state: State; onSaved: () => void }) {
  const [shown, setShown] = useState<Shown | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState("");
  const [busy, run] = useAction();
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      const s = await api.settings();
      setShown(s);
      setDraft(draftOf(s));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const original = useMemo(() => (shown ? draftOf(shown) : null), [shown]);
  const pending = original && draft ? changes(original, draft) : [];

  if (error) return <Card><div className="callout bad">{error}</div></Card>;
  if (!shown || !draft || !original) return <Card><Empty>Reading loopn.toml…</Empty></Card>;

  const set = (patch: Partial<Draft>) => setDraft({ ...draft, ...patch });
  const save = () => run(async () => {
    const result = await api.saveSettings(pending);
    if (result.policy && (result.policy.plans || result.policy.tasks))
      toast(`Autonomy changed: ${result.policy.plans} approved plan(s) wait for you to approve them again`);
    await load();
    onSaved();
  }, "Saved to loopn.toml; the running controller applies it now");
  const names = shown.agents.map((a) => a.name);

  return (
    <div className="stack">
      {state.controller.restart && (
        <div className="callout warn">{state.controller.restart.join(" ")}</div>
      )}
      <Card title="Models" hint="each agent's model and reasoning effort">
        <div className="settings-agents">
          {shown.agents.map((a) => (
            <div className="settings-agent" key={a.name}>
              <div className="row">
                <Vendor kind={a.kind} />
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600 }}>{a.name}</div>
                  <div className="tiny faint">{kindLabel(a.kind)} · {a.account}</div>
                </div>
              </div>
              {a.kind === "mock" ? <span className="small faint">scripted: no model</span> : (
                <>
                  <label className="field">
                    <span>Model</span>
                    <input type="text" list={`models-${a.name}`} value={draft.models[a.name]} placeholder="the CLI's default"
                           spellCheck={false} maxLength={80}
                           onChange={(e) => set({ models: { ...draft.models, [a.name]: e.target.value } })} />
                    <datalist id={`models-${a.name}`}>{a.models.map((m) => <option key={m} value={m} />)}</datalist>
                  </label>
                  <label className="field">
                    <span>Effort</span>
                    <select value={draft.efforts[a.name]} onChange={(e) => set({ efforts: { ...draft.efforts, [a.name]: e.target.value } })}>
                      <option value="">the CLI's default</option>
                      {[...new Set([...a.efforts, ...(draft.efforts[a.name] ? [draft.efforts[a.name]] : [])])].map((x) => <option key={x} value={x}>{x}</option>)}
                    </select>
                  </label>
                </>
              )}
            </div>
          ))}
        </div>
      </Card>

      <Card title="Routing" hint="who does each job, tried in this order">
        <div className="flow">
          {draft.planners && <Team icon={<Brain size={14} />} title="Plan" desc="turns a goal into tasks" all={names} team={draft.planners}
                                   onChange={(t) => set({ planners: t })} />}
          <Team icon={<Hammer size={14} />} title="Implement" desc="writes the change" all={names} team={draft.order} onChange={(t) => set({ order: t })} />
          {draft.testers && <Team icon={<FlaskConical size={14} />} title="Test" desc="writes hidden acceptance tests" all={names} team={draft.testers}
                                  onChange={(t) => set({ testers: t })} />}
        </div>
        <p className="small faint" style={{ margin: "12px 0 0" }}>
          When an agent's subscription runs out, its work goes to the next agent in the same list until the limit resets.
          {!draft.planners && " Planning is scripted in this configuration."}{!draft.testers && " Hidden acceptance tests are off."}
        </p>
      </Card>

      <Card title={<span className="row"><ShieldCheck size={15} /> Autonomy</span>} hint="what Loopn may do without asking">
        <div className="levels" role="radiogroup" aria-label="Autonomy level">
          {LEVELS.map((l) => (
            <button key={l.id} role="radio" aria-checked={draft.autonomy === l.id} className={`level${draft.autonomy === l.id ? " on" : ""}`}
                    onClick={() => set({ autonomy: l.id })}>
              <strong>{l.title}</strong>
              <span>{l.text}</span>
            </button>
          ))}
        </div>
        {draft.autonomy !== original.autonomy && (
          <div className="callout warn" style={{ marginTop: 12 }}>
            {draft.autonomy === "autonomous"
              ? "Loopn will approve plans that stay within the policy's limits and merge pull requests without asking you. "
              : ""}
            Changing the level is a policy change: plans approved under the old level pause until you approve them again.
          </div>
        )}
      </Card>

      <Card title={<span className="row"><Bell size={15} /> Notifications</span>} hint="when a plan or pull request waits for you, a task is blocked, a login needs you, or a goal is done">
        <div className="stack" style={{ gap: 14 }}>
          <label className="toggle">
            <input type="checkbox" checked={draft.desktop} onChange={(e) => set({ desktop: e.target.checked })} />
            <span>
              <strong>Desktop notices</strong> on the machine running Loopn
              {!shown.notify.desktop_available && <span className="small faint"> (notify-send is not installed there, so none show)</span>}
            </span>
          </label>
          <div>
            <label className="field wide">
              <span>Phone, through ntfy</span>
              <div className="row">
                <input type="text" value={draft.ntfy} spellCheck={false} placeholder={`${NTFY}/a-long-random-name`}
                       onChange={(e) => set({ ntfy: e.target.value })} />
                <button className="btn" type="button" title="Use a new random topic on ntfy.sh"
                        onClick={() => set({ ntfy: `${NTFY}/${randomTopic()}` })}><Dices size={14} /> Random topic</button>
              </div>
            </label>
            <p className="small faint" style={{ margin: "6px 0 0" }}>
              Install the free ntfy app and subscribe to the same topic. Anyone who knows a topic's name can read it, so keep
              it long and random; notices carry your goals' words. Leave it empty to turn phone notices off.
            </p>
          </div>
          <BrowserNotices />
          <div className="row">
            <button className="btn" disabled={busy || pending.some((c) => c.path[0] === "notify")}
                    title={pending.some((c) => c.path[0] === "notify") ? "Save first" : "Send a notice everywhere that is set up"}
                    onClick={() => run(async () => {
                      const r = await api.testNotice();
                      const sent = Object.entries(r.delivered);
                      toast(sent.map(([k, ok]) => `${k}: ${ok ? "sent" : "failed"}`).join(" · "), sent.some(([, ok]) => !ok));
                    })}>
              <Send size={14} /> Send a test notice
            </button>
          </div>
        </div>
      </Card>

      <div className="savebar">
        <span className="small faint grow mono ellipsis" title={shown.file}>{shown.file}</span>
        {pending.length > 0 && <Badge tone="warn">{pending.length} unsaved</Badge>}
        <button className="btn" disabled={busy || !pending.length} onClick={() => setDraft(draftOf(shown))}><RotateCcw size={14} /> Undo</button>
        <button className="btn primary" disabled={busy || !pending.length} onClick={save}><Save size={14} /> Save</button>
      </div>
    </div>
  );
}

/** One job's agents in order: move them up and down, add or take out (one must stay). */
function Team({ icon, title, desc, all, team, onChange }: {
  icon: React.ReactNode; title: string; desc: string; all: string[]; team: string[]; onChange: (t: string[]) => void;
}) {
  const move = (i: number, by: number) => {
    const next = [...team];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    onChange(next);
  };
  const out = all.filter((n) => !team.includes(n));
  return (
    <div className="flow-col">
      <div className="flow-head">{icon} {title}</div>
      <div className="flow-desc">{desc}</div>
      {team.map((name, i) => (
        <div className="agent-pill" key={name}>
          <span className="rank">#{i + 1}</span>
          <div className="name ellipsis grow">{name}</div>
          <button className="btn sm ghost icon" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move ${name} up`}><ArrowUp size={13} /></button>
          <button className="btn sm ghost icon" disabled={i === team.length - 1} onClick={() => move(i, 1)} aria-label={`Move ${name} down`}><ArrowDown size={13} /></button>
          <button className="btn sm ghost icon" disabled={team.length === 1} onClick={() => onChange(team.filter((n) => n !== name))}
                  aria-label={`Take ${name} out`} title={team.length === 1 ? "One agent must stay" : "Take out"}><Minus size={13} /></button>
        </div>
      ))}
      {out.map((name) => (
        <button className="agent-pill add" key={name} onClick={() => onChange([...team, name])}>
          <Plus size={13} /> <span className="ellipsis">{name}</span>
        </button>
      ))}
    </div>
  );
}

const NOTICES = "loopn-browser-notices";

export const browserNoticesOn = () => {
  try {
    return localStorage.getItem(NOTICES) === "on" && "Notification" in window && Notification.permission === "granted";
  } catch {
    return false;
  }
};

/** Notices from this browser tab while it is in the background. They are kept to this browser. */
function BrowserNotices() {
  const [on, setOn] = useState(browserNoticesOn);
  const supported = "Notification" in window;
  const denied = supported && Notification.permission === "denied";
  const flip = async (want: boolean) => {
    if (want && Notification.permission !== "granted" && (await Notification.requestPermission()) !== "granted") return setOn(false);
    try {
      localStorage.setItem(NOTICES, want ? "on" : "off");
    } catch {
      /* storage blocked: lasts until the page is closed */
    }
    setOn(want);
  };
  return (
    <label className="toggle">
      <input type="checkbox" checked={on} disabled={!supported || denied} onChange={(e) => flip(e.target.checked)} />
      <span>
        <strong>This browser</strong> shows a notice while this tab is in the background
        {!supported && <span className="small faint"> (this browser cannot)</span>}
        {denied && <span className="small faint"> (blocked in the browser's site settings)</span>}
      </span>
    </label>
  );
}
