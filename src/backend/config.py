import os
from configparser import ConfigParser
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import URL
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "src" / "frontend"


def api_key(cfg):
    if getattr(cfg, "connection_key", None) is not None:
        return cfg.connection_key.get_secret_value() or "local-only"
    key = os.getenv(cfg.key_env, "").strip()
    if os.name == "nt" and not key:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
                key = str(winreg.QueryValueEx(env, cfg.key_env)[0]).strip()
        except OSError:
            pass
    return key


def database_url(config, app, home, role="control"):
    external = config.getboolean("database", "external_enabled", fallback=False)
    override = os.getenv("DATAPILOT_DATABASE_URL")
    legacy = os.getenv("DATAPILOT_DB") or config.get(
        "database", "type", fallback=config.get("database", "backend", fallback="sqlite")
    )
    if legacy.lower() != "sqlite" or (override and (
        external or make_url(override).get_backend_name() != "sqlite"
    )):
        raise ValueError("请移除旧单库选择并使用 database.external_enabled")
    if not external:
        if override:
            return make_url(override)
        filename = config.get(
            "database", "filename", fallback=app.get("sqlite_file", "datapilot.db")
        )
        if not filename or Path(filename).name != filename or filename == "..":
            raise ValueError("database.filename 仅填写数据库文件名")
        return URL.create("sqlite", database=str(home / filename))
    drivers = {"mysql": "mysql+pymysql", "postgresql": "postgresql+psycopg"}
    backend = "mysql" if role == "business" else "postgresql"
    db = config[backend]
    variable = db.get("password_env", "")
    password = os.getenv(variable) if variable else db.get("password", "")
    if variable and not password:
        raise ValueError(f"未设置 {backend} 的密码环境变量")
    return URL.create(
        drivers[backend],
        username=db["user"],
        password=password,
        host=db["host"],
        port=db.getint("port"),
        database=db["database"],
        query={"charset": "utf8mb4"} if backend == "mysql" else {},
    )


@dataclass(frozen=True)
class Settings:
    home: Path
    url: str | URL = field(repr=False)
    mode: str
    model: str
    endpoint: str
    key_env: str
    timeout: int
    tool_timeout: int
    history: int
    parallel: int
    log_level: str
    context_budget: int = 32768
    experiment_fits: int = 120
    experiment_limit: int = 5
    experiment_seconds: int = 120

    candidate_cap: int = 200
    shortlist_cap: int = 40
    additions_cap: int = 15
    round_cap: int = 6
    combination_cap: int = 20
    validation_cap: int = 5
    family_cap: int = 3
    local_model: str = "gemma-4-26b-a4b-ud-q3_k_m"
    local_endpoint: str = "http://127.0.0.1:8091/v1"
    local_key_env: str = ""
    local_tool_protocol: str = "auto"
    local_thinking: bool = True
    using_local: bool = False
    harness: dict = field(default_factory=dict)
    rag: dict = field(default_factory=dict, repr=False)
    business_url: str | URL | None = field(default=None, repr=False)

    connection_key: object | None = field(default=None, repr=False, compare=False)

    def local_session(self):
        url = urlsplit(self.local_endpoint)
        if (
            url.scheme not in {"http", "https"}
            or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or url.username is not None
            or url.query
            or url.fragment
            or self.local_tool_protocol not in {"auto", "native", "json"}
            or not self.local_model
        ):
            raise ValueError("请检查 local_llm 的模型名和本机回环地址")
        cfg = replace(
            self,
            model=self.local_model,
            endpoint=self.local_endpoint,
            key_env=self.local_key_env,
            connection_key=None,
            using_local=True,
            timeout=max(150, self.timeout),
            tool_timeout=max(45, self.tool_timeout),
        )
        key = api_key(cfg) if cfg.key_env else "local-only"
        if not key:
            raise ValueError("未配置本机模型的密钥环境变量")
        return cfg, key

    @classmethod
    def load(cls, path=ROOT / "config.ini"):
        c = ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
        if not c.read(path, encoding="utf-8-sig"):
            raise RuntimeError("缺少 config.ini，请参考 config.example.ini")
        base = c["app"] if "app" in c else c["smartshop"]  # Legacy INI section
        home = Path(
            os.getenv("DATAPILOT_HOME")
            or path.parent / (base.get("data_dir") or ".datapilot")
        ).resolve()
        home.mkdir(parents=True, exist_ok=True)
        mode = os.getenv("DATAPILOT_MODEL_MODE", base.get("mode", "demo")).lower()
        if mode not in ("demo", "hosted"):
            raise ValueError("请显式指定 DATAPILOT_MODEL_MODE=demo 或 hosted")
        url = database_url(c, base, home)
        llm = c["llm"]
        return cls(
            home,
            url,
            mode,
            llm["model"],
            (llm.get("base_url") or llm["dashscope_base_url"]).rstrip("/"),
            llm["api_key_env"],
            base.getint("turn_timeout", 45),
            base.getint("tool_timeout", 12),
            base.getint("history_message_limit", 10),
            max(1, base.getint("max_parallel", 4)),
            c.get("logger", "level", fallback="WARNING"),
            max(
                2048,
                int(
                    os.getenv(
                        "DATAPILOT_CONTEXT_BUDGET", base.getint("context_budget", 32768)
                    )
                ),
            ),
            harness=dict(c["harness"]) if "harness" in c else {},
            rag={name: dict(c[name]) for name in ("milvus", "embedding", "product_search") if name in c},
            business_url=database_url(c, base, home, "business") if url.get_backend_name() != "sqlite" else None,
            experiment_fits=max(1, min(1000, base.getint("experiment_fits", 120))),
            **{
                name: max(1, min(cap, base.getint(name, cap)))
                for name, cap in (
                    ("candidate_cap", 200),
                    ("shortlist_cap", 40),
                    ("additions_cap", 15),
                    ("round_cap", 6),
                    ("combination_cap", 20),
                    ("validation_cap", 5),
                    ("family_cap", 3),
                )
            },
            experiment_limit=max(1, min(8, base.getint("experiment_limit", 5))),
            experiment_seconds=max(1, min(600, base.getint("experiment_seconds", 120))),
            local_model=c.get("local_llm", "model", fallback=cls.local_model),
            local_endpoint=c.get(
                "local_llm", "base_url", fallback=cls.local_endpoint
            ).rstrip("/"),
            local_key_env=c.get("local_llm", "api_key_env", fallback=""),
            local_tool_protocol=c.get("local_llm", "tool_protocol", fallback="auto"),
            local_thinking=c.getboolean("local_llm", "thinking", fallback=True),
        )
