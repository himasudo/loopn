import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { STEPS, kindLabel, type Step, type Tone } from "./format";

export function Badge({ tone = "neutral", children, dot }: { tone?: Tone; children: ReactNode; dot?: boolean }) {
  return (
    <span className={`badge ${tone}`}>
      {dot && <span className={`dot ${tone === "neutral" ? "" : tone}`} />}
      {children}
    </span>
  );
}

export function Card({ title, hint, right, children, className = "", bodyClass = "card-body" }: {
  title?: ReactNode; hint?: ReactNode; right?: ReactNode; children: ReactNode; className?: string; bodyClass?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || right) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {hint && <span className="hint">{hint}</span>}
          {right && <div className="right">{right}</div>}
        </header>
      )}
      <div className={bodyClass}>{children}</div>
    </section>
  );
}

export function Empty({ icon, children }: { icon?: ReactNode; children: ReactNode }) {
  return (
    <div className="empty">
      {icon}
      {children}
    </div>
  );
}

export function Vendor({ kind, large }: { kind: string; large?: boolean }) {
  const letter = kind === "claude" ? "C" : kind === "codex" ? "X" : "S";
  const cls = kind === "claude" || kind === "codex" ? kind : "mock";
  return (
    <span className={`vendor ${cls}${large ? " lg" : ""}`} title={kindLabel(kind)} aria-label={kindLabel(kind)}>
      {letter}
    </span>
  );
}

export function Steps({ steps, labels }: { steps: Step[]; labels?: boolean }) {
  return (
    <div>
      <div className="steps" role="img" aria-label={steps.map((s, i) => `${STEPS[i]}: ${s}`).join(", ")}>
        {steps.map((s, i) => (
          <i key={i} className={s === "todo" ? "" : s} title={STEPS[i]} />
        ))}
      </div>
      {labels && (
        <div className="steps-labels">
          {STEPS.map((s) => (
            <span key={s}>{s}</span>
          ))}
        </div>
      )}
    </div>
  );
}

export function Meter({ value, max, kind, tone }: { value: number; max: number; kind?: string; tone?: Tone }) {
  const share = max > 0 ? Math.min(1, value / max) : 0;
  return (
    <div className={`meter ${kind || ""} ${tone ? `tone-${tone}` : ""}`} role="meter" aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={max}>
      <i style={{ width: `${Math.round(share * 100)}%` }} />
    </div>
  );
}

/** A button that asks for a second click within four seconds before it acts. */
export function ConfirmButton({ label, confirm, onConfirm, className = "btn sm danger", icon, disabled }: {
  label: ReactNode; confirm: ReactNode; onConfirm: () => void; className?: string; icon?: ReactNode; disabled?: boolean;
}) {
  const [armed, setArmed] = useState(false);
  const timer = useRef<number>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <button
      type="button"
      className={`${className}${armed ? " armed" : ""}`}
      disabled={disabled}
      onClick={(e) => {
        e.stopPropagation();
        if (armed) {
          window.clearTimeout(timer.current);
          setArmed(false);
          onConfirm();
        } else {
          setArmed(true);
          timer.current = window.setTimeout(() => setArmed(false), 4000);
        }
      }}
    >
      {icon}
      {armed ? confirm : label}
    </button>
  );
}

/** Re-render every `ms` so relative times and countdowns stay current. */
export function useTick(ms = 1000) {
  const [, set] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => set((n) => n + 1), ms);
    return () => window.clearInterval(id);
  }, [ms]);
}

// ---- toasts ---------------------------------------------------------------------------------------------

interface Toast { id: number; text: string; bad?: boolean }
const ToastContext = createContext<(text: string, bad?: boolean) => void>(() => {});
export const useToast = () => useContext(ToastContext);

export function Toasts({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((text: string, bad?: boolean) => {
    const id = Date.now() + Math.random();
    setToasts((all) => [...all.slice(-2), { id, text, bad }]);
    window.setTimeout(() => setToasts((all) => all.filter((t) => t.id !== id)), bad ? 6500 : 3200);
  }, []);
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast${t.bad ? " bad" : ""}`}>
            {t.text}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

/** Run an API call, report its error as a toast, and say whether it is still running. */
export function useAction() {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const run = useCallback(
    async (fn: () => Promise<unknown>, done?: string) => {
      setBusy(true);
      try {
        await fn();
        if (done) toast(done);
        return true;
      } catch (e) {
        toast(e instanceof Error ? e.message : String(e), true);
        return false;
      } finally {
        setBusy(false);
      }
    },
    [toast],
  );
  return [busy, run] as const;
}
