import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("api error handling", () => {
  it("does not expose raw backend errors", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "internal database exception" }), { status: 500 }),
    ));

    await expect(api("/jobs")).rejects.toThrow(
      "ApplyPilot couldn't complete that request. Please try again.",
    );
  });

  it("returns a friendly connection message when the API is unreachable", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    await expect(api("/jobs")).rejects.toThrow(
      "Unable to reach ApplyPilot. Check your connection and try again.",
    );
  });
});
