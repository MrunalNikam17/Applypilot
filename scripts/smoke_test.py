"""Run a small production smoke test against an ApplyPilot deployment."""

from __future__ import annotations

import argparse
import sys

import httpx


def check(name: str, method: str, url: str, client: httpx.Client) -> bool:
    try:
        response = client.request(method, url)
        passed = response.status_code == 200
        print(f"{name}: {'PASS' if passed else 'FAIL'} ({response.status_code})")
        return passed
    except httpx.HTTPError as exc:
        print(f"{name}: FAIL ({type(exc).__name__})")
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", help="Backend base URL, for example https://api.example.com")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    failures = 0

    with httpx.Client(
        timeout=30.0,
        headers={"X-Profile-Id": "00000000-0000-4000-8000-000000000001"},
    ) as client:
        if not check("GET /health", "GET", f"{base_url}/health", client):
            failures += 1

        jobs_passed = False
        try:
            jobs_response = client.get(f"{base_url}/jobs")
            jobs_passed = jobs_response.status_code == 200
            print(f"GET /jobs: {'PASS' if jobs_passed else 'FAIL'} ({jobs_response.status_code})")
            if jobs_passed:
                payload = jobs_response.json()
                items = payload.get("items", []) if isinstance(payload, dict) else []
                if items:
                    job_id = items[0].get("job_id")
                    if isinstance(job_id, int):
                        if not check(
                            f"GET /jobs/{job_id}",
                            "GET",
                            f"{base_url}/jobs/{job_id}",
                            client,
                        ):
                            failures += 1
                    else:
                        print("GET /jobs/{id}: FAIL (missing job_id)")
                        failures += 1
                else:
                    print("GET /jobs/{id}: FAIL (no jobs returned)")
                    failures += 1
        except (httpx.HTTPError, ValueError):
            print("GET /jobs: FAIL")
            failures += 1
            print("GET /jobs/{id}: FAIL (jobs request did not return JSON)")
            failures += 1
        if not jobs_passed:
            failures += 1

        if not check("GET /profile", "GET", f"{base_url}/profile", client):
            failures += 1
        if not check("GET /matches/status", "GET", f"{base_url}/matches/status", client):
            failures += 1

    if failures:
        print(f"SMOKE TEST FAILED: {failures} check(s) failed")
        return 1
    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
