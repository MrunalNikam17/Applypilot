import type { MatchBandName } from "../api";

const labels: Record<MatchBandName, string> = {
  strong: "Strong",
  moderate: "Moderate",
  low: "Low",
  insufficient_data: "Not enough data",
};

interface MatchBadgeProps {
  band: MatchBandName;
  percentage: number | null;
}

export function MatchBadge({ band, percentage }: MatchBadgeProps) {
  const label = band === "insufficient_data" || percentage === null
    ? "Not enough data"
    : labels[band];
  const tooltip = percentage === null
    ? "Based on how many of the job's required skills appear in your profile. Not enough data to calculate."
    : `Based on how many of the job's required skills appear in your profile. Rough display scale: ${Math.round(percentage)}%.`;
  return (
    <span
      className={`match-badge match-${band}`}
      title={tooltip}
      aria-label={`Skill match: ${label}`}
    >
      <span className="badge-label">Skill match</span>
      <strong>{label}</strong>
      <span className="info-dot" aria-hidden="true">i</span>
    </span>
  );
}
