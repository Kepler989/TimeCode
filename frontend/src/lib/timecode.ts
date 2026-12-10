export interface SpeakerPalette {
  ink: string;
  softBg: string;
  border: string;
}

// Editorial muted inks specified in SPEC.md §7.2 (high contrast on archival paper)
const SPEAKER_PALETTES: SpeakerPalette[] = [
  { ink: "#1D5B79", softBg: "#E6F0F5", border: "#B7D2DF" }, // Prussian blue
  { ink: "#A44A3F", softBg: "#F7EAE8", border: "#E3C0BC" }, // Terracotta
  { ink: "#2E6F40", softBg: "#E7F2EA", border: "#BBD7C2" }, // Pine
  { ink: "#7B4B94", softBg: "#F1EBF5", border: "#D4C0DF" }, // Plum
  { ink: "#9A6B1F", softBg: "#F6EFE1", border: "#DFCAA4" }, // Ochre
];

const UNKNOWN_PALETTE: SpeakerPalette = {
  ink: "#5E646C",
  softBg: "#ECEAE4",
  border: "#D3CFC5",
};

export function formatTimecode(seconds: number | null | undefined, forceHours = false): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds) || seconds < 0) {
    return forceHours ? "00:00:00" : "00:00";
  }
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(secs).padStart(2, "0");
  if (hours > 0 || forceHours) {
    return `${String(hours).padStart(2, "0")}:${mm}:${ss}`;
  }
  return `${mm}:${ss}`;
}

export function getSpeakerPalette(
  speakerLabel: string,
  orderedSpeakers: string[],
): SpeakerPalette {
  if (!speakerLabel || speakerLabel === "UNKNOWN") {
    return UNKNOWN_PALETTE;
  }
  const idx = orderedSpeakers.indexOf(speakerLabel);
  if (idx >= 0) {
    return SPEAKER_PALETTES[idx % SPEAKER_PALETTES.length];
  }
  let hash = 0;
  for (let i = 0; i < speakerLabel.length; i += 1) {
    hash = (hash * 31 + speakerLabel.charCodeAt(i)) >>> 0;
  }
  return SPEAKER_PALETTES[hash % SPEAKER_PALETTES.length];
}

export function formatSpeakerShort(label: string): string {
  const match = /^SPEAKER_(\d+)$/i.exec(label);
  if (match) {
    return `SPK ${match[1].padStart(2, "0")}`;
  }
  return label;
}

export interface CitationToken {
  type: "text" | "cue";
  value: string;
  seconds?: number;
}

const CITATION_RE = /\[(\d{1,2}:\d{2}(?::\d{2})?)\]/g;

export function parseAnswerCitations(answer: string): CitationToken[] {
  const tokens: CitationToken[] = [];
  let lastIndex = 0;
  for (const match of answer.matchAll(CITATION_RE)) {
    const idx = match.index ?? 0;
    if (idx > lastIndex) {
      tokens.push({ type: "text", value: answer.slice(lastIndex, idx) });
    }
    const raw = match[1];
    const parts = raw.split(":").map(Number);
    const seconds =
      parts.length === 3
        ? parts[0] * 3600 + parts[1] * 60 + parts[2]
        : parts[0] * 60 + parts[1];
    tokens.push({ type: "cue", value: raw, seconds });
    lastIndex = idx + match[0].length;
  }
  if (lastIndex < answer.length) {
    tokens.push({ type: "text", value: answer.slice(lastIndex) });
  }
  return tokens;
}
