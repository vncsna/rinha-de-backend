"""Run against the local stack."""
import json
import os
import urllib.request

BASE_URL = os.getenv("BASE_URL", "http://localhost:9999")

payload = {
    "id": "local-example",
    "transaction": {"amount": 41.12, "installments": 2, "requested_at": "2026-03-11T18:45:53Z"},
    "customer": {"avg_amount": 82.24, "tx_count_24h": 3, "known_merchants": ["MERC-016"]},
    "merchant": {"id": "MERC-016", "mcc": "5411", "avg_amount": 60.25},
    "terminal": {"is_online": False, "card_present": True, "km_from_home": 29.23},
    "last_transaction": None,
}
def test_smoke():
    with urllib.request.urlopen(f"{BASE_URL}/ready", timeout=30) as response:
        assert response.status == 200
    req = urllib.request.Request(f"{BASE_URL}/fraud-score",
        data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as response:
        result = json.load(response)
    assert result["fraud_score"] in (0, .2, .4, .6, .8, 1)
    assert result["approved"] == (result["fraud_score"] < .6)
    print(result)


if __name__ == "__main__":
    test_smoke()
