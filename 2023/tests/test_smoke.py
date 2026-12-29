"""Smoke test against the running Compose stack. Inserts one person."""
import json
import os
import urllib.parse
import urllib.request
from uuid import uuid4

BASE_URL = os.getenv("BASE_URL", "http://localhost:9999")


def test_smoke():
    nickname = "test" + uuid4().hex[:20]
    person = {
        "apelido": nickname,
        "nome": "Ana Teste",
        "nascimento": "1995-04-12",
        "stack": ["Python"],
    }
    request = urllib.request.Request(
        BASE_URL + "/pessoas", data=json.dumps(person).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        assert response.status == 201
        location = response.headers["Location"]
    with urllib.request.urlopen(BASE_URL + location, timeout=15) as response:
        found = json.load(response)
        assert all(found[key] == value for key, value in person.items())
    query = urllib.parse.urlencode({"t": nickname})
    with urllib.request.urlopen(BASE_URL + "/pessoas?" + query, timeout=15) as response:
        assert found in json.load(response)


if __name__ == "__main__":
    test_smoke()
