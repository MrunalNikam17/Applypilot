export type MatchBandName = "strong" | "moderate" | "low" | "insufficient_data" | "computing";
export type ApplicationStatus = "saved" | "applied" | "interview" | "rejected";
export type MatchStatus = {
  state: "idle" | "running" | "done" | "failed";
  processed: number;
  total: number;
  started_at: string | null;
};

export interface Eligibility {
  location_bucket: string | null;
  remote_type: string | null;
  level_fit: "Good" | "Stretch" | "Unlikely" | null;
  min_exp: number | null;
  seniority: string | null;
}

export interface JobSummary {
  job_id: number;
  title: string;
  company: string;
  location: string | null;
  match_pct: number | null;
  match_band: MatchBandName;
  reason: "insufficient_data" | "computing" | null;
  is_stale: boolean;
  eligibility: Eligibility;
  bonus_skills_matched: string[];
  required_skills_total: number;
  required_skills_matched: number;
  computed_at: string | null;
}

export interface SkillEntry {
  canonical?: string;
  required?: boolean;
  evidence_refs?: string[];
}

export interface JobDetail extends JobSummary {
  url: string;
  description: string;
  posted_at: string | null;
  remote_type: string;
  domain: string;
  seniority: string;
  min_exp: number | null;
  weights_version: string;
  profile_hash: string;
  components: {
    matched_skills?: SkillEntry[];
    missing_skills?: SkillEntry[];
    [key: string]: unknown;
  };
  explanation: string;
  explanation_source: string | null;
  improvement_suggestions: Array<{
    skill?: string;
    canonical?: string;
    suggestion?: string;
  }>;
}

export interface Skill {
  canonical: string;
  source_terms: string[];
  evidence_refs: string[];
  is_custom?: boolean;
}

export interface SkillTaxonomy {
  skills: string[];
  aliases: Record<string, string>;
}

export interface Profile {
  education: Array<Record<string, unknown>>;
  experience: Array<Record<string, unknown>>;
  projects: Array<Record<string, unknown>>;
  skills: Skill[];
  sections: Record<string, string>;
}

export interface Application {
  id: number;
  job_id: number;
  title: string;
  company: string;
  url: string;
  status: ApplicationStatus;
  notes: string;
  updated_at: string;
}

export interface SkillGap {
  canonical: string;
  demand: number;
  idf_weight: number;
  suggestion: string;
}

export interface DashboardData {
  total_matches: number;
  is_stale: boolean;
  band_distribution: {
    strong: number;
    moderate: number;
    low: number;
    insufficient_data: number;
  };
}

const PROFILE_ID_STORAGE_KEY = "applypilot.profile_id";

function generateUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (char) => {
    const rand = Math.floor(Math.random() * 16);
    const value = char === "x" ? rand : (rand & 0x3) | 0x8;
    return value.toString(16);
  });
}

export function getVisitorProfileId(): string {
  if (typeof window === "undefined" || !window.localStorage) {
    return generateUuid();
  }
  const existing = window.localStorage.getItem(PROFILE_ID_STORAGE_KEY);
  if (existing && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(existing)) {
    return existing;
  }
  const created = generateUuid();
  window.localStorage.setItem(PROFILE_ID_STORAGE_KEY, created);
  return created;
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  const headers = new Headers(init?.headers);
  if (!headers.has("X-Profile-Id")) {
    headers.set("X-Profile-Id", getVisitorProfileId());
  }
  try {
    response = await fetch(`${import.meta.env.VITE_API_BASE_URL ?? ""}${path}`, {
      ...init,
      headers,
    });
  } catch {
    throw new Error("Unable to reach ApplyPilot. Check your connection and try again.");
  }
  if (!response.ok) {
    const message = response.status === 404
      ? "That item is not available. Refresh and try again."
      : response.status === 429
        ? "Too many requests. Please wait a moment and try again."
        : response.status === 422 || response.status === 400
          ? "Please check the information and try again."
          : "ApplyPilot couldn't complete that request. Please try again.";
    throw new Error(message);
  }
  try {
    return await response.json() as T;
  } catch {
    throw new Error("ApplyPilot returned an unexpected response. Please try again.");
  }
}
