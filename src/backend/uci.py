"""Install UCI Online Retail II. Original work: D. Chen, DOI 10.24432/C5CG6D, CC BY 4.0."""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from .config import Settings
from .datasets.ingest import ingest, publish
from . import assets
from .store import Store, datasets

URL = "https://archive.ics.uci.edu/static/public/502/online+retail+ii.zip"
NAME = "online_retail_II.xlsx"


def download(folder: Path) -> Path:
    """Cache the official archive after checking its workbook and ZIP integrity."""
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / "uci502.zip"
    if archive.exists():
        validate_archive(archive)
        return archive
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".partial", delete=False) as out:
        temp = Path(out.name)
    try:
        with urllib.request.urlopen(URL, timeout=90) as response, temp.open("wb") as dest:
            shutil.copyfileobj(response, dest)
        validate_archive(temp)
        temp.replace(archive)
    finally:
        temp.unlink(missing_ok=True)
    return archive


def validate_archive(path: Path):
    with zipfile.ZipFile(path) as z:
        entry = z.getinfo(NAME)
        if not 0 < entry.file_size <= 100 * 1024**2:
            raise ValueError("工作簿大小异常")
        with z.open(entry) as src:
            while src.read(1024 * 1024):
                pass  # Reading to EOF checks the member CRC.


def install(db, archive=None, approve=False):
    folder = db.cfg.home / "uci"
    folder.mkdir(exist_ok=True)
    if not archive:
        archive = download(folder)
    xlsx = folder / NAME
    with zipfile.ZipFile(archive) as z:
        entry = z.getinfo(NAME)
        if entry.file_size > 100 * 1024**2:
            raise ValueError("工作簿过大")
        part = folder / (NAME + ".part")
        with z.open(entry) as inp, part.open("wb") as out:
            shutil.copyfileobj(inp, out)
        part.replace(xlsx)

    def notify(_, event):
        if event["rows"] % 50000 < 5000:
            print("rows", event["rows"], flush=True)

    v = ingest(db, xlsx, "UCI Online Retail II · 2009–2011", notify, mapping={"currency": "GBP"})
    assets.save(db, xlsx)
    row = db.get(datasets, v)
    s = row["summary"]
    report = {
        k: s[k]
        for k in (
            "counts",
            "source_hash",
            "first",
            "last",
            "amounts",
            "currency",
            "checks",
            "reconciled",
            "issues",
            "version_id",
        )
    }
    report.update(
        dataset="Chen, D. (2012). Online Retail II",
        doi="10.24432/C5CG6D",
        license="https://creativecommons.org/licenses/by/4.0/",
        source=URL,
        conflicts=len(s["conflicts"]),
        state=row["state"],
    )
    if (
        approve
        and s["counts"]["raw"] == 1067371
        and s["reconciled"]
        and not s["conflicts"]
        and (s["first"], s["last"]) == ("2009-12-01", "2011-12-09")
    ):
        publish(db, v, s["source_hash"])
        report["state"] = "published"
    (folder / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), "utf8"
    )
    assets.save(db, folder / "manifest.json")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if approve and report["state"] != "published":
        raise ValueError("数据未通过自动核对，已保留待审核版本")
    return v


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="下载或导入 UCI Online Retail II")
    parser.add_argument("--archive", type=Path, help="使用已有 ZIP 导入")
    parser.add_argument("--publish", action="store_true", help="核对通过后在本机发布")
    parser.add_argument("--download-only", type=Path, metavar="DIR", help="仅下载 ZIP 到指定目录，不连接数据库")
    args = parser.parse_args()
    if args.download_only is not None:
        if args.archive or args.publish:
            parser.error("--download-only 不能与 --archive 或 --publish 同用")
        print(download(args.download_only).resolve())
    else:
        install(Store(Settings.load()), args.archive, args.publish)
