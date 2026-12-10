"use client";

import { useRef, useState } from "react";

import { apiUrl } from "@/lib/api";
import { formatSpeakerShort, formatTimecode, getSpeakerPalette } from "@/lib/timecode";
import type { SearchHit, SlideKeyframe, TranscriptSegment } from "@/lib/types";

interface HoverPreview {
  percent: number;
  time: number;
  speaker?: TranscriptSegment;
  slide?: SlideKeyframe;
  hit?: SearchHit;
}

/**
 * Signature element (SPEC.md §7.2): 3-lane broadcast cue track docked to the media monitor.
 * Plots speaker turn bands, FFmpeg keyframe slide ticks, and vermilion semantic search heat pins.
 */
export function TimecodeStrip({
  duration,
  currentTime,
  segments,
  slides,
  searchHits,
  orderedSpeakers,
  onSeek,
}: {
  duration: number;
  currentTime: number;
  segments: TranscriptSegment[];
  slides: SlideKeyframe[];
  searchHits: SearchHit[];
  orderedSpeakers: string[];
  onSeek: (seconds: number) => void;
}) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [hover, setHover] = useState<HoverPreview | null>(null);

  const safeDuration =
    duration > 0
      ? duration
      : Math.max(
          1,
          segments.length ? segments[segments.length - 1].end_time : 0,
          slides.length ? slides[slides.length - 1].timestamp + 5 : 0,
        );

  const pctFor = (time: number) => Math.max(0, Math.min(100, (time / safeDuration) * 100));

  const LABEL_GUTTER_PX = 66;

  const timeFromClientX = (clientX: number): { pct: number; time: number } => {
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= LABEL_GUTTER_PX) return { pct: 0, time: 0 };
    const trackWidth = rect.width - LABEL_GUTTER_PX;
    const ratio = Math.max(0, Math.min(1, (clientX - (rect.left + LABEL_GUTTER_PX)) / trackWidth));
    return { pct: ratio * 100, time: ratio * safeDuration };
  };

  const handlePointerMove = (clientX: number) => {
    const { pct, time } = timeFromClientX(clientX);
    const speaker = segments.find((s) => time >= s.start_time && time <= s.end_time);
    let slide: SlideKeyframe | undefined;
    for (const s of slides) {
      if (s.timestamp <= time) slide = s;
      else break;
    }
    const hit = searchHits.find((h) => Math.abs(h.start_time - time) <= safeDuration * 0.025);
    setHover({ percent: pct, time, speaker, slide, hit });
  };

  const playheadPct = pctFor(currentTime);

  return (
    <div className="relative border-t border-[var(--border-monitor)] bg-[var(--surface-monitor-bar)] px-3.5 py-3 text-[var(--ink-monitor)] select-none">
      {/* Hover preview popover */}
      {hover && (
        <div
          className="pointer-events-none absolute bottom-full z-20 mb-2 w-64 -translate-x-1/2 rounded-sm border border-[var(--border-monitor)] bg-[#14171a]/95 p-2.5 shadow-lg backdrop-blur-sm"
          style={{ left: `${Math.min(82, Math.max(18, hover.percent))}%` }}
        >
          <div className="flex items-center justify-between gap-2 font-mono-tc text-[11px]">
            <span className="font-semibold text-[var(--accent-cue)]">
              {formatTimecode(hover.time, safeDuration >= 3600)}
            </span>
            {hover.speaker && (
              <span className="text-[var(--ink-monitor-muted)]">
                {formatSpeakerShort(hover.speaker.speaker_label)}
              </span>
            )}
          </div>
          {hover.slide && (
            <div className="mt-1.5 flex items-start gap-2">
              <img
                src={apiUrl(hover.slide.image_url)}
                alt={`Slide at ${formatTimecode(hover.slide.timestamp)}`}
                className="h-10 w-16 shrink-0 rounded-[2px] border border-[var(--border-monitor)] object-cover"
              />
              <p className="line-clamp-2 text-[11px] leading-snug text-[var(--ink-monitor-muted)]">
                {hover.slide.ocr_text?.trim() || `Slide @ ${formatTimecode(hover.slide.timestamp)}`}
              </p>
            </div>
          )}
          {hover.speaker && (
            <p className="mt-1.5 line-clamp-2 text-[11px] leading-snug text-[var(--ink-monitor)]">
              {hover.speaker.text}
            </p>
          )}
          {hover.hit && (
            <p className="mt-1 font-mono-tc text-[10px] uppercase tracking-wider text-[var(--accent-cue)]">
              Search Hit · {hover.hit.match_type}
            </p>
          )}
        </div>
      )}

      {/* Interactive 3-lane track */}
      <div
        ref={trackRef}
        role="slider"
        tabIndex={0}
        aria-label="Multimodal timeline scrubber"
        aria-valuemin={0}
        aria-valuemax={Math.round(safeDuration)}
        aria-valuenow={Math.round(currentTime)}
        onMouseMove={(e) => handlePointerMove(e.clientX)}
        onMouseLeave={() => setHover(null)}
        onClick={(e) => {
          const { time } = timeFromClientX(e.clientX);
          onSeek(time);
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowRight") {
            e.preventDefault();
            onSeek(Math.min(safeDuration, currentTime + 5));
          } else if (e.key === "ArrowLeft") {
            e.preventDefault();
            onSeek(Math.max(0, currentTime - 5));
          }
        }}
        className="relative cursor-pointer space-y-2 py-1"
      >
        {/* Lane 1: Speaker Turn Density */}
        <div className="flex items-center gap-2.5">
          <span className="font-mono-tc w-14 shrink-0 text-[10px] uppercase tracking-wider text-[var(--ink-monitor-muted)]">
            Voices
          </span>
          <div className="relative h-3 flex-1 overflow-hidden rounded-[2px] bg-[#23282e]">
            {segments.map((seg) => {
              const left = pctFor(seg.start_time);
              const width = Math.max(0.4, pctFor(seg.end_time) - left);
              const palette = getSpeakerPalette(seg.speaker_label, orderedSpeakers);
              return (
                <span
                  key={seg.id}
                  style={{
                    left: `${left}%`,
                    width: `${width}%`,
                    backgroundColor: palette.ink,
                  }}
                  className="absolute inset-y-0 opacity-90 transition-opacity hover:opacity-100"
                />
              );
            })}
          </div>
        </div>

        {/* Lane 2: Slide Change Notches */}
        <div className="flex items-center gap-2.5">
          <span className="font-mono-tc w-14 shrink-0 text-[10px] uppercase tracking-wider text-[var(--ink-monitor-muted)]">
            Slides
          </span>
          <div className="relative h-2.5 flex-1 rounded-[2px] bg-[#1e2228]">
            {slides.map((slide) => (
              <button
                key={slide.id}
                type="button"
                aria-label={`Jump to slide at ${formatTimecode(slide.timestamp)}`}
                onClick={(e) => {
                  e.stopPropagation();
                  onSeek(slide.timestamp);
                }}
                style={{ left: `${pctFor(slide.timestamp)}%` }}
                className="absolute top-0 h-full w-1 -translate-x-1/2 rounded-[1px] bg-[#e5dfd2] hover:w-1.5 hover:bg-white"
              />
            ))}
          </div>
        </div>

        {/* Lane 3: Semantic Search Heat Pins */}
        <div className="flex items-center gap-2.5">
          <span className="font-mono-tc w-14 shrink-0 text-[10px] uppercase tracking-wider text-[var(--ink-monitor-muted)]">
            Cues
          </span>
          <div className="relative h-2.5 flex-1 rounded-[2px] bg-[#1e2228]">
            {searchHits.map((hit) => (
              <button
                key={hit.chunk_id}
                type="button"
                aria-label={`Jump to search hit at ${formatTimecode(hit.start_time)}`}
                onClick={(e) => {
                  e.stopPropagation();
                  onSeek(hit.start_time);
                }}
                style={{ left: `${pctFor(hit.start_time)}%` }}
                className="absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border border-[#111315] bg-[var(--accent-cue)] shadow-sm transition-transform hover:scale-125"
              />
            ))}
            {searchHits.length === 0 && (
              <span className="font-mono-tc absolute inset-0 flex items-center pl-2 text-[9px] text-[#666d76]">
                Run semantic search to drop cue pins
              </span>
            )}
          </div>
        </div>

        {/* Playhead vertical cursor across all 3 lanes (offset by 66px label column) */}
        <div className="pointer-events-none absolute inset-y-0 left-[66px] right-0">
          <div
            className="absolute inset-y-0 w-[2px] -translate-x-1/2 bg-[var(--accent-cue)]"
            style={{ left: `${playheadPct}%` }}
          >
            <span className="absolute -top-1 left-1/2 h-2 w-2 -translate-x-1/2 rotate-45 bg-[var(--accent-cue)]" />
          </div>
        </div>
      </div>
    </div>
  );
}
