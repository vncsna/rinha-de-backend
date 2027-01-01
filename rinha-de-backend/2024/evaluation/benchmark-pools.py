"""Compare pool sizes on isolated Compose stacks. Requires Docker Compose v2."""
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

project = "rinha2024-pools-" + uuid.uuid4().hex[:10]
results = []
args.output.parent.mkdir(parents=True, exist_ok=True)

with tempfile.TemporaryDirectory(prefix="rinha2024-pools-") as directory:
    directory = Path(directory)
    override = directory / "override.yml"
    override.write_text('services:\n  nginx:\n    ports: !override ["127.0.0.1::9999"]\n')
    compose = ["docker", "compose", "-p", project, "-f", str(ROOT / "docker-compose.yml"),
               "-f", str(override)]
    env = os.environ.copy()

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
        for pool_size in (2, 4, 6, 10, 12):
            env["DB_POOL_SIZE"] = str(pool_size)
            run(compose + ["up", "--build", "-d", "--wait"], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            address = run(compose + ["port", "nginx", "9999"], capture_output=True, text=True)
            port = int(address.stdout.strip().rsplit(":", 1)[1])
            wait_ready(port)
            smoke_env = dict(env, BASE_URL=f"http://127.0.0.1:{port}")
            subprocess.run([sys.executable, str(ROOT / "tests/test_smoke.py")], env=smoke_env,
                           check=True, stdout=subprocess.DEVNULL)
            scenarios = [(workers, accounts, repeat) for workers in (8, 16, 32)
                         for accounts in (1, 5) for repeat in range(1, args.repeats + 1)]
            random.Random(2024).shuffle(scenarios)
            for workers, accounts, repeat in scenarios:
                output = directory / "run.json"
                run([sys.executable, str(ROOT / "evaluation/benchmark.py"), "--port", str(port),
                     "--workers", str(workers), "--accounts", str(accounts), "--seconds",
                     str(args.seconds), "--output", str(output)], stdout=subprocess.DEVNULL)
                measurement = json.loads(output.read_text())
                results.append(dict(pool_size=pool_size, repeat=repeat, **measurement))
                args.output.write_text(json.dumps(results, indent=2) + "\n")
                print(f"Completed {len(results)}/{30 * args.repeats} runs", flush=True)
            down()
    finally:
        down()
