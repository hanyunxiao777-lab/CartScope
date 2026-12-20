"""Small synchronous Python client for a running local CartScope server."""

from pathlib import Path
from time import monotonic, sleep
import httpx


class CartScope:
    def __init__(self, url="http://127.0.0.1:8765", *, client=None):
        host = httpx.URL(url)
        if host.host not in ("localhost", "127.0.0.1") or host.scheme not in (
            "http",
            "https",
        ):
            raise ValueError("仅支持本机 CartScope 服务")
        self.owns_client = client is None
        self.client = (
            client
            if client is not None
            else httpx.Client(base_url=url, timeout=180, trust_env=False)
        )
        self.client.get("/").raise_for_status()
        self.client.headers["X-CSRF-Token"] = self.request("GET", "/bootstrap")["csrf"]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.owns_client:
            self.client.close()

    def request(self, method, path, **kwargs):
        response = self.client.request(method, "/api/v1" + path, **kwargs)
        response.raise_for_status()
        return response.json()

    def load(self, path):
        with Path(path).open("rb") as f:
            sid = self.request(
                "POST", "/tables/sessions", files={"file": (Path(path).name, f)}
            )["session_id"]
        return self.session(sid)

    def session(self, sid):
        import re

        if not re.fullmatch(r"tab_[a-f0-9]{32}", sid):
            raise ValueError("会话编号无效")
        return Session(self, sid)


class Session:
    def __init__(self, pilot, sid):
        self.pilot = pilot
        self.sid = sid
        self.path = "/tables/sessions/" + sid

    def preview(self, steps, related=()):
        body = dict(recipe={"steps": steps}, related=[s.sid for s in related])
        result = self.pilot.request("POST", self.path + "/branches/preview", json=body)
        return dict(result, proposal=body)

    def branch(self, preview, title):
        body = dict(preview["proposal"], preview_id=preview["preview_id"], title=title)
        result = self.pilot.request("POST", self.path + "/branches/commit", json=body)
        return self.pilot.session(result["id"])

    def experiments(self):
        return self.pilot.request("GET", self.path + "/branches/experiments")

    def analyze(
        self,
        question,
        *,
        allow_model=False,
        allow_code=False,
        auxiliary=(),
        frame_version=None,
        static_lookup=False,
        local_9b=False,
        explore=None,
        parent=None,
        timeout=300,
    ):
        body = dict(
            session_id=self.sid,
            question=question,
            allow_hosted=allow_model,
            allow_code=allow_code,
            auxiliary=[s.sid for s in auxiliary],
            frame_version=frame_version,
            static_lookup=static_lookup,
            local_9b=local_9b,
            explore=explore,
            parent_turn_id=parent,
        )
        run = self.pilot.request("POST", "/runs", json=body)["run_id"]
        end = monotonic() + timeout
        while monotonic() < end:
            data = self.pilot.request("GET", "/runs/" + run)
            if data["status"] == "succeeded":
                return self.pilot.request("GET", self.path + "/results/" + run)
            if data["status"] not in ("queued", "running"):
                return data
            sleep(0.5)
        raise TimeoutError(f"等待超时，服务端任务仍可能运行 {run}")


DataPilot = CartScope  # Backward-compatible SDK import.
