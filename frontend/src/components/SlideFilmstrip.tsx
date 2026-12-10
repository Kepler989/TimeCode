"use client";

import { Eye, EyeOff, Layers } from "lucide-react";
import { useMemo, useState } from "react";

import { apiUrl } from "@/lib/api";
import { formatTimecode } from "@/lib/timecode";
import type { SlideKeyframe } from "@/lib/types";

export function SlideFilmstrip({
  slides,
  currentTime,
  onSeek,
}: {
  slides: SlideKeyframe[];
  currentTime: number;
  onSeek: (seconds: number) => void;
}) {
  const [showOcrOverlay, setShowOcrOverlay] = useState(true);
  const [pinnedSlideId, setPinnedSlideId] = useState<number | null>(null);

  const activeSlide = useMemo(() => {
    if (slides.length === 0) return null;
    if (pinnedSlideId !== null) {
      const pinned = slides.find((s) => s.id === pinnedSlideId);
      if (pinned) return pinned;
    }
    let current = slides[0];
    for (const slide of slides) {
      if (slide.timestamp <= currentTime + 0.25) {
        current = slide;
      } else {
        break;
      }
    }
    return current;
  }, [slides, currentTime, pinnedSlideId]);

  if (slides.length === 0) {
    return null;
  }

  return (
    <section
      aria-label="Extracted Slide Filmstrip"
      className="rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] p-4"
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-2.5">
        <div className="flex items-center gap-2">
          <Layers className="h-4 w-4 text-[var(--ink-muted)]" aria-hidden="true" />
          <h2 className="font-mono-tc text-xs font-semibold uppercase tracking-[0.12em] text-[var(--ink-primary)]">
            Slide Filmstrip
          </h2>
          <span className="font-mono-tc rounded-[2px] bg-[var(--surface-subtle)] px-1.5 py-0.5 text-[11px] text-[var(--ink-muted)]">
            {slides.length} unique
          </span>
        </div>

        <button
          type="button"
          aria-pressed={showOcrOverlay}
          onClick={() => setShowOcrOverlay((v) => !v)}
          className={`inline-flex items-center gap-1.5 rounded-sm border px-2.5 py-1 font-mono-tc text-[11px] transition-colors ${
            showOcrOverlay
              ? "border-[var(--accent-cue)] bg-[var(--accent-cue-soft)] text-[var(--ink-primary)]"
              : "border-[var(--border-hairline)] bg-[var(--surface-paper)] text-[var(--ink-muted)] hover:text-[var(--ink-primary)]"
          }`}
        >
          {showOcrOverlay ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
          OCR Overlay
        </button>
      </div>

      {/* Horizontal keyframe rail */}
      <div className="flex gap-2.5 overflow-x-auto pb-2">
        {slides.map((slide, idx) => {
          const isActive = activeSlide?.id === slide.id;
          return (
            <button
              key={slide.id}
              type="button"
              onClick={() => {
                setPinnedSlideId(null);
                onSeek(slide.timestamp);
              }}
              onMouseEnter={() => setPinnedSlideId(slide.id)}
              onMouseLeave={() => setPinnedSlideId(null)}
              className={`group relative w-40 shrink-0 overflow-hidden rounded-sm border text-left transition-colors ${
                isActive
                  ? "border-[var(--accent-cue)] ring-1 ring-[var(--accent-cue)]"
                  : "border-[var(--border-hairline)] hover:border-[var(--ink-muted)]"
              }`}
            >
              <div className="relative aspect-video w-full bg-[var(--surface-monitor)]">
                <img
                  src={apiUrl(slide.image_url)}
                  alt={`Slide ${idx + 1} at ${formatTimecode(slide.timestamp)}`}
                  loading="lazy"
                  className="h-full w-full object-cover"
                />
                <span className="font-mono-tc absolute bottom-1 left-1 rounded-[2px] bg-[#111315]/85 px-1.5 py-0.5 text-[10px] font-medium text-[var(--ink-monitor)]">
                  {formatTimecode(slide.timestamp)}
                </span>
                {showOcrOverlay && slide.ocr_text?.trim() && (
                  <div className="absolute inset-0 flex flex-col justify-end bg-gradient-to-t from-[#111315]/95 via-[#111315]/70 to-transparent p-2 opacity-0 transition-opacity group-hover:opacity-100">
                    <p className="line-clamp-3 text-[10px] leading-snug text-[var(--ink-monitor)]">
                      {slide.ocr_text}
                    </p>
                  </div>
                )}
              </div>
            </button>
          );
        })}
      </div>

      {/* Active slide OCR inspector */}
      {showOcrOverlay && activeSlide && (
        <div className="mt-3 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] p-3">
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <span className="font-mono-tc text-[11px] font-medium text-[var(--ink-primary)]">
              ACTIVE SLIDE · {formatTimecode(activeSlide.timestamp)}
            </span>
            {activeSlide.ocr_confidence !== null && activeSlide.ocr_confidence > 0 && (
              <span className="font-mono-tc rounded-[2px] border border-[var(--border-hairline)] bg-[var(--surface-card)] px-1.5 py-0.5 text-[10px] text-[var(--ink-muted)]">
                OCR {Math.round(activeSlide.ocr_confidence * 100)}% conf
              </span>
            )}
          </div>
          {activeSlide.ocr_text?.trim() ? (
            <p className="font-mono-tc max-h-28 overflow-y-auto whitespace-pre-wrap text-xs leading-relaxed text-[var(--ink-primary)]">
              {activeSlide.ocr_text}
            </p>
          ) : (
            <p className="text-xs italic text-[var(--ink-muted)]">
              No high-confidence text (&ge; 65%) detected on this frame.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
