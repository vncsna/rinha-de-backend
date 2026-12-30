"""Compare asyncio and uvloop against api1 using isolated Compose projects."""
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
parser.add_argument("--seconds", type=float, default=12)
parser.add_argument("--repeats", type=int, default=3)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
if args.seconds <= 0 or args.repeats < 1:
    parser.error("seconds and repeats must be positive")

project = "rinha2023-loops-" + uuid.uuid4().hex[:10]
results = []
args.output.parent.mkdir(parents=True, exist_ok=True)
env = dict(os.environ, DB_POOL_SIZE="8", API_CPU_LIMIT="0.30", DB_CPU_LIMIT="0.75")
scenarios = [(8, "mixed"), (16, "mixed"), (32, "mixed")]

with tempfile.TemporaryDirectory(prefix="rinha2023-loops-") as directory:
    directory = Path(directory)
    override = directory / "override.yml"
    override.write_text(
        'services:\n  api1:\n    ports: !override ["127.0.0.1::8000"]\n'
    )
    compose = [
        "docker", "compose", "-p", project,
        "-f", str(ROOT / "docker-compose.yml"),
        "-f", str(override),
    ]

    def run(command, **kwargs):
        return subprocess.run(command, env=env, check=True, **kwargs)

    def down():
        run(
            compose + ["down", "-v", "--remove-orphans"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def wait_ready(port):
        for _ in range(60):
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/contagem-pessoas", timeout=2
                ):
                    return
            except (OSError, urllib.error.URLError):
                time.sleep(1)
        raise RuntimeError("API did not become ready")

    try:
        for repeat in range(1, args.repeats + 1):
            loops = ("asyncio", "uvloop") if repeat % 2 else ("uvloop", "asyncio")
            for loop in loops:
                env["UVICORN_LOOP"] = loop
                run(compose + ["up", "--build", "-d", "--wait"],
                    stdout=subprocess.DEVNULL)
                address = run(compose + ["port", "api1", "8000"],
                              capture_output=True, text=True)
                port = int(address.stdout.strip().rsplit(":", 1)[1])
                wait_ready(port)
                subprocess.run(
                    [sys.executable, str(ROOT / "tests/test_smoke.py")],
                    env=dict(env, BASE_URL=f"http://127.0.0.1:{port}"),
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                order = scenarios.copy()
                random.Random(2023 + repeat).shuffle(order)
                for workers, mode in order:
                    output = run(
                        [
                            sys.executable,
                            str(ROOT / "evaluation/benchmark.py"),
                            "--port", str(port),
                            "--workers", str(workers),
                            "--mode", mode,
                            "--seconds", str(args.seconds),
                        ],
                        capture_output=True,
                        text=True,
                    )
                    results.append(
                        dict(loop=loop, repeat=repeat, **json.loads(output.stdout))
                    )
                    args.output.write_text(json.dumps(results, indent=2) + "\n")
                    print(
                        f"Completed {len(results)}/{len(scenarios) * 2 * args.repeats} runs",
                        flush=True,
                    )
                down()
    finally:
        down()
