"use client";

import { Pause, Play, RotateCcw, RotateCw, Volume2, VolumeX } from "lucide-react";
import type { RefObject } from "react";
import { useState } from "react";

import { TimecodeStrip } from "@/components/TimecodeStrip";
import { mediaStreamUrl } from "@/lib/api";
import { formatSpeakerShort, formatTimecode, getSpeakerPalette } from "@/lib/timecode";
import type { MediaJob, SearchHit, SlideKeyframe, TranscriptSegment } from "@/lib/types";

const RATES = [1, 1.25, 1.5, 2];

export function MediaMonitor({
  job,
  mediaRef,
  currentTime,
  duration,
  isPlaying,
  segments,
  slides,
  searchHits,
  orderedSpeakers,
  activeSegment,
  onTimeUpdate,
  onLoadedMetadata,
  onPlayStateChange,
  onSeek,
}: {
  job: MediaJob;
  mediaRef: RefObject<HTMLVideoElement | HTMLAudioElement | null>;
  currentTime: number;
  duration: number;
  isPlaying: boolean;
  segments: TranscriptSegment[];
  slides: SlideKeyframe[];
  searchHits: SearchHit[];
  orderedSpeakers: string[];
  activeSegment: TranscriptSegment | null;
  onTimeUpdate: (time: number) => void;
  onLoadedMetadata: (dur: number) => void;
  onPlayStateChange: (playing: boolean) => void;
  onSeek: (seconds: number) => void;
}) {
  const [rateIdx, setRateIdx] = useState(0);
  const [muted, setMuted] = useState(false);

  const src = mediaStreamUrl(job.id);
  const displayDuration = duration > 0 ? duration : (job.duration_seconds ?? 0);
  const forceHours = displayDuration >= 3600;

  const togglePlay = () => {
    const el = mediaRef.current;
    if (!el) return;
    if (el.paused) {
      void el.play();
    } else {
      el.pause();
    }
  };

  const cycleRate = () => {
    const next = (rateIdx + 1) % RATES.length;
    setRateIdx(next);
    if (mediaRef.current) {
      mediaRef.current.playbackRate = RATES[next];
    }
  };

  const toggleMute = () => {
    const next = !muted;
    setMuted(next);
    if (mediaRef.current) {
      mediaRef.current.muted = next;
    }
  };

  const activePalette = activeSegment
    ? getSpeakerPalette(activeSegment.speaker_label, orderedSpeakers)
    : null;

  return (
    <section
      aria-label="Media Screening Monitor"
      className="overflow-hidden rounded-sm border border-[var(--border-monitor)] bg-[var(--surface-monitor)] shadow-sm"
    >
      {job.media_type === "video" ? (
        <div className="relative aspect-video w-full bg-black">
          <video
            ref={mediaRef as RefObject<HTMLVideoElement | null>}
            src={src}
            preload="metadata"
            playsInline
            onClick={togglePlay}
            onTimeUpdate={(e) => onTimeUpdate(e.currentTarget.currentTime)}
            onLoadedMetadata={(e) => onLoadedMetadata(e.currentTarget.duration)}
            onPlay={() => onPlayStateChange(true)}
            onPause={() => onPlayStateChange(false)}
            className="h-full w-full cursor-pointer object-contain"
          />
        </div>
      ) : (
        <div className="flex flex-col justify-between bg-[var(--surface-monitor)] px-5 py-7 text-[var(--ink-monitor)]">
          <audio
            ref={mediaRef as RefObject<HTMLAudioElement | null>}
            src={src}
            preload="metadata"
            onTimeUpdate={(e) => onTimeUpdate(e.currentTarget.currentTime)}
            onLoadedMetadata={(e) => onLoadedMetadata(e.currentTarget.duration)}
            onPlay={() => onPlayStateChange(true)}
            onPause={() => onPlayStateChange(false)}
          />
          <div className="flex items-center justify-between">
            <span className="font-mono-tc text-[11px] uppercase tracking-[0.16em] text-[var(--ink-monitor-muted)]">
              AUDIO DECK · 16KHZ INDEXED
            </span>
            {activeSegment && activePalette && (
              <span
                className="font-mono-tc rounded-[2px] px-2 py-0.5 text-[11px] font-medium text-white"
                style={{ backgroundColor: activePalette.ink }}
              >
                {formatSpeakerShort(activeSegment.speaker_label)}
              </span>
            )}
          </div>
          <p className="font-mono-tc my-4 text-3xl font-medium tracking-tight text-[var(--ink-monitor)]">
            {formatTimecode(currentTime, true)}
            <span className="ml-2 text-base text-[var(--ink-monitor-muted)]">
              / {formatTimecode(displayDuration, true)}
            </span>
          </p>
          <p className="min-h-[2.5rem] text-sm leading-relaxed text-[var(--ink-monitor-muted)]">
            {activeSegment ? activeSegment.text : "Press play or click any transcript line to seek."}
          </p>
        </div>
      )}

      {/* Transport bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-monitor)] bg-[var(--surface-monitor)] px-3.5 py-2 text-[var(--ink-monitor)]">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={togglePlay}
            aria-label={isPlaying ? "Pause playback" : "Play recording"}
            className="inline-flex h-8 w-8 items-center justify-center rounded-sm bg-[var(--accent-cue)] text-white hover:bg-[#bf4220]"
          >
            {isPlaying ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
          </button>
          <button
            type="button"
            onClick={() => onSeek(Math.max(0, currentTime - 10))}
            aria-label="Rewind 10 seconds"
            className="inline-flex h-8 items-center gap-1 rounded-sm px-2 font-mono-tc text-xs text-[var(--ink-monitor-muted)] hover:bg-[#1e2228] hover:text-white"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            10s
          </button>
          <button
            type="button"
            onClick={() => onSeek(Math.min(displayDuration || currentTime + 10, currentTime + 10))}
            aria-label="Forward 10 seconds"
            className="inline-flex h-8 items-center gap-1 rounded-sm px-2 font-mono-tc text-xs text-[var(--ink-monitor-muted)] hover:bg-[#1e2228] hover:text-white"
          >
            10s
            <RotateCw className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="font-mono-tc text-xs tracking-wide text-[var(--ink-monitor)]">
          <span>{formatTimecode(currentTime, forceHours)}</span>
          <span className="mx-1.5 text-[var(--ink-monitor-muted)]">/</span>
          <span className="text-[var(--ink-monitor-muted)]">
            {formatTimecode(displayDuration, forceHours)}
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={cycleRate}
            aria-label="Change playback speed"
            className="font-mono-tc rounded-sm border border-[var(--border-monitor)] px-2 py-1 text-[11px] text-[var(--ink-monitor)] hover:border-[var(--ink-monitor-muted)]"
          >
            {RATES[rateIdx]}x
          </button>
          <button
            type="button"
            onClick={toggleMute}
            aria-label={muted ? "Unmute audio" : "Mute audio"}
            className="inline-flex h-8 w-8 items-center justify-center rounded-sm text-[var(--ink-monitor-muted)] hover:bg-[#1e2228] hover:text-white"
          >
            {muted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
          </button>
        </div>
      </div>

      {/* Signature 3-lane Multimodal Timecode Strip */}
      <TimecodeStrip
        duration={displayDuration}
        currentTime={currentTime}
        segments={segments}
        slides={slides}
        searchHits={searchHits}
        orderedSpeakers={orderedSpeakers}
        onSeek={onSeek}
      />
    </section>
  );
}
