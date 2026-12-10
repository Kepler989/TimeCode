"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { MediaMonitor } from "@/components/MediaMonitor";
import { PipelineTracker } from "@/components/PipelineTracker";
import { SearchBar, SearchResultsPanel } from "@/components/SearchBar";
import { SlideFilmstrip } from "@/components/SlideFilmstrip";
import { SummaryDossier } from "@/components/SummaryDossier";
import { TranscriptPanel } from "@/components/TranscriptPanel";
import { getJob, getSlides, getTranscript, retryJob } from "@/lib/api";
import { subscribeJobProgress } from "@/lib/sse";
import type {
  JobStageEvent,
  MediaJob,
  SearchResponse,
  SlideKeyframe,
  TranscriptSegment,
} from "@/lib/types";

type MobileTab = "transcript" | "slides" | "summary" | "search";

function ScreeningDeskContent() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const jobId = params.id;

  const mediaRef = useRef<HTMLVideoElement | HTMLAudioElement | null>(null);
  const initialSeekDone = useRef(false);

  const [job, setJob] = useState<MediaJob | null>(null);
  const [segments, setSegments] = useState<TranscriptSegment[]>([]);
  const [slides, setSlides] = useState<SlideKeyframe[]>([]);
  const [liveEvent, setLiveEvent] = useState<JobStageEvent | null>(null);
  const [searchResults, setSearchResults] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);
  const [mobileTab, setMobileTab] = useState<MobileTab>("transcript");
  const [retrying, setRetrying] = useState(false);

  const handleRetry = useCallback(async () => {
    setRetrying(true);
    setError(null);
    try {
      const updated = await retryJob(jobId);
      setJob(updated);
      setLiveEvent({
        job_id: updated.id,
        status: updated.status,
        current_stage: "Queued",
        progress_pct: 0,
        stages: {
          extract: "pending",
          asr: "pending",
          ocr: "pending",
          fuse: "pending",
          index: "pending",
        },
        error_log: null,
        updated_at: updated.updated_at,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to retry pipeline");
    } finally {
      setRetrying(false);
    }
  }, [jobId]);

  const loadWorkspace = useCallback(async () => {
    try {
      setError(null);
      const [jobData, transcriptData, slidesData] = await Promise.all([
        getJob(jobId),
        getTranscript(jobId),
        getSlides(jobId),
      ]);
      setJob(jobData);
      setSegments(transcriptData);
      setSlides(slidesData);
      if (jobData.duration_seconds) {
        setDuration((prev) => (prev > 0 ? prev : (jobData.duration_seconds ?? 0)));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load recording workspace");
    } finally {
      setLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  // Subscribe to SSE while job is still processing
  useEffect(() => {
    if (!job || job.status === "COMPLETED" || job.status === "FAILED") return;
    return subscribeJobProgress(job.id, {
      onEvent: (evt) => {
        setLiveEvent(evt);
        setJob((prev) =>
          prev
            ? {
                ...prev,
                status: evt.status,
                progress_pct: evt.progress_pct,
                error_log: evt.error_log,
              }
            : prev,
        );
        if (evt.status === "COMPLETED" || evt.status === "FAILED") {
          void loadWorkspace();
        }
      },
    });
  }, [job?.id, job?.status, loadWorkspace]);

  const seekTo = useCallback((seconds: number) => {
    const target = Math.max(0, seconds);
    const el = mediaRef.current;
    if (el) {
      el.currentTime = target;
      void el.play().catch(() => {
        // Autoplay may be blocked before user gesture; playhead still updates
      });
    }
    setCurrentTime(target);
  }, []);

  const handleLoadedMetadata = useCallback(
    (metaDuration: number) => {
      if (Number.isFinite(metaDuration) && metaDuration > 0) {
        setDuration(metaDuration);
      }
      if (!initialSeekDone.current) {
        initialSeekDone.current = true;
        const rawT = searchParams.get("t");
        if (rawT) {
          const parsed = Number(rawT);
          if (Number.isFinite(parsed) && parsed > 0 && mediaRef.current) {
            mediaRef.current.currentTime = parsed;
            setCurrentTime(parsed);
          }
        }
      }
    },
    [searchParams],
  );

  const orderedSpeakers = useMemo(() => {
    const seen: string[] = [];
    for (const seg of segments) {
      if (seg.speaker_label !== "UNKNOWN" && !seen.includes(seg.speaker_label)) {
        seen.push(seg.speaker_label);
      }
    }
    return seen;
  }, [segments]);

  const activeSegment = useMemo(() => {
    return (
      segments.find(
        (seg) => currentTime >= seg.start_time - 0.15 && currentTime <= seg.end_time + 0.15,
      ) ?? null
    );
  }, [segments, currentTime]);

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[var(--surface-paper)] font-mono-tc text-xs text-[var(--ink-muted)]">
        LOADING SCREENING DESK...
      </div>
    );
  }

  if (error || !job) {
    return (
      <div className="mx-auto max-w-xl px-5 py-16">
        <div className="rounded-sm border border-[#e3b5b0] bg-[#fdf2f0] p-6">
          <p className="font-mono-tc text-xs uppercase text-[var(--status-fail)]">
            Workspace Error
          </p>
          <p className="mt-1 text-sm text-[var(--ink-primary)]">
            {error || "Recording not found."}
          </p>
          <Link
            href="/"
            className="mt-4 inline-flex items-center gap-1.5 rounded-sm bg-[var(--surface-monitor)] px-3 py-2 font-mono-tc text-xs text-[var(--ink-monitor)]"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Return to Archive
          </Link>
        </div>
      </div>
    );
  }

  const isRunning = job.status !== "COMPLETED" && job.status !== "FAILED";
  const activeSearchHits = searchResults?.hits ?? [];

  return (
    <div className="min-h-screen bg-[var(--surface-paper)]">
      {/* Persistent Top Command Bar */}
      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--surface-paper)]/95 backdrop-blur-sm">
        <div className="mx-auto flex max-w-[1520px] flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="flex min-w-0 items-center gap-3">
            <Link
              href="/"
              aria-label="Back to archive"
              className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] text-[var(--ink-muted)] hover:border-[var(--ink-primary)] hover:text-[var(--ink-primary)]"
            >
              <ArrowLeft className="h-4 w-4" />
            </Link>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className="font-mono-tc text-[10px] uppercase tracking-[0.14em] text-[var(--ink-muted)]">
                  {job.media_type} · {job.status}
                </span>
                {isRunning && (
                  <span className="tally-live h-1.5 w-1.5 rounded-full bg-[var(--accent-cue)]" />
                )}
              </div>
              <h1 className="font-display truncate text-lg font-semibold text-[var(--ink-primary)] sm:text-xl">
                {job.title}
              </h1>
            </div>
          </div>

          <div className="w-full max-w-xl sm:w-auto sm:min-w-[340px] sm:flex-1">
            <SearchBar
              jobId={job.id}
              placeholder="Search spoken concepts or slide OCR in this recording (⌘K)"
              onResults={(res) => {
                setSearchResults(res);
                setMobileTab("search");
              }}
              onClear={() => setSearchResults(null)}
            />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1520px] px-4 py-5">
        {liveEvent && (isRunning || job.status === "FAILED") && (
          <div className="mb-5">
            <PipelineTracker
              title={job.title}
              event={liveEvent}
              showWorkspaceLink={false}
              onRetry={() => void handleRetry()}
              retrying={retrying}
            />
          </div>
        )}

        {job.status === "FAILED" && !liveEvent && job.error_log && (
          <div className="mb-5 rounded-sm border border-[#e3b5b0] bg-[#fdf2f0] p-4 text-xs text-[var(--status-fail)]">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="font-mono-tc font-semibold uppercase">Pipeline Failed</p>
              <button
                type="button"
                disabled={retrying}
                onClick={() => void handleRetry()}
                className="rounded-sm bg-[var(--accent-cue)] px-3 py-1.5 font-mono-tc text-xs font-medium text-white hover:bg-[#bf4220] disabled:opacity-60"
              >
                {retrying ? "Retrying..." : "Retry Pipeline"}
              </button>
            </div>
            <pre className="font-mono-tc mt-2 max-h-48 overflow-auto whitespace-pre-wrap text-[11px]">
              {job.error_log}
            </pre>
          </div>
        )}

        {/* Asymmetric Split Screening Desk (Desktop >= 1024px) */}
        <div className="grid gap-5 lg:grid-cols-[minmax(0,1.28fr)_minmax(360px,1fr)] lg:items-start">
          {/* Left column: Monitor + Timecode Strip + Filmstrip + Summary Dossier */}
          <div className="space-y-5">
            <MediaMonitor
              job={job}
              mediaRef={mediaRef}
              currentTime={currentTime}
              duration={duration}
              isPlaying={isPlaying}
              segments={segments}
              slides={slides}
              searchHits={activeSearchHits}
              orderedSpeakers={orderedSpeakers}
              activeSegment={activeSegment}
              onTimeUpdate={setCurrentTime}
              onLoadedMetadata={handleLoadedMetadata}
              onPlayStateChange={setIsPlaying}
              onSeek={seekTo}
            />

            {/* Mobile segmented view switcher (<1024px) */}
            <nav
              aria-label="Workspace Sections"
              className="grid grid-cols-4 gap-1 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] p-1 lg:hidden"
            >
              {(
                [
                  ["transcript", "Transcript"],
                  ["slides", `Slides (${slides.length})`],
                  ["summary", "Summary"],
                  ["search", `Cues (${activeSearchHits.length})`],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setMobileTab(key)}
                  className={`rounded-[2px] py-2 font-mono-tc text-[11px] font-medium ${
                    mobileTab === key
                      ? "bg-[var(--surface-monitor)] text-[var(--ink-monitor)]"
                      : "text-[var(--ink-muted)]"
                  }`}
                >
                  {label}
                </button>
              ))}
            </nav>

            <div className={mobileTab === "slides" ? "block" : "hidden lg:block"}>
              <SlideFilmstrip slides={slides} currentTime={currentTime} onSeek={seekTo} />
            </div>

            <div className={mobileTab === "summary" ? "block" : "hidden lg:block"}>
              <SummaryDossier
                summary={job.summary_json}
                orderedSpeakers={orderedSpeakers}
                onSeek={seekTo}
              />
            </div>
          </div>

          {/* Right column: Full-height Synced Transcript OR Active Search Cues */}
          <div
            className={`lg:sticky lg:top-[73px] lg:h-[calc(100vh-96px)] ${
              mobileTab === "transcript" || mobileTab === "search" ? "block" : "hidden lg:block"
            }`}
          >
            {searchResults ? (
              <SearchResultsPanel
                response={searchResults}
                orderedSpeakers={orderedSpeakers}
                onClose={() => {
                  setSearchResults(null);
                  setMobileTab("transcript");
                }}
                onSelectHit={(hit) => seekTo(hit.start_time)}
              />
            ) : (
              <TranscriptPanel
                segments={segments}
                orderedSpeakers={orderedSpeakers}
                activeSegmentId={activeSegment?.id ?? null}
                onSeek={seekTo}
              />
            )}
          </div>
        </div>
      </main>
    </div>
  );
}

export default function JobWorkspacePage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-screen items-center justify-center bg-[var(--surface-paper)] font-mono-tc text-xs text-[var(--ink-muted)]">
          LOADING SCREENING DESK...
        </div>
      }
    >
      <ScreeningDeskContent />
    </Suspense>
  );
}
