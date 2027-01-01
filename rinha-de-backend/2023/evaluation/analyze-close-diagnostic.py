"""Summarize a run produced by run-close-diagnostic.sh."""
import argparse
from collections import Counter
from pathlib import Path
import json
import re


def tcp_counters(path):
    lines = path.read_text().splitlines()
    for i, line in enumerate(lines[:-1]):
        if line.startswith("TcpExt:") and lines[i + 1].startswith("TcpExt:"):
            return dict(zip(line.split()[1:], map(int, lines[i + 1].split()[1:])))
    return {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    gatling = (directory / "gatling.log").read_text()
    nginx = (directory / "nginx.log").read_text()
    failures = re.findall(
        r"Request '([^']+)' failed for user (\d+): j.i.IOException: Premature close",
        gatling,
    )
    access = set()
    for line in nginx.splitlines():
        if not line.startswith("nginx-1  | "):
            continue
        parts = line.split(" | ", 1)[1].split("|")
        if len(parts) != 10 or not parts[1].isdigit():
            continue
        _, user, method, path, *_ = parts
        kind = "criação" if method == "POST" else "consulta" if path.startswith("/pessoas/") else "search"
        access.add((user, kind))
    matched = sum(
        (user, name if name in ("criação", "consulta") else "search") in access
        for name, user in failures
    )
    result = {
        "premature_closes": len(failures),
        "by_request": dict(Counter(name for name, _ in failures)),
        "matched_nginx_access": matched,
        "unmatched_nginx_access": len(failures) - matched,
    }
    keys = ("ListenOverflows", "ListenDrops", "TCPReqQFullDoCookies", "TCPReqQFullDrop")
    for scope in ("nginx", "host"):
        before = directory / f"{scope}-netstat-before.txt"
        after = directory / f"{scope}-netstat-after.txt"
        if before.exists() and after.exists():
            a, b = tcp_counters(before), tcp_counters(after)
            result[f"{scope}_counter_delta"] = {k: b.get(k, 0) - a.get(k, 0) for k in keys}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
