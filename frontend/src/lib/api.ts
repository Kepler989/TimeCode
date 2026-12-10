import type {
  JobListResponse,
  MediaJob,
  SearchResponse,
  SlideKeyframe,
  TranscriptSegment,
} from "./types";

export const API_BASE = (
  process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"
).replace(/\/+$/, "");

export function apiUrl(path: string): string {
  if (path.startsWith("http://") || path.startsWith("https://")) {
    return path;
  }
  return `${API_BASE}${path.startsWith("/") ? "" : "/"}${path}`;
}

async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(apiUrl(path), {
    ...init,
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const err = (await res.json()) as { detail?: string };
      if (err.detail) detail = err.detail;
    } catch {
      // keep default detail
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export function listJobs(limit = 30, offset = 0): Promise<JobListResponse> {
  return fetchJson<JobListResponse>(`/api/v1/jobs?limit=${limit}&offset=${offset}`);
}

export function getJob(jobId: string): Promise<MediaJob> {
  return fetchJson<MediaJob>(`/api/v1/jobs/${jobId}`);
}

export function getTranscript(jobId: string): Promise<TranscriptSegment[]> {
  return fetchJson<TranscriptSegment[]>(`/api/v1/jobs/${jobId}/transcript`);
}

export function getSlides(jobId: string): Promise<SlideKeyframe[]> {
  return fetchJson<SlideKeyframe[]>(`/api/v1/jobs/${jobId}/slides`);
}

export async function deleteJob(jobId: string): Promise<void> {
  const res = await fetch(apiUrl(`/api/v1/jobs/${jobId}`), { method: "DELETE" });
  if (!res.ok && res.status !== 204) {
    throw new Error(`Failed to delete recording (${res.status})`);
  }
}

export function retryJob(jobId: string): Promise<MediaJob> {
  return fetchJson<MediaJob>(`/api/v1/jobs/${jobId}/retry`, { method: "POST" });
}

export function searchKnowledgeBase(params: {
  query: string;
  job_id?: string;
  limit?: number;
  include_answer?: boolean;
}): Promise<SearchResponse> {
  return fetchJson<SearchResponse>("/api/v1/search", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
}

export function mediaStreamUrl(jobId: string): string {
  return apiUrl(`/api/v1/jobs/${jobId}/media`);
}

export function uploadRecording(
  file: File,
  title: string | undefined,
  onProgress: (pct: number) => void,
): Promise<MediaJob> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("file", file);
    if (title && title.trim()) {
      form.append("title", title.trim());
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl("/api/v1/jobs"));

    xhr.upload.addEventListener("progress", (evt) => {
      if (evt.lengthComputable && evt.total > 0) {
        onProgress(Math.min(100, Math.round((evt.loaded / evt.total) * 100)));
      }
    });

    xhr.addEventListener("load", () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as MediaJob);
        } catch {
          reject(new Error("Invalid response from upload endpoint"));
        }
      } else {
        let message = `Upload failed (${xhr.status})`;
        try {
          const body = JSON.parse(xhr.responseText) as { detail?: string };
          if (body.detail) message = body.detail;
        } catch {
          // ignore parse error
        }
        reject(new Error(message));
      }
    });

    xhr.addEventListener("error", () => {
      reject(new Error("Network error while uploading media file"));
    });

    xhr.send(form);
  });
}
