"""Compare asyncio and uvloop using isolated Compose projects and h11."""
import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent.parent
parser = argparse.ArgumentParser()
parser.add_argument("--seconds", type=float, default=15)
parser.add_argument("--repeats", type=int, default=3)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
if args.seconds <= 0 or args.repeats < 1:
    parser.error("seconds and repeats must be positive")

project = "rinha2024-loops-" + uuid.uuid4().hex[:10]
results = []
args.output.parent.mkdir(parents=True, exist_ok=True)
env = dict(os.environ, DB_POOL_SIZE="6")

with tempfile.TemporaryDirectory(prefix="rinha2024-loops-") as directory:
    directory = Path(directory)
    override = directory / "override.yml"
    override.write_text('services:\n  nginx:\n    ports: !override ["127.0.0.1::9999"]\n')
    compose = ["docker", "compose", "-p", project, "-f", str(ROOT / "docker-compose.yml"),
               "-f", str(override)]

    def run(command, **kwargs):
        return subprocess.run(command, env=env, check=True, **kwargs)

    def down():
        run(compose + ["down", "-v", "--remove-orphans"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)

    def wait_ready(port):
        for _ in range(60):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/clientes/1/extrato", timeout=2):
                    return
            except (OSError, urllib.error.URLError):
                time.sleep(1)
        raise RuntimeError("API did not become ready")

    try:
        for repeat in range(1, args.repeats + 1):
            loops = ("asyncio", "uvloop") if repeat % 2 else ("uvloop", "asyncio")
            for loop in loops:
                env["UVICORN_LOOP"] = loop
                build = "--build" if not results else "--no-build"
                run(compose + ["up", build, "-d", "--wait"], stdout=subprocess.DEVNULL)
                address = run(compose + ["port", "nginx", "9999"], capture_output=True, text=True)
                port = int(address.stdout.strip().rsplit(":", 1)[1])
                wait_ready(port)
                subprocess.run([sys.executable, str(ROOT / "tests/test_smoke.py")],
                               env=dict(env, BASE_URL=f"http://127.0.0.1:{port}"),
                               check=True, stdout=subprocess.DEVNULL)
                scenarios = [(workers, accounts) for workers in (8, 16, 32) for accounts in (1, 5)]
                random.Random(2024 + repeat).shuffle(scenarios)
                for workers, accounts in scenarios:
                    output = directory / "run.json"
                    run([sys.executable, str(ROOT / "evaluation/benchmark.py"), "--port", str(port),
                         "--workers", str(workers), "--accounts", str(accounts), "--seconds",
                         str(args.seconds), "--output", str(output)], stdout=subprocess.DEVNULL)
                    results.append(dict(loop=loop, repeat=repeat, **json.loads(output.read_text())))
                    args.output.write_text(json.dumps(results, indent=2) + "\n")
                    print(f"Completed {len(results)}/{12 * args.repeats} runs", flush=True)
                down()
    finally:
        down()
