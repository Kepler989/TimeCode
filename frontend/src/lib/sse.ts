import { apiUrl } from "./api";
import type { JobStageEvent } from "./types";

export function subscribeJobProgress(
  jobId: string,
  callbacks: {
    onEvent: (event: JobStageEvent) => void;
    onError?: (err: Event) => void;
  },
): () => void {
  const source = new EventSource(apiUrl(`/api/v1/jobs/${jobId}/stream`));

  const handleStatus = (msg: MessageEvent) => {
    try {
      const parsed = JSON.parse(msg.data) as JobStageEvent;
      callbacks.onEvent(parsed);
      if (parsed.status === "COMPLETED" || parsed.status === "FAILED") {
        source.close();
      }
    } catch {
      // ignore malformed frames
    }
  };

  source.addEventListener("status", handleStatus as EventListener);
  source.onerror = (err) => {
    callbacks.onError?.(err);
  };

  return () => {
    source.removeEventListener("status", handleStatus as EventListener);
    source.close();
  };
}
