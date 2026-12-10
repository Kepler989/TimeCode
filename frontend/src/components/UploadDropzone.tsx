"use client";

import { FileAudio, FileVideo, Upload, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { uploadRecording } from "@/lib/api";
import type { MediaJob } from "@/lib/types";

const ACCEPTED_EXTS = [".mp4", ".mkv", ".mp3", ".wav"];

function isAllowedFile(file: File): boolean {
  const lower = file.name.toLowerCase();
  return ACCEPTED_EXTS.some((ext) => lower.endsWith(ext));
}

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function UploadDropzone({
  onUploaded,
}: {
  onUploaded: (job: MediaJob) => void;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Prevent Firefox/Safari from navigating to file:/// if user drops slightly outside the dropzone
  useEffect(() => {
    const prevent = (e: DragEvent) => e.preventDefault();
    window.addEventListener("dragover", prevent);
    window.addEventListener("drop", prevent);
    return () => {
      window.removeEventListener("dragover", prevent);
      window.removeEventListener("drop", prevent);
    };
  }, []);

  const pickFile = (file: File | null) => {
    setError(null);
    if (!file) return;
    if (!isAllowedFile(file)) {
      setError(`Unsupported format. Upload an ${ACCEPTED_EXTS.join(", ").toUpperCase()} file.`);
      return;
    }
    setSelectedFile(file);
    if (!title.trim()) {
      setTitle(file.name.replace(/\.[^.]+$/, ""));
    }
  };

  const handleSubmit = async () => {
    if (!selectedFile || uploadPct !== null) return;
    setError(null);
    setUploadPct(0);
    try {
      const job = await uploadRecording(selectedFile, title, (pct) => setUploadPct(pct));
      setSelectedFile(null);
      setTitle("");
      setUploadPct(null);
      onUploaded(job);
    } catch (err) {
      setUploadPct(null);
      setError(err instanceof Error ? err.message : "Upload failed. Check backend connectivity.");
    }
  };

  const isAudio =
    selectedFile &&
    (selectedFile.name.toLowerCase().endsWith(".mp3") ||
      selectedFile.name.toLowerCase().endsWith(".wav"));

  return (
    <section
      aria-label="Upload Recording"
      className="rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] p-5"
    >
      <div className="mb-3 flex items-baseline justify-between border-b border-[var(--border-hairline)] pb-2.5">
        <div>
          <p className="font-mono-tc text-[11px] uppercase tracking-[0.14em] text-[var(--ink-muted)]">
            01 / Ingest Deck
          </p>
          <h2 className="font-display mt-0.5 text-xl font-medium text-[var(--ink-primary)]">
            Index a Recording
          </h2>
        </div>
        <span className="font-mono-tc text-[11px] text-[var(--ink-muted)]">
          MP4 · MKV · MP3 · WAV
        </span>
      </div>

      <div
        role="button"
        tabIndex={0}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            inputRef.current?.click();
          }
        }}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          pickFile(e.dataTransfer.files?.[0] ?? null);
        }}
        className={`flex cursor-pointer flex-col items-center justify-center rounded-sm border border-dashed px-4 py-8 text-center transition-colors ${
          dragging
            ? "border-[var(--accent-cue)] bg-[var(--accent-cue-soft)]/50"
            : "border-[var(--border-hairline)] bg-[var(--surface-paper)] hover:border-[var(--ink-muted)]"
        }`}
      >
        <input
          ref={inputRef}
          type="file"
          accept=".mp4,.mkv,.mp3,.wav,video/mp4,video/x-matroska,audio/mpeg,audio/wav"
          className="sr-only"
          onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
        />
        <Upload className="mb-2.5 h-5 w-5 text-[var(--ink-muted)]" aria-hidden="true" />
        <p className="text-sm font-medium text-[var(--ink-primary)]">
          Drop a video or audio recording, or browse files
        </p>
        <p className="mt-1 text-xs text-[var(--ink-muted)]">
          Extracts 16kHz audio, speaker turns, deduplicated slide OCR, and semantic timecodes.
        </p>
      </div>

      {selectedFile && (
        <div className="mt-4 space-y-3 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] p-3.5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex min-w-0 items-center gap-2.5">
              {isAudio ? (
                <FileAudio className="h-4 w-4 shrink-0 text-[var(--accent-cue)]" />
              ) : (
                <FileVideo className="h-4 w-4 shrink-0 text-[var(--accent-cue)]" />
              )}
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-[var(--ink-primary)]">
                  {selectedFile.name}
                </p>
                <p className="font-mono-tc text-[11px] text-[var(--ink-muted)]">
                  {formatBytes(selectedFile.size)}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => {
                setSelectedFile(null);
                setTitle("");
                setError(null);
              }}
              aria-label="Remove selected file"
              className="rounded p-1 text-[var(--ink-muted)] hover:bg-[var(--surface-subtle)] hover:text-[var(--ink-primary)]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div>
            <label
              htmlFor="recording-title"
              className="font-mono-tc block text-[11px] uppercase tracking-[0.08em] text-[var(--ink-muted)]"
            >
              Archive Title
            </label>
            <input
              id="recording-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Architecture Review — pgvector Migration"
              className="mt-1 w-full rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] px-3 py-2 text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)]/70"
            />
          </div>

          {uploadPct !== null ? (
            <div>
              <div className="mb-1 flex justify-between font-mono-tc text-[11px] text-[var(--ink-muted)]">
                <span>UPLOADING STREAM</span>
                <span>{uploadPct}%</span>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-subtle)]">
                <div
                  className="h-full bg-[var(--accent-cue)] transition-[width] duration-150"
                  style={{ width: `${uploadPct}%` }}
                />
              </div>
            </div>
          ) : (
            <button
              type="button"
              onClick={handleSubmit}
              className="w-full rounded-sm bg-[var(--surface-monitor)] px-4 py-2.5 text-sm font-medium text-[var(--ink-monitor)] transition-colors hover:bg-[#23272c]"
            >
              Upload Recording & Start Pipeline
            </button>
          )}
        </div>
      )}

      {error && (
        <p
          role="alert"
          className="mt-3 rounded-sm border border-[#e3b5b0] bg-[#fdf2f0] px-3 py-2 text-xs text-[var(--status-fail)]"
        >
          {error}
        </p>
      )}
    </section>
  );
}
