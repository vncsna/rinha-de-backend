"""Run with the backend and both processors running."""
import json
import os
import time
import urllib.request

BASE_URL = os.getenv("BASE_URL", "http://localhost:9999")
from uuid import uuid4

def test_smoke():
    with urllib.request.urlopen(f"{BASE_URL}/payments-summary", timeout=10) as response:
        before = sum(x["totalRequests"] for x in json.load(response).values())
    payload = json.dumps({"correlationId": str(uuid4()), "amount": 19.90}).encode()
    with urllib.request.urlopen(urllib.request.Request(
        f"{BASE_URL}/payments", data=payload,
        headers={"Content-Type": "application/json"}), timeout=10) as response:
        assert response.status == 202
    for _ in range(30):
        with urllib.request.urlopen(f"{BASE_URL}/payments-summary", timeout=10) as response:
            summary = json.load(response)
        if sum(item["totalRequests"] for item in summary.values()) > before:
            print("A processed payment is visible in the summary")
            break
        time.sleep(1)
    else:
        raise AssertionError("No processed payment appeared within 30 seconds")


if __name__ == "__main__":
    test_smoke()
