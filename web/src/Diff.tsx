import { useEffect, useMemo, useRef, useState } from "react";
import { FileCode2, GitMerge, X } from "lucide-react";
import { api, type Attempt, type Diff } from "./api";
import { plural, safeUrl } from "./format";
import { Badge, useAction } from "./ui";

export interface DiffTarget { attempt: string; title: string }

interface Section { path: string; lines: string[] }

/** Split a unified diff into one section per file, keyed by the path after the change. */
function sections(text: string): Section[] {
  const out: Section[] = [];
  let current: Section | null = null;
  let hunks = false;
  for (const line of text.split("\n")) {
    if (line.startsWith("diff --git ")) {
      const m = / b\/(.*)$/.exec(line);
      current = { path: m ? m[1] : line.slice(11), lines: [] };
      out.push(current);
      hunks = false;
    } else if (current) {
      if (line.startsWith("@@")) hunks = true;
      // Before the first hunk, the index and ---/+++ lines repeat what the file's heading says.
      else if (!hunks && /^(index |--- |\+\+\+ )/.test(line)) continue;
      current.lines.push(line);
    }
  }
  return out;
}

function lineClass(line: string): string {
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+++") || line.startsWith("---") || /^(index|new file|deleted file|old mode|new mode|similarity|rename|Binary files)/.test(line))
    return "meta";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  if (line.startsWith("\\")) return "meta";
  return "ctx";
}

/** A slide-over with what an attempt changed: the files, then each file's lines. For a supervised project whose pull
 *  request passed its checks, it is also where the owner lets it merge, bound to the commit shown. */
export function DiffDrawer({ target, attempt, supervised, onClose, onMerged }: {
  target: DiffTarget; attempt: Attempt | null; supervised: boolean; onClose: () => void; onMerged: () => void;
}) {
  const [diff, setDiff] = useState<Diff | null>(null);
  const [error, setError] = useState("");
  const [busy, run] = useAction();
  const body = useRef<HTMLDivElement>(null);
  const head = attempt?.commit || null;

  useEffect(() => {
    let stopped = false;
    setDiff(null);
    setError("");
    api.diff(target.attempt).then(
      (d) => !stopped && setDiff(d),
      (e) => !stopped && setError(e instanceof Error ? e.message : String(e)),
    );
    return () => { stopped = true; };
  }, [target.attempt, head]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);

  const parts = useMemo(() => (diff ? sections(diff.diff) : []), [diff]);
  const added = diff?.files.reduce((n, f) => n + (f.added || 0), 0) || 0;
  const removed = diff?.files.reduce((n, f) => n + (f.removed || 0), 0) || 0;
  const waiting = supervised && attempt?.state === "RUNNING" && attempt.stage === "CI_GREEN";
  // The merge is bound to the commit the owner is looking at: the one this diff was made from.
  const canMerge = waiting && !attempt!.merge_approved && !!diff && diff.pr && diff.head === attempt!.commit;
  const pr = safeUrl(attempt?.pr_url);
  const jump = (path: string) => {
    const el = body.current?.querySelector(`[data-path="${CSS.escape(path)}"]`);
    if (el) (el as HTMLElement).scrollIntoView({ block: "start" });
  };

  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer wide" role="dialog" aria-label={`Changes: ${target.title}`}>
        <header className="drawer-head">
          <div className="grow" style={{ minWidth: 0 }}>
            <div className="title ellipsis">{target.title}</div>
            <div className="small faint">
              {diff ? (
                <>
                  {plural(diff.files.length, "file")} · <span className="diff-add">+{added}</span> <span className="diff-del">−{removed}</span>
                  {" · "}<span className="mono">{diff.base.slice(0, 8)}..{diff.head.slice(0, 8)}</span>
                  {diff.pr ? " · the pull request's commit" : " · what the agent left, before it was published"}
                </>
              ) : error ? "" : "Loading…"}
            </div>
          </div>
          {pr && attempt?.pr && <a className="btn sm ghost" href={pr} target="_blank" rel="noopener noreferrer">PR #{attempt.pr}</a>}
          {waiting && (attempt!.merge_approved
            ? <Badge tone="ok" dot>Merge approved</Badge>
            : <button className="btn sm ok" disabled={busy || !canMerge} title="Let Loopn merge this pull request at the commit shown"
                      onClick={() => run(async () => { await api.merge(target.attempt, diff!.head); onMerged(); }, "Approved: Loopn merges it on its next pass")}>
                <GitMerge size={13} /> Let it merge
              </button>)}
          <button className="btn icon ghost" type="button" onClick={onClose} aria-label="Close"><X size={18} /></button>
        </header>
        {error && <div className="callout bad" style={{ margin: 16 }}>{error}</div>}
        {diff && (
          <div className="diff-body" ref={body}>
            <nav className="diff-files" aria-label="Changed files">
              {diff.files.map((f) => (
                <button key={f.path} className="diff-file" onClick={() => jump(f.path)} title={f.path}>
                  <FileCode2 size={13} className="faint" />
                  <span className="ellipsis grow">{f.path}</span>
                  {f.binary ? <span className="faint tiny">binary</span> : (
                    <span className="tiny nowrap"><span className="diff-add">+{f.added ?? 0}</span> <span className="diff-del">−{f.removed ?? 0}</span></span>
                  )}
                </button>
              ))}
            </nav>
            <div className="diff-text">
              {parts.map((s) => (
                <section key={s.path} className="diff-section" data-path={s.path}>
                  <div className="diff-path mono">{s.path}</div>
                  <div className="diff-lines">
                    {s.lines.map((line, i) => <div key={i} className={`dl ${lineClass(line)}`}>{line || " "}</div>)}
                  </div>
                </section>
              ))}
              {diff.cut && <div className="callout warn" style={{ margin: 12 }}>The change is too long to show whole; the rest is on the pull request.</div>}
              {!parts.length && <div className="empty">No lines changed.</div>}
            </div>
          </div>
        )}
      </aside>
    </>
  );
}
