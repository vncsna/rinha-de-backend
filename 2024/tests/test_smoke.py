"""Run against a fresh local stack. Mutates account 1."""
import concurrent.futures
import json
import os
import urllib.error
import urllib.request

BASE_URL = os.getenv("BASE_URL", "http://localhost:9999")

def post(value, kind):
    data = json.dumps({"valor": value, "tipo": kind, "descricao": "teste"}).encode()
    req = urllib.request.Request(f"{BASE_URL}/clientes/1/transacoes",
                                 data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None

def test_smoke():
    assert post(100000, "c")[0] == 200
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: post(10000, "d"), range(30)))
    assert all(status in (200, 422) for status, _ in results)
    with urllib.request.urlopen(f"{BASE_URL}/clientes/1/extrato") as response:
        statement = json.load(response)
    assert statement["saldo"]["total"] >= -statement["saldo"]["limite"]
    assert len(statement["ultimas_transacoes"]) <= 10
    print("Concurrent debit smoke test passed")


if __name__ == "__main__":
    test_smoke()
