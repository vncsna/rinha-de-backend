"""Run against the Compose stack: python3 tests/smoke.py"""
import json
import unittest
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4


def request(path, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        "http://localhost:9999" + path,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.status, response.headers, response.read()


class SmokeTest(unittest.TestCase):
    def test_person_lifecycle(self):
        nickname = "test" + uuid4().hex[:20]
        person = {
            "apelido": nickname, "nome": "Ana Teste",
            "nascimento": "1995-04-12", "stack": ["Python", "Postgres"],
        }
        status, headers, _ = request("/pessoas", person)
        self.assertEqual(status, 201)
        status, _, body = request(headers["Location"])
        self.assertEqual(status, 200)
        found = json.loads(body)
        self.assertEqual({k: found[k] for k in person}, person)
        self.assertEqual(request("/pessoas", person)[0], 422)
        status, _, body = request("/pessoas?" + urllib.parse.urlencode({"t": nickname.upper()}))
        self.assertEqual(status, 200)
        self.assertIn(found, json.loads(body))
        self.assertEqual(request("/pessoas")[0], 400)
        self.assertEqual(request("/pessoas", {**person, "nome": None})[0], 422)
        self.assertEqual(request("/pessoas", {**person, "stack": [1]})[0], 400)
        self.assertEqual(request("/pessoas/" + str(uuid4()))[0], 404)
        status, _, body = request("/contagem-pessoas")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(int(body), 1)


    def test_literal_search(self):
        nickname = "lit" + uuid4().hex[:16]
        person = {"apelido": nickname, "nome": "Straße %_\\ literal",
                  "nascimento": "2000-01-01", "stack": None}
        self.assertEqual(request("/pessoas", person)[0], 201)
        for term in ["STRASSE", "%_\\ literal"]:
            status, _, body = request("/pessoas?" + urllib.parse.urlencode({"t": term}))
            self.assertEqual(status, 200)
            self.assertIn(nickname, [row["apelido"] for row in json.loads(body)])


if __name__ == "__main__":
    unittest.main()
