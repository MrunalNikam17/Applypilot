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

  it("persists a visitor UUID in localStorage and sends X-Profile-Id", async () => {
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 })),
    );
    vi.stubGlobal("fetch", fetchMock);
    window.localStorage.clear();

    await api("/profile");
    await api("/jobs");

    const firstHeaders = new Headers((fetchMock.mock.calls[0][1] as RequestInit).headers);
    const secondHeaders = new Headers((fetchMock.mock.calls[1][1] as RequestInit).headers);
    const id = firstHeaders.get("X-Profile-Id");
    expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i);
    expect(secondHeaders.get("X-Profile-Id")).toBe(id);
  });
});
