"""UCI Online Retail II. Use a fresh SQLite workspace for every run."""
import json
import os
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from src.backend import uci, worker
from src.backend.api import create_app
from src.backend.config import Settings, api_key

ROOT = Path(__file__).resolve().parents[1]
QUESTION = "英国2011年11月净销售额环比"
RESULT = ROOT / "tests/results/online-retail-ii.json"


def analyze(cfg, version):
    live = cfg.mode == "hosted"
    with TestClient(create_app(cfg, embedded=False)) as client:
        client.get("/").raise_for_status()
        api = "/api/v1"
        client.headers["X-CSRF-Token"] = client.get(api + "/bootstrap").json()["csrf"]

        def post(path, **data):
            return client.post(api + path, json=data).raise_for_status().json()

        sid = post("/sessions", version_id=version)["session_id"]
        rid = post("/runs", session_id=sid, question=QUESTION, allow_hosted=live)["run_id"]
        db = client.app.state.db
        job = worker.claim(db, "interactive")
        assert job and job["id"] == rid
        worker.process(db, job)
        run = client.get(f"{api}/runs/{rid}").raise_for_status().json()
        assert run["status"] == "succeeded", run.get("error")
        data = client.get(f"{api}/results/{rid}/rows").raise_for_status().json()
        evidence = client.get(f"{api}/claims/{rid}").raise_for_status().json()
        assert data["verified"] and data["total"] == 1
        assert evidence["version"] == version and evidence["facts"] and evidence["queries"]
        if live:
            assert data["usage"]["calls"] > 0
        row = data["rows"][0]
        now, base = (Decimal(str(row[k])) for k in ("net_sales", "base_net_sales"))
        assert now == Decimal("1282805.78") and base == Decimal("877438.19")
        assert Decimal(str(row["delta_net_sales"])) == now - base
        assert Decimal(str(row["pct_net_sales"])) == round((now - base) * 100 / base, 2)
        view = post("/reports", title=QUESTION, turn=rid, panel="图表", chart="柱状图", metric="net_sales")
        saved = client.get(api + "/reports", params={"version_id": version}).raise_for_status().json()
        assert any(r["id"] == view["id"] and r["view"]["turn"] == rid for r in saved)
        return dict(question=QUESTION, currency="GBP", current=str(now), previous=str(base),
                    difference=str(now-base), change_percent=str(round((now-base)*100/base, 2)),
                    verified=data["verified"], facts=len(evidence["facts"]),
                    queries=len(evidence["queries"]), report_saved=True)


def test_retail(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAPILOT_HOME", str(tmp_path))
    live = os.getenv("CARTSCOPE_LIVE") == "1"
    monkeypatch.setenv("DATAPILOT_MODEL_MODE", "hosted" if live else "demo")
    monkeypatch.delenv("DATAPILOT_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATAPILOT_DB", raising=False)
    cfg = Settings.load(ROOT / "config.example.ini")
    if live and not api_key(cfg):
        raise RuntimeError(f"Missing {cfg.key_env}")
    archive = uci.download(ROOT / ".cache/uci-check")
    db = uci.Store(cfg)
    version = uci.install(db, archive, approve=True)
    info = json.loads((tmp_path / "uci/manifest.json").read_text("utf8"))
    assert info["state"] == "published" and info["reconciled"]
    result = dict(dataset=info["dataset"], doi=info["doi"], mode=cfg.model if live else "local_rules",
                  rows=info["counts"], source_hash=info["source_hash"], checks=info["checks"],
                  report=analyze(cfg, version))
    if live:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif os.getenv("CARTSCOPE_RECORD") == "1":
        RESULT.parent.mkdir(exist_ok=True)
        RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    else:
        assert result == json.loads(RESULT.read_text("utf8"))
