"use client";

import { BookOpen, CheckSquare, Clock } from "lucide-react";
import { useState } from "react";

import { formatSpeakerShort, formatTimecode, getSpeakerPalette } from "@/lib/timecode";
import type { JobSummaryOutput } from "@/lib/types";

export function SummaryDossier({
  summary,
  orderedSpeakers,
  onSeek,
}: {
  summary: JobSummaryOutput | null;
  orderedSpeakers: string[];
  onSeek: (seconds: number) => void;
}) {
  const [tab, setTab] = useState<"summary" | "actions">("summary");

  if (!summary) {
    return (
      <section
        aria-label="Intelligence Dossier"
        className="rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] p-5 text-sm text-[var(--ink-muted)]"
      >
        Structured summary, chapters, and action items will appear once synthesis finishes.
      </section>
    );
  }

  return (
    <section
      aria-label="Structured Summary and Action Items"
      className="rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)]"
    >
      <div
        role="tablist"
        aria-label="Dossier Sections"
        className="flex items-center border-b border-[var(--border-hairline)] px-4"
      >
        <button
          type="button"
          role="tab"
          aria-selected={tab === "summary"}
          onClick={() => setTab("summary")}
          className={`inline-flex items-center gap-2 border-b-2 px-3 py-3 font-mono-tc text-xs uppercase tracking-[0.1em] transition-colors ${
            tab === "summary"
              ? "border-[var(--accent-cue)] font-semibold text-[var(--ink-primary)]"
              : "border-transparent text-[var(--ink-muted)] hover:text-[var(--ink-primary)]"
          }`}
        >
          <BookOpen className="h-3.5 w-3.5" />
          Summary & Chapters ({summary.chapters.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "actions"}
          onClick={() => setTab("actions")}
          className={`inline-flex items-center gap-2 border-b-2 px-3 py-3 font-mono-tc text-xs uppercase tracking-[0.1em] transition-colors ${
            tab === "actions"
              ? "border-[var(--accent-cue)] font-semibold text-[var(--ink-primary)]"
              : "border-transparent text-[var(--ink-muted)] hover:text-[var(--ink-primary)]"
          }`}
        >
          <CheckSquare className="h-3.5 w-3.5" />
          Action Items ({summary.action_items.length})
        </button>
      </div>

      {tab === "summary" ? (
        <div className="space-y-5 p-5">
          <div>
            <p className="font-mono-tc text-[11px] uppercase tracking-[0.14em] text-[var(--ink-muted)]">
              Executive Brief
            </p>
            <p className="font-display mt-1.5 text-lg leading-relaxed text-[var(--ink-primary)]">
              {summary.executive_summary}
            </p>
          </div>

          {summary.chapters.length > 0 && (
            <div className="border-t border-[var(--border-hairline)] pt-4">
              <p className="font-mono-tc mb-3 text-[11px] uppercase tracking-[0.14em] text-[var(--ink-muted)]">
                Timestamped Chapters
              </p>
              <ol className="space-y-2.5">
                {summary.chapters.map((ch, idx) => (
                  <li key={`${ch.start_time}-${idx}`}>
                    <button
                      type="button"
                      onClick={() => onSeek(ch.start_time)}
                      className="group flex w-full items-start gap-3 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] p-3 text-left transition-colors hover:border-[var(--accent-cue)]"
                    >
                      <span className="font-mono-tc mt-0.5 shrink-0 text-xs font-semibold text-[var(--accent-cue)]">
                        {String(idx + 1).padStart(2, "0")}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-baseline justify-between gap-2">
                          <h3 className="text-sm font-semibold text-[var(--ink-primary)] group-hover:text-[var(--accent-cue)]">
                            {ch.title}
                          </h3>
                          <span className="font-mono-tc text-[11px] text-[var(--ink-muted)]">
                            {formatTimecode(ch.start_time)} — {formatTimecode(ch.end_time)}
                          </span>
                        </div>
                        <p className="mt-1 text-xs leading-relaxed text-[var(--ink-muted)]">
                          {ch.summary}
                        </p>
                      </div>
                    </button>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </div>
      ) : (
        <div className="p-5">
          {summary.action_items.length === 0 ? (
            <p className="text-sm text-[var(--ink-muted)]">
              No explicit action items were detected in this recording.
            </p>
          ) : (
            <ul className="space-y-2.5">
              {summary.action_items.map((item, idx) => {
                const palette = item.assignee
                  ? getSpeakerPalette(item.assignee, orderedSpeakers)
                  : null;
                return (
                  <li
                    key={`${item.task}-${idx}`}
                    className="flex flex-wrap items-start justify-between gap-3 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] p-3.5"
                  >
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-medium text-[var(--ink-primary)]">{item.task}</p>
                      <div className="mt-2 flex flex-wrap items-center gap-2">
                        {item.assignee && palette && (
                          <span
                            style={{
                              color: palette.ink,
                              backgroundColor: palette.softBg,
                              borderColor: palette.border,
                            }}
                            className="font-mono-tc rounded-[2px] border px-1.5 py-0.5 text-[11px] font-medium"
                          >
                            Owner: {formatSpeakerShort(item.assignee)}
                          </span>
                        )}
                      </div>
                    </div>
                    {item.timestamp !== null && (
                      <button
                        type="button"
                        onClick={() => onSeek(item.timestamp ?? 0)}
                        className="font-mono-tc inline-flex shrink-0 items-center gap-1 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] px-2 py-1 text-xs font-medium text-[var(--accent-cue)] hover:border-[var(--accent-cue)]"
                      >
                        <Clock className="h-3 w-3" />
                        {formatTimecode(item.timestamp)}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}
