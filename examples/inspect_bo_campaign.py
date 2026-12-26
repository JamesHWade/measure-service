"""Read aggregate counts for one current BO-MCP campaign at a trusted REST endpoint.

Set MEASURE_BO_API_KEY in the environment. Use HTTPS or a loopback server.
Detailed settings, observations and server messages stay out of the summary.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os

import httpx

from measure_service.bo_campaign_client import inspect_bo_campaign


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # Never echo an accidental credential in an unrecognized argument.
        super().error("Supply --base-url and --campaign-id. Use --help for details.")


async def _summary(base_url: str, campaign_id: str) -> dict:
    key = os.environ.get("MEASURE_BO_API_KEY", "")
    if not key or not all("!" <= char <= "~" for char in key):
        raise SystemExit("Set MEASURE_BO_API_KEY to a nonempty API key without whitespace.")
    # This example accepts only the documented path, with no URL credentials or query.
    url = httpx.URL(base_url)
    if url.userinfo or url.raw_path not in (b"/api/v1", b"/api/v1/") or url.fragment:
        raise ValueError("Invalid base URL")
    async with httpx.AsyncClient(
        base_url=url,
        headers={"X-API-Key": key},
        follow_redirects=False,
        trust_env=False,
        timeout=10.0,
    ) as client:
        view = await inspect_bo_campaign(client, campaign_id)
    config = view["config"]
    return {
        "iteration": view["campaign"]["iteration"],
        "parameters": len(config["parameters"]),
        "objectives": len(config["objectives"]),
        "batch_size": config["batch_size"],
        "suggestions": len(view["suggestions"]),
        "results": len(view["results"]),
        "historical_decision_supported": view["historical_decision_supported"],
    }


def main(argv: list[str] | None = None) -> None:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--base-url", required=True, help="Trusted API root ending in /api/v1/")
    parser.add_argument("--campaign-id", required=True, help="Canonical campaign UUID")
    args = parser.parse_args(argv)
    try:
        summary = asyncio.run(_summary(args.base_url, args.campaign_id))
    except (ValueError, OverflowError, httpx.InvalidURL, httpx.HTTPError):
        # Transport and validation exceptions may contain request or server data.
        raise SystemExit(
            "Inspection failed. Check the endpoint, access, campaign ID and response limits."
        ) from None
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
