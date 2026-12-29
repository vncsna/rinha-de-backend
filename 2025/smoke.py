"""Run with the backend and both processors running."""
import json
import time
import urllib.request
from uuid import uuid4

if __name__ == "__main__":
    with urllib.request.urlopen("http://localhost:9999/payments-summary", timeout=10) as response:
        before = sum(x["totalRequests"] for x in json.load(response).values())
    payload = json.dumps({"correlationId": str(uuid4()), "amount": 19.90}).encode()
    with urllib.request.urlopen(urllib.request.Request(
        "http://localhost:9999/payments", data=payload,
        headers={"Content-Type": "application/json"}), timeout=10) as response:
        assert response.status == 202
    for _ in range(30):
        with urllib.request.urlopen("http://localhost:9999/payments-summary", timeout=10) as response:
            summary = json.load(response)
        if sum(item["totalRequests"] for item in summary.values()) > before:
            print("A processed payment is visible in the summary")
            break
        time.sleep(1)
    else:
        raise SystemExit("No processed payment appeared within 30 seconds")
