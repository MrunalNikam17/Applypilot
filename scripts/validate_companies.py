"""Validate company ATS board slugs in data/companies.yaml and optionally prune dead ones."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.ingestion.company_loader import CompanyBoard, build_board_connector, load_companies  # noqa: E402


async def check_board(
    board: CompanyBoard,
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
) -> tuple[CompanyBoard, bool, int, str]:
    """Check whether an ATS board slug responds with 200 and valid JSON."""
    connector = build_board_connector(board, filter_tech_roles=False)
    async with sem:
        try:
            raw = await connector.fetch_raw(client)
            return board, len(raw) > 0, len(raw), "ok" if raw else "empty"
        except httpx.HTTPStatusError as exc:
            return board, False, 0, f"http_{exc.response.status_code}"
        except Exception as exc:
            return board, False, 0, type(exc).__name__


async def validate_all(config_path: Path, prune: bool, concurrency: int = 10) -> int:
    """Validate all boards in config_path; return count of live boards."""
    boards = load_companies(config_path)
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(
        timeout=15.0,
        headers={"User-Agent": "ApplyPilot-Validator/0.1"},
        follow_redirects=True,
    ) as client:
        results = await asyncio.gather(*(check_board(b, client, sem) for b in boards))

    live_boards: list[CompanyBoard] = []
    dead_boards: list[tuple[CompanyBoard, str]] = []
    total_raw_jobs = 0

    for board, is_live, count, reason in results:
        if is_live:
            live_boards.append(board)
            total_raw_jobs += count
            print(f"[LIVE] {board.ats:10s} | {board.slug:24s} | {count:4d} jobs | {board.name}")
        else:
            dead_boards.append((board, reason))
            print(f"[DEAD] {board.ats:10s} | {board.slug:24s} | {reason:12s} | {board.name}")

    print("\n--- Validation Summary ---")
    print(f"Total configured : {len(boards)}")
    print(f"Live boards      : {len(live_boards)}")
    print(f"Dead/empty       : {len(dead_boards)}")
    print(f"Total raw jobs   : {total_raw_jobs}")

    if prune:
        payload = {
            "companies": [
                {"name": b.name, "ats": b.ats, "slug": b.slug, "region": b.region}
                for b in live_boards
            ]
        }
        with config_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(payload, f, sort_keys=False, allow_unicode=True)
        print(f"Pruned dead boards -> updated {config_path} ({len(live_boards)} live boards kept).")

    return len(live_boards)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate company ATS board slugs.")
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "data" / "companies.yaml",
        help="Path to companies.yaml",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Remove dead or empty boards from companies.yaml",
    )
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args()
    asyncio.run(validate_all(args.config, args.prune, args.concurrency))


if __name__ == "__main__":
    main()
