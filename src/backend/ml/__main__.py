"""Local CLI. Outputs aggregate metadata only."""

import argparse
import json
from datetime import date
from sqlalchemy import select
from ..store import Store, datasets
from ..config import Settings
from . import profile, save


def main():
    p = argparse.ArgumentParser(description="CartScope 本地数据体检和特征快照")
    p.add_argument("action", choices=["versions", "profile", "snapshot"])
    p.add_argument("--version")
    p.add_argument("--cutoff", type=date.fromisoformat)
    p.add_argument(
        "--recipe", choices=["baseline", "compact", "extended"], default="baseline"
    )
    args = p.parse_args()
    db = Store(Settings.load())
    try:
        if args.action == "versions":
            with db.business.connect() as cx:
                result = [
                    dict(r)
                    for r in cx.execute(
                        select(datasets.c.id, datasets.c.name).where(
                            datasets.c.state == "published"
                        )
                    ).mappings()
                ]
        else:
            if not args.version:
                p.error("请用 --version 指定已发布版本")
            t = args.cutoff or date.fromisoformat(db.dataset(args.version)["last"])
            if args.action == "profile":
                result = profile(db, args.version, t)
            else:
                result = save(db, args.version, t, args.recipe)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, LookupError) as e:
        p.error(str(e))
    finally:
        db.close()


if __name__ == "__main__":
    main()
