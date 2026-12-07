import { useEffect, useRef, useState } from "react";
import { Check, Copy, ExternalLink, LogIn, Plus, X } from "lucide-react";
import { api, type Account, type LoginRun, type Logins } from "./api";
import { kindLabel } from "./format";
import { Vendor, useAction, useToast } from "./ui";

type Kind = "claude" | "codex";
type Target = { add: true } | { account: Account };

const LABEL = /^[a-z0-9][a-z0-9-]{0,19}$/;
const OPEN = new Set(["waiting", "checking"]);
const PROVIDER: Record<Kind, string> = { claude: "Claude", codex: "ChatGPT" };

/** Only an https link the CLI printed is offered to open. */
const httpsLink = (url: string | null) => (url && /^https:\/\/[^\s"'<>]+$/.test(url) ? url : undefined);

export function AddAccountButton({ accounts }: { accounts: Account[] }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button className="btn sm" type="button" onClick={() => setOpen(true)}><Plus size={13} /> Add account</button>
      {open && <SignInDrawer target={{ add: true }} accounts={accounts} onClose={() => setOpen(false)} />}
    </>
  );
}

export function SignInAgainButton({ account, accounts, prominent }: { account: Account; accounts: Account[]; prominent?: boolean }) {
  const [open, setOpen] = useState(false);
  if (account.kind !== "claude" && account.kind !== "codex") return null;
  return (
    <>
      <button className={prominent ? "btn sm primary" : "btn sm ghost"} type="button" onClick={() => setOpen(true)}>
        <LogIn size={13} /> Sign in again
      </button>
      {open && <SignInDrawer target={{ account }} accounts={accounts} onClose={() => setOpen(false)} />}
    </>
  );
}

/** A slide-over that runs a CLI's own sign-in: for a new account, or again for one Loopn has. */
function SignInDrawer({ target, accounts, onClose }: { target: Target; accounts: Account[]; onClose: () => void }) {
  const [info, setInfo] = useState<Logins | null>(null);
  const [run, setRun] = useState<LoginRun | null>(null);
  const [error, setError] = useState("");
  const [busy, act] = useAction();
  const started = useRef(false);
  const renew = "account" in target ? target.account : null;

  // Pick up a sign-in already waiting for this (the drawer may have been closed partway), else start one to renew.
  useEffect(() => {
    let stopped = false;
    api.logins().then(
      (found) => {
        if (stopped) return;
        setInfo(found);
        const waiting = found.runs.find((r) => OPEN.has(r.state) && (renew ? r.purpose === "renew" && r.account === renew.name : r.purpose === "add"));
        if (waiting) setRun(waiting);
        else if (renew && !started.current) {
          started.current = true;
          api.renewLogin(renew.name).then((r) => !stopped && setRun(r),
                                          (e) => !stopped && setError(e instanceof Error ? e.message : String(e)));
        }
      },
      (e) => !stopped && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => { stopped = true; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Follow the sign-in until it ends: the CLI notices on its own when the owner has signed in.
  useEffect(() => {
    if (!run || !OPEN.has(run.state)) return;
    const id = window.setInterval(() => {
      api.logins().then((found) => {
        const now = found.runs.find((r) => r.id === run.id);
        if (now) setRun(now);
      }, () => {});
    }, 1500);
    return () => window.clearInterval(id);
  }, [run?.id, run?.state]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);

  const title = renew ? `Sign in again: ${kindLabel(renew.kind)} ${renew.name !== renew.kind ? renew.name : ""}` : "Add an account";
  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer narrow" role="dialog" aria-label={title}>
        <header className="drawer-head">
          <div className="grow title ellipsis">{title}</div>
          <button className="btn icon ghost" type="button" onClick={onClose} aria-label="Close"><X size={18} /></button>
        </header>
        <div className="drawer-scroll stack">
          {error && <div className="callout bad">{error}</div>}
          {run ? (
            <Progress run={run} busy={busy} act={act} setRun={setRun} onClose={onClose}
                      again={() => (renew ? act(async () => setRun(await api.renewLogin(renew.name))) : setRun(null))} />
          ) : renew ? (
            !error && <div className="small faint">Starting the {kindLabel(renew.kind)} sign-in…</div>
          ) : info ? (
            <AddForm info={info} accounts={accounts} busy={busy}
                     start={(kind, label, first) => act(async () => setRun(await api.addLogin(kind, label, first)))} />
          ) : (
            !error && <div className="small faint">Loading…</div>
          )}
        </div>
      </aside>
    </>
  );
}

function AddForm({ info, accounts, busy, start }: {
  info: Logins; accounts: Account[]; busy: boolean; start: (kind: Kind, label: string, first: boolean) => void;
}) {
  const installed = (["claude", "codex"] as Kind[]).filter((k) => info.kinds[k]?.installed);
  const [kind, setKind] = useState<Kind>(installed[0] || "claude");
  const [label, setLabel] = useState("");
  const [first, setFirst] = useState(false);
  const has = accounts.some((a) => a.kind === kind);
  const valid = LABEL.test(label);
  const taken = accounts.some((a) => a.name === `${kind}-${label}`);
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); if (valid && !taken) start(kind, label, first && has); }}>
      <p className="small muted" style={{ margin: 0 }}>
        Sign in to another Claude or ChatGPT account, for example a second plan, and Loopn uses it too: when one account runs
        out, the work moves to the next. Loopn never sees your password; the CLI signs in and keeps the login in its own folder.
      </p>
      <div className="levels two">
        {(["claude", "codex"] as Kind[]).map((k) => (
          <button key={k} type="button" className={`level${kind === k ? " on" : ""}`} disabled={!info.kinds[k]?.installed}
                  onClick={() => setKind(k)}>
            <strong className="row"><Vendor kind={k} /> {kindLabel(k)}</strong>
            <span>{info.kinds[k]?.installed ? `A ${PROVIDER[k]} account` : `The ${k} CLI is not installed here`}</span>
          </button>
        ))}
      </div>
      <label className="field">
        <span>Name</span>
        <input type="text" value={label} placeholder="plus" maxLength={20} autoFocus spellCheck={false}
               onChange={(e) => setLabel(e.target.value.toLowerCase())} />
        <span className="tiny faint">
          {label && !valid ? "Lowercase letters, digits and dashes." : taken ? `There is already an account named ${kind}-${label}.`
            : `The account is called ${kind}-${label || "…"}; its login goes in ${info.folder}/${kind}-${label || "…"}.`}
        </span>
      </label>
      {has && (
        <label className="toggle">
          <input type="checkbox" checked={first} onChange={(e) => setFirst(e.target.checked)} />
          <span><strong>Use it first</strong><br />
            <span className="small muted">Its agents go before your other {kindLabel(kind)} login's in every list. Otherwise they come after, as a fallback.</span>
          </span>
        </label>
      )}
      <div className="row">
        <button className="btn primary" type="submit" disabled={busy || !valid || taken || !info.kinds[kind]?.installed}>
          <LogIn size={14} /> Start sign-in
        </button>
      </div>
    </form>
  );
}

