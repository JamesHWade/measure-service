"""Qualify current campaign inspection on a disposable, authenticated BO-MCP API.

Run with the service interpreter. Only the child imports the optional planner.
The child uses a temporary working directory, two fresh keys and a private
SQLite database. There is no argument for an existing deployment or database.
"""

import asyncio
import hashlib
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


def source_identity():
    from importlib.metadata import version
    from importlib.util import find_spec

    packages = {}
    for module, name in (
        ("api", "bo-mcp-api"),
        ("bo_mcp_server", "bo-mcp-server"),
        ("bo_engine", "bo-engine"),
    ):
        root = Path(find_spec(module).origin).resolve().parent
        digest = hashlib.sha256()
        for path in sorted(root.rglob("*.py")):
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        info = {"version": version(name), "python_sha256": digest.hexdigest()}
        try:

            def git(*args):
                return subprocess.check_output(
                    ["git", *args], cwd=root, stderr=subprocess.DEVNULL, text=True
                ).strip()

            if git("ls-files", "--", "__init__.py") and not git("status", "--porcelain", "--", "."):
                info["revision"] = git("rev-parse", "HEAD")
        except (OSError, subprocess.CalledProcessError):
            pass
        packages[name] = info
    return packages


async def serve(fd):
    if os.environ.get("DATABASE_URL") != f"sqlite+aiosqlite:///{Path.cwd() / 'planner.db'}":
        raise RuntimeError("Use the disposable test launcher")
    import uvicorn
    from api.main import create_app
    from bo_mcp_server.domain import User
    from bo_mcp_server.storage import UserRepository, get_session, init_database

    await init_database()
    keys = json.load(sys.stdin)
    if keys:
        async with get_session() as session:
            for name, key in keys.items():
                await UserRepository(session).save(
                    User(
                        id=uuid4(),
                        name=name,
                        email=f"{name}@example.com",
                        api_key_hash=hashlib.sha256(key.encode()).hexdigest(),
                    )
                )
            await session.commit()
        Path("versions.json").write_text(json.dumps(source_identity()), encoding="utf-8")
    server = uvicorn.Server(uvicorn.Config(create_app(), access_log=False, log_level="warning"))
    await server.serve(sockets=[socket.socket(fileno=fd)])


@contextmanager
def planner(directory, keys):
    # Reserve the endpoint before starting the child, including during cold imports.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        fd = listener.fileno()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(directory),
            "DATABASE_URL": f"sqlite+aiosqlite:///{directory / 'planner.db'}",
            "DEV_AUTH": "false",
            "USE_ALEMBIC": "false",
            "BO_MCP_LOG_LEVEL": "WARNING",
        }
        with subprocess.Popen(
            [
                os.environ["MEASURE_BO_API_PYTHON"],
                "-I",
                str(Path(__file__).resolve()),
                "--serve",
                str(fd),
            ],
            cwd=directory,
            env=env,
            pass_fds=(fd,),
            stdin=subprocess.PIPE,
            text=True,
        ) as child:
            try:
                child.stdin.write(json.dumps(keys))
                child.stdin.close()
                yield f"http://127.0.0.1:{listener.getsockname()[1]}/api/v1/"
            finally:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()


async def seed(client):
    async def create(path, body):
        reply = await client.post(path, json=body)
        reply.raise_for_status()
        return reply.json()

    intake = {
        "name": "Synthetic coating inspection",
        "parameters": [{"name": "temperature", "type": "continuous", "bounds": [140, 160]}],
        "objectives": [{"name": "strength", "direction": "maximize"}],
        "backend": "botorch",
        "max_observations": 6,
        "random_seed": 7,
    }
    campaign = (await create("campaigns", {"intake": intake}))["campaign_id"]
    first, pending = (await create(f"suggestions/{campaign}/generate?batch_size=2", None))[
        "suggestions"
    ]
    result = {
        "parameter_values": first["parameter_values"],
        "suggestion_id": first["suggestion_id"],
        "objective_values": {"strength": 0.0},
        "measurement_uncertainty": {"strength": 0.3},
    }
    await create(f"results/{campaign}", {"results": [result], "source": "api"})
    return campaign, pending, result


def snapshot(directory):
    with closing(sqlite3.connect(f"file:{directory / 'planner.db'}?mode=ro", uri=True)) as db:
        return hashlib.sha256("\n".join(db.iterdump()).encode()).digest()


async def run(directory):
    import httpx

    from measure_service.bo_campaign_client import inspect_bo_campaign

    keys = {name: secrets.token_hex(32) for name in ("owner", "other")}
    views = []
    denials = []
    for restart in (False, True):
        with planner(directory, {} if restart else keys) as base:

            def client(name):
                return httpx.AsyncClient(
                    base_url=base, headers={"X-API-Key": keys[name]}, trust_env=False, timeout=90
                )

            async with client("owner") as owner, client("other") as other:
                # A 401 from a broken second key would not demonstrate isolation.
                (await other.get("campaigns")).raise_for_status()
                if not restart:
                    campaign, pending, result = await seed(owner)
                    before = snapshot(directory)
                for path in (
                    f"campaigns/{campaign}",
                    f"campaigns/{campaign}/config",
                    f"suggestions/{campaign}",
                    f"results/{campaign}",
                ):
                    response = await other.get(path)
                    if response.status_code not in (403, 404):
                        raise RuntimeError("Expected a foreign campaign refusal")
                    denials.append(response.status_code)
                view = await inspect_bo_campaign(owner, campaign)
                del view["endpoint"]  # Each child gets its own loopback port.
                views.append(view)
        if snapshot(directory) != before:
            raise RuntimeError("Inspection or restart changed planner records")
    if views[0] != views[1]:
        raise RuntimeError("Campaign changed across restart")
    (saved,) = view["results"]
    waiting = [s for s in view["suggestions"] if s["suggestion_id"] == pending["suggestion_id"]]
    if (
        len(view["suggestions"]) != 2
        or len(waiting) != 1
        or waiting[0]["status"] != pending["status"]
        or any(saved[k] != v for k, v in result.items())
        or view["config"]["max_observations"] != 6
        or view["historical_decision_supported"]
    ):
        raise RuntimeError("Unexpected settings, pending work, result or capabilities")
    return {
        "packages": json.loads((directory / "versions.json").read_text(encoding="utf-8")),
        "foreign_read_statuses": denials,
        "unchanged_after_restart": True,
        "historical_decision_supported": False,
        "pending": len(waiting),
        "results": len(view["results"]),
        "generation_method": waiting[0]["provenance"]["generation_method"],
        "reported_sd": saved["measurement_uncertainty"]["strength"],
    }


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        asyncio.run(serve(int(sys.argv[2])))
    else:
        with tempfile.TemporaryDirectory() as root:
            print(json.dumps(asyncio.run(run(Path(root).resolve())), indent=2))
