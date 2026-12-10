"use client";

import { AlignLeft, LocateFixed } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { formatSpeakerShort, formatTimecode, getSpeakerPalette } from "@/lib/timecode";
import type { TranscriptSegment } from "@/lib/types";

export function TranscriptPanel({
  segments,
  orderedSpeakers,
  activeSegmentId,
  onSeek,
}: {
  segments: TranscriptSegment[];
  orderedSpeakers: string[];
  activeSegmentId: number | null;
  onSeek: (seconds: number) => void;
}) {
  const [selectedSpeaker, setSelectedSpeaker] = useState<string | null>(null);
  const [autoFollow, setAutoFollow] = useState(true);
  const activeRowRef = useRef<HTMLButtonElement | null>(null);

  const visibleSegments = selectedSpeaker
    ? segments.filter((s) => s.speaker_label === selectedSpeaker)
    : segments;

  useEffect(() => {
    if (!autoFollow || activeSegmentId === null) return;
    activeRowRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [activeSegmentId, autoFollow]);

  return (
    <section
      aria-label="Synchronized Transcript"
      className="flex h-full flex-col rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)]"
    >
      <div className="border-b border-[var(--border-hairline)] px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <AlignLeft className="h-4 w-4 text-[var(--ink-muted)]" aria-hidden="true" />
            <h2 className="font-mono-tc text-xs font-semibold uppercase tracking-[0.12em] text-[var(--ink-primary)]">
              Diarized Transcript
            </h2>
            <span className="font-mono-tc text-[11px] text-[var(--ink-muted)]">
              ({visibleSegments.length})
            </span>
          </div>

          <button
            type="button"
            aria-pressed={autoFollow}
            onClick={() => setAutoFollow((v) => !v)}
            className={`inline-flex items-center gap-1 rounded-sm border px-2 py-1 font-mono-tc text-[11px] transition-colors ${
              autoFollow
                ? "border-[var(--ink-primary)] bg-[var(--surface-monitor)] text-[var(--ink-monitor)]"
                : "border-[var(--border-hairline)] bg-[var(--surface-paper)] text-[var(--ink-muted)]"
            }`}
          >
            <LocateFixed className="h-3 w-3" />
            Follow
          </button>
        </div>

        {/* Speaker filter rail */}
        {orderedSpeakers.length > 0 && (
          <div className="mt-2.5 flex flex-wrap gap-1.5">
            <button
              type="button"
              onClick={() => setSelectedSpeaker(null)}
              className={`font-mono-tc rounded-[2px] border px-2 py-0.5 text-[11px] transition-colors ${
                selectedSpeaker === null
                  ? "border-[var(--ink-primary)] bg-[var(--ink-primary)] text-white"
                  : "border-[var(--border-hairline)] bg-[var(--surface-paper)] text-[var(--ink-muted)] hover:text-[var(--ink-primary)]"
              }`}
            >
              All Speakers
            </button>
            {orderedSpeakers.map((spk) => {
              const palette = getSpeakerPalette(spk, orderedSpeakers);
              const active = selectedSpeaker === spk;
              return (
                <button
                  key={spk}
                  type="button"
                  onClick={() => setSelectedSpeaker(active ? null : spk)}
                  style={
                    active
                      ? { backgroundColor: palette.ink, borderColor: palette.ink, color: "#fff" }
                      : {
                          backgroundColor: palette.softBg,
                          borderColor: palette.border,
                          color: palette.ink,
                        }
                  }
                  className="font-mono-tc rounded-[2px] border px-2 py-0.5 text-[11px] font-medium transition-opacity hover:opacity-90"
                >
                  {formatSpeakerShort(spk)}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Scrollable utterance log */}
      <div className="flex-1 divide-y divide-[var(--border-hairline)]/70 overflow-y-auto">
        {visibleSegments.length === 0 ? (
          <div className="p-8 text-center text-sm text-[var(--ink-muted)]">
            No transcript segments available yet.
          </div>
        ) : (
          visibleSegments.map((seg) => {
            const isActive = seg.id === activeSegmentId;
            const palette = getSpeakerPalette(seg.speaker_label, orderedSpeakers);
            return (
              <button
                key={seg.id}
                ref={isActive ? activeRowRef : null}
                type="button"
                onClick={() => onSeek(seg.start_time)}
                className={`group flex w-full items-start gap-3 px-4 py-3 text-left transition-colors ${
                  isActive
                    ? "bg-[var(--accent-cue-soft)]/55 shadow-[inset_3px_0_0_var(--accent-cue)]"
                    : "hover:bg-[var(--surface-paper)]"
                }`}
              >
                <div className="flex w-[76px] shrink-0 flex-col gap-1 pt-0.5">
                  <span
                    className={`font-mono-tc text-xs font-medium ${
                      isActive
                        ? "text-[var(--accent-cue)]"
                        : "text-[var(--ink-muted)] group-hover:text-[var(--ink-primary)]"
                    }`}
                  >
                    {formatTimecode(seg.start_time)}
                  </span>
                  <span
                    style={{
                      color: palette.ink,
                      backgroundColor: palette.softBg,
                      borderColor: palette.border,
                    }}
                    className="font-mono-tc inline-block w-fit rounded-[2px] border px-1.5 py-0.5 text-[10px] font-semibold"
                  >
                    {formatSpeakerShort(seg.speaker_label)}
                  </span>
                </div>
                <p className="flex-1 text-sm leading-relaxed text-[var(--ink-primary)]">
                  {seg.text}
                </p>
              </button>
            );
          })
        )}
      </div>
    </section>
  );
}
