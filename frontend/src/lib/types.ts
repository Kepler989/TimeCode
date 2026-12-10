export type JobStatus =
  | "PENDING"
  | "EXTRACTING"
  | "TRANSCRIBING"
  | "OCR"
  | "FUSING"
  | "COMPLETED"
  | "FAILED";

export type StageState = "pending" | "running" | "done" | "skipped" | "failed";

export interface ChapterItem {
  title: string;
  start_time: number;
  end_time: number;
  summary: string;
}

export interface ActionItem {
  task: string;
  assignee: string | null;
  timestamp: number | null;
}

export interface JobSummaryOutput {
  executive_summary: string;
  chapters: ChapterItem[];
  action_items: ActionItem[];
}

export interface MediaJob {
  id: string;
  title: string;
  file_path: string;
  media_type: "video" | "audio";
  duration_seconds: number | null;
  status: JobStatus;
  progress_pct: number;
  summary_json: JobSummaryOutput | null;
  error_log: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobListResponse {
  items: MediaJob[];
  total: number;
}

export interface JobStageEvent {
  job_id: string;
  status: JobStatus;
  current_stage: string;
  progress_pct: number;
  stages: {
    extract: StageState;
    asr: StageState;
    ocr: StageState;
    fuse: StageState;
    index: StageState;
  };
  error_log: string | null;
  updated_at: string;
}

export interface TranscriptSegment {
  id: number;
  job_id: string;
  speaker_label: string;
  start_time: number;
  end_time: number;
  text: string;
}

export interface SlideKeyframe {
  id: number;
  job_id: string;
  timestamp: number;
  image_path: string;
  image_url: string;
  phash: string | null;
  ocr_text: string | null;
  ocr_confidence: number | null;
}

export interface SearchHit {
  chunk_id: number;
  job_id: string;
  job_title: string;
  start_time: number;
  end_time: number;
  speakers: string[];
  content: string;
  snippet: string;
  score: number;
  match_type: "hybrid" | "semantic" | "keyword";
  slide_image_url: string | null;
}

export interface SearchResponse {
  query: string;
  mode: "hybrid" | "keyword_only";
  answer: string | null;
  hits: SearchHit[];
}
