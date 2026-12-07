import { Brain, FlaskConical, Hammer } from "lucide-react";
import type { State } from "./api";
import { HEALTH, ROLE, duration, kindLabel, until } from "./format";
import { AddAccountButton } from "./Logins";
import { Accounts, RefreshLimits, Routing } from "./Overview";
import { Badge, Card, Vendor } from "./ui";

const ICON = { plan: <Brain size={12} />, implement: <Hammer size={12} />, test: <FlaskConical size={12} /> };

export function Agents({ state }: { state: State }) {
  return (
    <div className="stack">
      <div className="grid two">
        <Card title="Model routing" hint="from [planner], [routing] and [tester] in loopn.toml">
          <Routing agents={state.agents} />
          <p className="small faint" style={{ margin: "14px 0 0" }}>
            A bigger model plans; efficient models implement and write the hidden tests. When one subscription runs out, its
            work moves to the next agent in each list. A retried task goes to an agent that has not failed it yet.
          </p>
        </Card>
        <Card title="Subscriptions" right={<div className="row"><AddAccountButton accounts={state.accounts} /><RefreshLimits state={state} /></div>}>
          <Accounts accounts={state.accounts} detailed />
        </Card>
      </div>
      <Card title="Agents" hint={`${state.agents.length} configured`} bodyClass="">
        <div style={{ overflowX: "auto" }}>
          <table className="table">
            <thead>
              <tr>
                <th>Agent</th><th>Model</th><th>Roles</th><th>Status</th>
                <th className="num">Merged</th><th className="num">Runs 5h</th><th className="num">Time 5h</th><th className="num">Runs 7d</th>
              </tr>
            </thead>
            <tbody>
              {state.agents.map((a) => {
                const [label, tone] = HEALTH[a.status] || [a.status, "warn" as const];
                return (
                  <tr key={a.name}>
                    <td>
                      <div className="row">
                        <Vendor kind={a.kind} />
                        <div>
                          <div style={{ fontWeight: 600 }}>{a.name}</div>
                          <div className="tiny faint">{kindLabel(a.kind)} · {a.account}</div>
                        </div>
                      </div>
                    </td>
                    <td><span className="mono">{a.model || "default"}</span>{a.effort && <span className="faint small"> · {a.effort}</span>}</td>
                    <td>
                      <div className="row wrap">
                        {a.roles.length === 0 && <span className="faint small">none</span>}
                        {a.roles.map((r) => (
                          <span className="chip" key={r.role}>{ICON[r.role]} {ROLE[r.role]}<span className="k">#{r.rank}</span></span>
                        ))}
                      </div>
                    </td>
                    <td>
                      <Badge tone={tone} dot>{label}{a.status !== "ready" && a.until ? ` · ${until(a.until)}` : ""}</Badge>
                      {a.status !== "ready" && a.reported_by && a.reported_by !== a.name && (
                        <div className="tiny faint" style={{ marginTop: 3 }}>shared with {a.reported_by}</div>
                      )}
                    </td>
                    <td className="num">{a.judged ? `${a.merged}/${a.judged}` : "—"}</td>
                    <td className="num">{a.usage["5h"].runs}</td>
                    <td className="num">{duration(a.usage["5h"].seconds)}</td>
                    <td className="num">{a.usage["7d"].runs}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
