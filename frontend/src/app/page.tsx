"use client";

import { ArrowUpRight, FileAudio, FileVideo, RefreshCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { PipelineTracker } from "@/components/PipelineTracker";
import { SearchBar, SearchResultsPanel } from "@/components/SearchBar";
import { UploadDropzone } from "@/components/UploadDropzone";
import { deleteJob, listJobs } from "@/lib/api";
import { subscribeJobProgress } from "@/lib/sse";
import { formatTimecode } from "@/lib/timecode";
import type { JobStageEvent, MediaJob, SearchResponse } from "@/lib/types";

function statusTone(status: MediaJob["status"]): string {
  if (status === "COMPLETED") return "text-[var(--status-done)] border-[#bbd7c2] bg-[#e7f2ea]";
  if (status === "FAILED") return "text-[var(--status-fail)] border-[#e3b5b0] bg-[#fdf2f0]";
  return "text-[var(--accent-cue)] border-[#ecc2b5] bg-[var(--accent-cue-soft)]/60";
}

export default function HomePage() {
  const router = useRouter();
  const [jobs, setJobs] = useState<MediaJob[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [trackedJob, setTrackedJob] = useState<MediaJob | null>(null);
  const [liveEvent, setLiveEvent] = useState<JobStageEvent | null>(null);
  const [searchResults, setSearchResults] = useState<SearchResponse | null>(null);

  const refreshJobs = useCallback(async () => {
    try {
      setLoadError(null);
      const data = await listJobs(30, 0);
      setJobs(data.items);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Could not reach backend API");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshJobs();
  }, [refreshJobs]);

  useEffect(() => {
    if (!trackedJob) return;
    const unsubscribe = subscribeJobProgress(trackedJob.id, {
      onEvent: (evt) => {
        setLiveEvent(evt);
        setJobs((prev) =>
          prev.map((j) =>
            j.id === evt.job_id
              ? {
                  ...j,
                  status: evt.status,
                  progress_pct: evt.progress_pct,
                  error_log: evt.error_log,
                }
              : j,
          ),
        );
        if (evt.status === "COMPLETED" || evt.status === "FAILED") {
          void refreshJobs();
        }
      },
    });
    return unsubscribe;
  }, [trackedJob, refreshJobs]);

  const handleUploaded = (job: MediaJob) => {
    setJobs((prev) => [job, ...prev.filter((item) => item.id !== job.id)]);
    setTrackedJob(job);
    setLiveEvent({
      job_id: job.id,
      status: job.status,
      current_stage: "Queued",
      progress_pct: job.progress_pct,
      stages: {
        extract: "pending",
        asr: "pending",
        ocr: "pending",
        fuse: "pending",
        index: "pending",
      },
      error_log: null,
      updated_at: job.updated_at,
    });
  };

  const handleDelete = async (jobId: string) => {
    try {
      await deleteJob(jobId);
      setJobs((prev) => prev.filter((j) => j.id !== jobId));
      if (trackedJob?.id === jobId) {
        setTrackedJob(null);
        setLiveEvent(null);
      }
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Delete failed");
    }
  };

  return (
    <div className="min-h-screen bg-[var(--surface-paper)]">
      {/* Masthead */}
      <header className="sticky top-0 z-30 border-b border-[var(--border-hairline)] bg-[var(--surface-paper)]/95 backdrop-blur-sm">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-4 px-5 py-3.5">
          <div className="flex items-baseline gap-3">
            <span className="font-mono-tc inline-flex items-center gap-1.5 rounded-[2px] bg-[var(--surface-monitor)] px-2 py-1 text-[11px] font-semibold tracking-[0.14em] text-[var(--ink-monitor)]">
              <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-cue)]" />
              TIMECODE
            </span>
            <h1 className="font-display text-xl font-semibold text-[var(--ink-primary)]">
              Meeting &amp; Lecture Intelligence Archive
            </h1>
          </div>

          <div className="w-full max-w-xl sm:w-auto sm:min-w-[380px] sm:flex-1">
            <SearchBar
              placeholder="Search across all recordings (spoken words + slide OCR) — ⌘K"
              onResults={setSearchResults}
              onClear={() => setSearchResults(null)}
            />
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1440px] px-5 py-6">
        {searchResults && (
          <div className="mb-6 max-h-[420px]">
            <SearchResultsPanel
              response={searchResults}
              showJobTitle
              onClose={() => setSearchResults(null)}
              onSelectHit={(hit) => {
                router.push(`/jobs/${hit.job_id}?t=${Math.floor(hit.start_time)}`);
              }}
            />
          </div>
        )}

        <div className="grid gap-6 lg:grid-cols-[minmax(320px,420px)_minmax(0,1fr)]">
          {/* Left rail: Ingestion + Live SSE Tracker */}
          <div className="space-y-5">
            <UploadDropzone onUploaded={handleUploaded} />
            {trackedJob && liveEvent && (
              <PipelineTracker title={trackedJob.title} event={liveEvent} />
            )}
          </div>

          {/* Right desk: Indexed Recordings Ledger */}
          <section
            aria-label="Indexed Recordings"
            className="rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)]"
          >
            <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-5 py-3.5">
              <div>
                <p className="font-mono-tc text-[11px] uppercase tracking-[0.14em] text-[var(--ink-muted)]">
                  02 / Screening Archive
                </p>
                <h2 className="font-display mt-0.5 text-xl font-medium text-[var(--ink-primary)]">
                  Recordings ({jobs.length})
                </h2>
              </div>
              <button
                type="button"
                onClick={() => void refreshJobs()}
                className="inline-flex items-center gap-1.5 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] px-2.5 py-1.5 font-mono-tc text-xs text-[var(--ink-muted)] hover:border-[var(--ink-primary)] hover:text-[var(--ink-primary)]"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Refresh
              </button>
            </div>

            {loadError && (
              <div className="border-b border-[#e3b5b0] bg-[#fdf2f0] px-5 py-3 text-xs text-[var(--status-fail)]">
                {loadError} — confirm the FastAPI server is running on{" "}
                <span className="font-mono-tc font-medium">
                  {process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}
                </span>
                .
              </div>
            )}

            {loading ? (
              <div className="p-10 text-center font-mono-tc text-xs text-[var(--ink-muted)]">
                LOADING ARCHIVE...
              </div>
            ) : jobs.length === 0 ? (
              <div className="p-12 text-center">
                <p className="font-display text-lg text-[var(--ink-primary)]">
                  No recordings indexed yet
                </p>
                <p className="mt-1 text-sm text-[var(--ink-muted)]">
                  Drop an MP4, MKV, MP3, or WAV file on the ingest deck to create a timestamped
                  knowledge base.
                </p>
              </div>
            ) : (
              <ul className="divide-y divide-[var(--border-hairline)]">
                {jobs.map((job) => {
                  const isRunning = job.status !== "COMPLETED" && job.status !== "FAILED";
                  return (
                    <li
                      key={job.id}
                      className="flex flex-wrap items-center justify-between gap-4 px-5 py-4 transition-colors hover:bg-[var(--surface-paper)]"
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-3">
                        <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] text-[var(--ink-muted)]">
                          {job.media_type === "audio" ? (
                            <FileAudio className="h-4 w-4" />
                          ) : (
                            <FileVideo className="h-4 w-4" />
                          )}
                        </div>
                        <div className="min-w-0 flex-1">
                          <Link
                            href={`/jobs/${job.id}`}
                            className="font-display block truncate text-lg font-medium text-[var(--ink-primary)] hover:text-[var(--accent-cue)]"
                          >
                            {job.title}
                          </Link>
                          <div className="mt-1 flex flex-wrap items-center gap-2 font-mono-tc text-[11px] text-[var(--ink-muted)]">
                            <span
                              className={`inline-flex items-center gap-1 rounded-[2px] border px-1.5 py-0.5 text-[10px] font-semibold uppercase ${statusTone(job.status)}`}
                            >
                              {isRunning && (
                                <span className="tally-live h-1.5 w-1.5 rounded-full bg-[var(--accent-cue)]" />
                              )}
                              {job.status} {isRunning ? `· ${job.progress_pct}%` : ""}
                            </span>
                            <span>
                              {job.duration_seconds
                                ? formatTimecode(job.duration_seconds)
                                : "--:--"}
                            </span>
                            <span>·</span>
                            <span>{job.media_type.toUpperCase()}</span>
                            <span>·</span>
                            <span>{new Date(job.created_at).toLocaleDateString()}</span>
                          </div>
                        </div>
                      </div>

                      <div className="flex items-center gap-2">
                        {isRunning && (
                          <button
                            type="button"
                            onClick={() => setTrackedJob(job)}
                            className="font-mono-tc rounded-sm border border-[var(--border-hairline)] px-2.5 py-1.5 text-xs text-[var(--ink-muted)] hover:border-[var(--accent-cue)] hover:text-[var(--accent-cue)]"
                          >
                            Track SSE
                          </button>
                        )}
                        <Link
                          href={`/jobs/${job.id}`}
                          className="inline-flex items-center gap-1 rounded-sm bg-[var(--surface-monitor)] px-3 py-1.5 font-mono-tc text-xs font-medium text-[var(--ink-monitor)] hover:bg-[#23272c]"
                        >
                          Open
                          <ArrowUpRight className="h-3.5 w-3.5" />
                        </Link>
                        <button
                          type="button"
                          onClick={() => void handleDelete(job.id)}
                          aria-label={`Delete ${job.title}`}
                          className="rounded-sm border border-transparent p-1.5 text-[var(--ink-muted)] hover:border-[#e3b5b0] hover:bg-[#fdf2f0] hover:text-[var(--status-fail)]"
                        >
                          <Trash2 className="h-4 w-4" />
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>
      </main>
    </div>
  );
}
