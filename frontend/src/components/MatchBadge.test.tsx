import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MatchBadge } from "./MatchBadge";

describe("MatchBadge", () => {
  it("uses a coarse label and keeps the percentage in the tooltip", () => {
    render(<MatchBadge band="strong" percentage={82.6} />);

    expect(screen.getByText("Strong")).toBeInTheDocument();
    expect(screen.queryByText(/82/)).not.toBeInTheDocument();
    expect(screen.getByLabelText("Skill match: Strong")).toHaveAttribute(
      "title",
      "Based on how many of the job's required skills appear in your profile. Rough display scale: 83%.",
    );
  });

  it("never displays a number when the score is unavailable", () => {
    render(<MatchBadge band="insufficient_data" percentage={null} />);

    expect(screen.getByText("Not enough data")).toBeInTheDocument();
    expect(screen.getByLabelText("Skill match: Not enough data")).toHaveAttribute(
      "title",
      "Based on how many of the job's required skills appear in your profile. Not enough data to calculate.",
    );
  });

  it("shows a computing state without displaying a score", () => {
    render(<MatchBadge band="computing" percentage={null} reason="computing" />);

    expect(screen.getByText("Computing...")).toBeInTheDocument();
    expect(screen.getByLabelText("Skill match: Computing...")).toHaveAttribute(
      "title",
      "Your skill match is being updated.",
    );
  });

  it.each([
    ["moderate", 48, "Moderate"],
    ["low", 18, "Low"],
  ] as const)("uses the %s band label", (band, percentage, label) => {
    render(<MatchBadge band={band} percentage={percentage} />);
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.queryByText(String(percentage))).not.toBeInTheDocument();
  });
});
