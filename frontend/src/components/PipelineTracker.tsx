"use client";

import { AlertTriangle, ArrowUpRight, CheckCircle2, Circle, MinusCircle, RotateCw } from "lucide-react";
import Link from "next/link";

import type { JobStageEvent, StageState } from "@/lib/types";

interface DisplayStage {
  id: string;
  label: string;
  state: StageState;
}

function combineIndexingState(fuse: StageState, index: StageState): StageState {
  if (fuse === "failed" || index === "failed") return "failed";
  if (index === "done") return "done";
  if (fuse === "running" || index === "running" || fuse === "done") return "running";
  return "pending";
}

function StageGlyph({ state }: { state: StageState }) {
  if (state === "done") {
    return <CheckCircle2 className="h-4 w-4 text-[var(--status-done)]" aria-hidden="true" />;
  }
  if (state === "failed") {
    return <AlertTriangle className="h-4 w-4 text-[var(--status-fail)]" aria-hidden="true" />;
  }
  if (state === "skipped") {
    return <MinusCircle className="h-4 w-4 text-[var(--ink-muted)]" aria-hidden="true" />;
  }
  if (state === "running") {
    return (
      <span
        className="tally-live inline-block h-3 w-3 rounded-full bg-[var(--accent-cue)]"
        aria-hidden="true"
      />
    );
  }
  return <Circle className="h-4 w-4 text-[var(--border-hairline)]" aria-hidden="true" />;
}

export function PipelineTracker({
  title,
  event,
  showWorkspaceLink = true,
  onRetry,
  retrying = false,
}: {
  title: string;
  event: JobStageEvent;
  showWorkspaceLink?: boolean;
  onRetry?: () => void;
  retrying?: boolean;
}) {
  const stages: DisplayStage[] = [
    { id: "extract", label: "Extracting Audio", state: event.stages.extract },
    { id: "asr", label: "Diarizing", state: event.stages.asr },
    { id: "ocr", label: "Slide OCR", state: event.stages.ocr },
    {
      id: "index",
      label: "Indexing",
      state: combineIndexingState(event.stages.fuse, event.stages.index),
    },
  ];

  const isRunning = event.status !== "COMPLETED" && event.status !== "FAILED";

  return (
    <section
      aria-live="polite"
      aria-label="Pipeline Progress"
      className="rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] p-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            {isRunning && (
              <span className="tally-live inline-block h-2 w-2 rounded-full bg-[var(--accent-cue)]" />
            )}
            <span className="font-mono-tc text-[11px] uppercase tracking-[0.14em] text-[var(--ink-muted)]">
              LIVE PIPELINE · {event.current_stage}
            </span>
          </div>
          <h3 className="font-display mt-0.5 truncate text-lg font-medium text-[var(--ink-primary)]">
            {title}
          </h3>
        </div>

        <div className="flex items-center gap-3">
          <span className="font-mono-tc text-sm font-semibold text-[var(--ink-primary)]">
            {event.progress_pct}%
          </span>
          {event.status === "FAILED" && onRetry && (
            <button
              type="button"
              disabled={retrying}
              onClick={onRetry}
              className="inline-flex items-center gap-1.5 rounded-sm bg-[var(--accent-cue)] px-3 py-1.5 font-mono-tc text-xs font-medium text-white hover:bg-[#bf4220] disabled:opacity-60"
            >
              <RotateCw className={`h-3.5 w-3.5 ${retrying ? "animate-spin" : ""}`} />
              {retrying ? "Retrying..." : "Retry Pipeline"}
            </button>
          )}
          {showWorkspaceLink && (
            <Link
              href={`/jobs/${event.job_id}`}
              className="inline-flex items-center gap-1 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] px-2.5 py-1.5 text-xs font-medium text-[var(--ink-primary)] hover:border-[var(--ink-primary)]"
            >
              Open Desk
              <ArrowUpRight className="h-3.5 w-3.5" />
            </Link>
          )}
        </div>
      </div>

      {/* Progress rail */}
      <div className="mt-3.5 h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-subtle)]">
        <div
          className={`h-full transition-[width] duration-300 ${
            event.status === "FAILED"
              ? "bg-[var(--status-fail)]"
              : event.status === "COMPLETED"
                ? "bg-[var(--status-done)]"
                : "bg-[var(--accent-cue)]"
          }`}
          style={{ width: `${Math.max(4, event.progress_pct)}%` }}
        />
      </div>

      {/* Stage steps */}
      <ol className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-4">
        {stages.map((stage, idx) => (
          <li
            key={stage.id}
            className={`flex items-center gap-2 rounded-sm border px-3 py-2 ${
              stage.state === "running"
                ? "border-[var(--accent-cue)] bg-[var(--accent-cue-soft)]/45"
                : "border-[var(--border-hairline)] bg-[var(--surface-paper)]"
            }`}
          >
            <StageGlyph state={stage.state} />
            <div className="min-w-0">
              <p className="font-mono-tc text-[10px] uppercase tracking-wider text-[var(--ink-muted)]">
                0{idx + 1} · {stage.state}
              </p>
              <p className="truncate text-xs font-medium text-[var(--ink-primary)]">
                {stage.label}
              </p>
            </div>
          </li>
        ))}
      </ol>

      {event.status === "FAILED" && event.error_log && (
        <details className="mt-4 rounded-sm border border-[#e3b5b0] bg-[#fdf2f0] p-3 text-xs text-[var(--status-fail)]">
          <summary className="cursor-pointer font-medium">
            Pipeline failed — inspect stage traceback
          </summary>
          <pre className="font-mono-tc mt-2 max-h-48 overflow-auto whitespace-pre-wrap text-[11px] leading-relaxed text-[#7a1b13]">
            {event.error_log}
          </pre>
        </details>
      )}
    </section>
  );
}
