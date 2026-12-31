"""Pair test clients through the public HTTP flow, with short-lived local codes."""
import json
from urllib.request import Request, urlopen

from envcert.dashboard import access


def request(server, path, headers=None, data=None):
    defaults = {"Origin":server.url, "X-EnvCert":"dashboard", "Content-Type":"application/json"}
    req = Request(server.url + "/api/" + path, json.dumps(data).encode() if data is not None else None,
                  {**defaults, **(headers or {})})
    return urlopen(req, timeout=4)


def pair(server, code=None):
    with request(server, "pair", data={"code":code or access.issue(server.store)}) as res:
        cookie = res.headers["Set-Cookie"]
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
        return {"Cookie":cookie.split(";")[0], "X-EnvCert-Tab":json.load(res)["nonce"]}