function Progress({ run, busy, act, setRun, again, onClose }: {
  run: LoginRun; busy: boolean; act: ReturnType<typeof useAction>[1]; setRun: (r: LoginRun) => void; again: () => void; onClose: () => void;
}) {
  const [code, setCode] = useState("");
  const [copied, setCopied] = useState(false);
  const toast = useToast();
  const link = httpsLink(run.link);
  const provider = PROVIDER[run.kind];
  const open = OPEN.has(run.state);
  const copy = () => {
    if (!run.code) return;
    navigator.clipboard?.writeText(run.code).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 1500); },
                                                  () => toast("Copy it by hand: the browser refused", true));
  };

  if (run.state === "done") {
    const added = run.result?.agents || [];
    return (
      <div className="stack">
        <div className="callout ok"><Check size={16} />
          <div>{run.purpose === "add"
            ? <>Signed in. Loopn added the <b>{run.account}</b> account{added.length ? <> with {added.join(", ")}</> : null}, and a
                running controller uses it at once. Its limits are read in a moment.</>
            : <>Signed in again{run.result?.cleared?.length ? "; its agents are back at work" : ""}.</>}
          </div>
        </div>
        <div className="row"><button className="btn primary" type="button" onClick={onClose}>Done</button></div>
      </div>
    );
  }
  if (!open) {
    return (
      <div className="stack">
        <div className={`callout ${run.state === "failed" ? "bad" : "info"}`}>
          {run.message || (run.state === "cancelled" ? "The sign-in was cancelled." : "The sign-in did not finish.")}
        </div>
        <div className="row">
          <button className="btn primary" type="button" disabled={busy} onClick={again}>Start again</button>
          <button className="btn" type="button" onClick={onClose}>Close</button>
        </div>
      </div>
    );
  }
  return (
    <div className="stack">
      <ol className="signin-steps">
        <li>
          <div><b>Open the sign-in page</b> in a browser where the {provider} account you want is signed in, and sign in there.</div>
          {link ? (
            <a className="btn primary" href={link} target="_blank" rel="noopener noreferrer"><ExternalLink size={14} /> Open the sign-in page</a>
          ) : <span className="small faint">Waiting for the {kindLabel(run.kind)} CLI…</span>}
        </li>
        {run.kind === "codex" ? (
          <li>
            <div><b>Enter this code</b> on that page. It lasts 15 minutes.</div>
            {run.code ? (
              <div className="row">
                <span className="signin-code mono">{run.code}</span>
                <button className="btn sm" type="button" onClick={copy}>{copied ? <Check size={13} /> : <Copy size={13} />} {copied ? "Copied" : "Copy"}</button>
              </div>
            ) : <span className="small faint">Waiting for the code…</span>}
          </li>
        ) : (
          <li>
            <div><b>If the page shows a code, paste it here.</b> When the browser is on this computer, it may finish without one.</div>
            {run.can_paste ? (
              <form className="row" onSubmit={(e) => {
                e.preventDefault();
                if (code.trim()) act(async () => setRun(await api.pasteCode(run.id, code.trim())));
              }}>
                <input type="text" className="grow mono" value={code} placeholder="Paste the code" spellCheck={false} autoComplete="off"
                       onChange={(e) => setCode(e.target.value)} />
                <button className="btn" type="submit" disabled={busy || !code.trim()}>Continue</button>
              </form>
            ) : <span className="small faint">Code sent; checking…</span>}
          </li>
        )}
        <li><div><b>Come back here.</b> This page notices by itself when you are signed in.</div></li>
      </ol>
      <div className="row">
        <span className="small faint grow"><span className="pulse" /> {run.state === "checking" ? "Checking the login…" : "Waiting for you to sign in…"}</span>
        {run.state === "waiting" && (
          <button className="btn sm ghost" type="button" disabled={busy} onClick={() => act(async () => setRun(await api.cancelLogin(run.id)))}>
            Cancel
          </button>
        )}
      </div>
    </div>
  );
}
