"""Sample local TCP state counts for the Gatling client targeting port 9999."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import json
import time

STATES = {"01": "ESTABLISHED", "02": "SYN_SENT", "04": "FIN_WAIT1",
          "05": "FIN_WAIT2", "06": "TIME_WAIT", "08": "CLOSE_WAIT"}


def sample():
    counts = Counter()
    ports = set()
    for name in ("tcp", "tcp6"):
        for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:]:
            fields = line.split()
            local, remote, state = fields[1:4]
            if int(remote.rsplit(":", 1)[1], 16) == 9999:
                counts[STATES.get(state, state)] += 1
                ports.add(int(local.rsplit(":", 1)[1], 16))
    return {"time": datetime.now(timezone.utc).isoformat(),
            "states": counts, "distinct_source_ports": len(ports)}


if __name__ == "__main__":
    while True:
        print(json.dumps(sample()), flush=True)
        time.sleep(5)
