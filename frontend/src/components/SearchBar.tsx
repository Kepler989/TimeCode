"use client";

import { ArrowUpRight, Loader2, Search, Sparkles, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { apiUrl, searchKnowledgeBase } from "@/lib/api";
import {
  formatSpeakerShort,
  formatTimecode,
  getSpeakerPalette,
  parseAnswerCitations,
} from "@/lib/timecode";
import type { SearchHit, SearchResponse } from "@/lib/types";

function HighlightedSnippet({ snippet }: { snippet: string }) {
  // Safe React parser for PostgreSQL ts_headline <mark>...</mark> tokens (avoids innerHTML XSS)
  const segments = snippet.split(/(<mark>.*?<\/mark>)/gi);
  return (
    <span className="search-snippet">
      {segments.map((part, idx) => {
        if (part.toLowerCase().startsWith("<mark>") && part.toLowerCase().endsWith("</mark>")) {
          return <mark key={idx}>{part.slice(6, -7)}</mark>;
        }
        return <span key={idx}>{part}</span>;
      })}
    </span>
  );
}

export function SearchBar({
  jobId,
  placeholder = "Search spoken ideas, slide text, or ask a question...",
  onResults,
  onClear,
}: {
  jobId?: string;
  placeholder?: string;
  onResults: (res: SearchResponse) => void;
  onClear: () => void;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [query, setQuery] = useState("");
  const [includeAnswer, setIncludeAnswer] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) {
      onClear();
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await searchKnowledgeBase({
        query: trimmed,
        job_id: jobId,
        limit: 12,
        include_answer: includeAnswer,
      });
      onResults(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Search request failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="w-full">
      <form
        onSubmit={submit}
        className="flex items-center gap-1.5 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)] px-2.5 py-1.5 focus-within:border-[var(--ink-primary)]"
      >
        <Search className="h-4 w-4 shrink-0 text-[var(--ink-muted)]" aria-hidden="true" />
        <input
          ref={inputRef}
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={placeholder}
          aria-label="Semantic and keyword search"
          className="min-w-0 flex-1 bg-transparent text-sm text-[var(--ink-primary)] placeholder:text-[var(--ink-muted)]/75 focus:outline-none"
        />

        {query && (
          <button
            type="button"
            aria-label="Clear search"
            onClick={() => {
              setQuery("");
              setError(null);
              onClear();
            }}
            className="rounded p-1 text-[var(--ink-muted)] hover:text-[var(--ink-primary)]"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}

        <button
          type="button"
          aria-pressed={includeAnswer}
          title="Synthesize a grounded Q&A answer with timestamp citations"
          onClick={() => setIncludeAnswer((v) => !v)}
          className={`inline-flex shrink-0 items-center gap-1 rounded-[2px] border px-2 py-1 font-mono-tc text-[10px] uppercase tracking-wider transition-colors ${
            includeAnswer
              ? "border-[var(--accent-cue)] bg-[var(--accent-cue-soft)] text-[var(--ink-primary)]"
              : "border-[var(--border-hairline)] bg-[var(--surface-paper)] text-[var(--ink-muted)]"
          }`}
        >
          <Sparkles className="h-3 w-3" />
          Q&amp;A
        </button>

        <button
          type="submit"
          disabled={loading}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-sm bg-[var(--surface-monitor)] px-3 py-1.5 font-mono-tc text-xs font-medium text-[var(--ink-monitor)] hover:bg-[#23272c] disabled:opacity-60"
        >
          {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "Search"}
        </button>
      </form>
      {error && (
        <p role="alert" className="mt-1.5 text-xs text-[var(--status-fail)]">
          {error}
        </p>
      )}
    </div>
  );
}

export function SearchResultsPanel({
  response,
  orderedSpeakers = [],
  showJobTitle = false,
  onSelectHit,
  onClose,
}: {
  response: SearchResponse;
  orderedSpeakers?: string[];
  showJobTitle?: boolean;
  onSelectHit: (hit: SearchHit) => void;
  onClose: () => void;
}) {
  return (
    <section
      aria-label="Search Results"
      className="flex h-full flex-col rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-card)]"
    >
      <div className="flex items-center justify-between gap-2 border-b border-[var(--border-hairline)] px-4 py-3">
        <div className="min-w-0">
          <span className="font-mono-tc text-[11px] uppercase tracking-[0.12em] text-[var(--accent-cue)]">
            {response.mode === "hybrid" ? "Hybrid Vector + FTS" : "Keyword FTS"} ·{" "}
            {response.hits.length} cues
          </span>
          <p className="truncate text-sm font-medium text-[var(--ink-primary)]">
            &ldquo;{response.query}&rdquo;
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="font-mono-tc rounded-sm border border-[var(--border-hairline)] px-2 py-1 text-[11px] text-[var(--ink-muted)] hover:border-[var(--ink-primary)] hover:text-[var(--ink-primary)]"
        >
          Close
        </button>
      </div>

      <div className="flex-1 space-y-3 overflow-y-auto p-4">
        {response.answer && (
          <div className="rounded-sm border border-[var(--accent-cue)]/40 bg-[var(--accent-cue-soft)]/35 p-3.5">
            <p className="font-mono-tc mb-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-[var(--accent-cue)]">
              Grounded Synthesis
            </p>
            <p className="text-sm leading-relaxed text-[var(--ink-primary)]">
              {parseAnswerCitations(response.answer).map((tok, i) =>
                tok.type === "cue" && tok.seconds !== undefined ? (
                  <button
                    key={i}
                    type="button"
                    onClick={() => {
                      if (response.hits[0]) {
                        onSelectHit({ ...response.hits[0], start_time: tok.seconds ?? 0 });
                      }
                    }}
                    className="font-mono-tc mx-0.5 inline-flex items-center rounded-[2px] bg-[var(--surface-monitor)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--ink-monitor)] hover:bg-[var(--accent-cue)]"
                  >
                    {tok.value}
                  </button>
                ) : (
                  <span key={i}>{tok.value}</span>
                ),
              )}
            </p>
          </div>
        )}

        {response.hits.length === 0 ? (
          <p className="py-6 text-center text-sm text-[var(--ink-muted)]">
            No matching transcript or slide segments found for this query.
          </p>
        ) : (
          <ul className="space-y-2.5">
            {response.hits.map((hit) => (
              <li key={hit.chunk_id}>
                <button
                  type="button"
                  onClick={() => onSelectHit(hit)}
                  className="group flex w-full items-start gap-3 rounded-sm border border-[var(--border-hairline)] bg-[var(--surface-paper)] p-3 text-left transition-colors hover:border-[var(--accent-cue)]"
                >
                  {hit.slide_image_url && (
                    <img
                      src={apiUrl(hit.slide_image_url)}
                      alt={`Slide near ${formatTimecode(hit.start_time)}`}
                      className="h-14 w-24 shrink-0 rounded-[2px] border border-[var(--border-hairline)] object-cover"
                    />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-mono-tc text-xs font-semibold text-[var(--accent-cue)]">
                          {formatTimecode(hit.start_time)} — {formatTimecode(hit.end_time)}
                        </span>
                        <span className="font-mono-tc rounded-[2px] border border-[var(--border-hairline)] bg-[var(--surface-card)] px-1.5 py-0.5 text-[10px] uppercase text-[var(--ink-muted)]">
                          {hit.match_type}
                        </span>
                      </div>
                      <ArrowUpRight className="h-3.5 w-3.5 text-[var(--ink-muted)] group-hover:text-[var(--accent-cue)]" />
                    </div>

                    {showJobTitle && (
                      <p className="mt-1 truncate text-xs font-semibold text-[var(--ink-primary)]">
                        {hit.job_title}
                      </p>
                    )}

                    <p className="mt-1.5 line-clamp-3 text-xs leading-relaxed text-[var(--ink-primary)]">
                      <HighlightedSnippet snippet={hit.snippet} />
                    </p>

                    {hit.speakers.length > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1">
                        {hit.speakers.map((spk) => {
                          const p = getSpeakerPalette(spk, orderedSpeakers);
                          return (
                            <span
                              key={spk}
                              style={{ color: p.ink, backgroundColor: p.softBg }}
                              className="font-mono-tc rounded-[2px] px-1.5 py-0.5 text-[10px] font-medium"
                            >
                              {formatSpeakerShort(spk)}
                            </span>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
