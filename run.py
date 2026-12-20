"""Launch the local workbench or an independent worker."""

import argparse
import logging

from src.backend import PRODUCT
from src.backend.config import Settings


def open_workbench(url):
    import webbrowser

    try:
        if webbrowser.open(url, new=2):
            return
    except Exception:
        logging.exception("Browser launch failed")
    logging.warning("Open %s in your browser", url)


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "role",
        nargs="?",
        choices=["all", "api", "interactive", "batch", "init"],
        default="all",
    )
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open-browser", action="store_true", help="Open after the server starts")
    args = p.parse_args()
    cfg = Settings.load()
    logging.basicConfig(level=cfg.log_level)
    if args.role in ("api", "all"):
        import uvicorn

        from src.backend.api import create_app

        app = create_app(cfg, embedded=args.role == "all")
        print(f"{PRODUCT} / {cfg.mode} / http://127.0.0.1:{args.port}", flush=True)
        class WorkbenchServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if args.open_browser and self.started and not self.should_exit:
                    from threading import Thread

                    port = self.servers[0].sockets[0].getsockname()[1]
                    url = f"http://127.0.0.1:{port}/"
                    Thread(target=open_workbench, args=(url,), daemon=True).start()

        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            log_level="warning",
        )
        WorkbenchServer(config).run()
    else:
        from src.backend.store import Store
        from src.backend.worker import start

        db = Store(cfg)
        if args.role != "init":
            stop, threads = start(db, (args.role,))
            try:
                for t in threads:
                    t.join()
            except KeyboardInterrupt:
                stop.set()


if __name__ == "__main__":
    main()
