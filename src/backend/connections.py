"""Session-scoped OpenAI compatible connections for the embedded workbench."""
from copy import copy
from dataclasses import replace
from secrets import token_hex
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=150)
    endpoint: str = Field(min_length=1, max_length=512)
    key: SecretStr = Field(default_factory=lambda: SecretStr(""))

    def validate_endpoint(self):
        url = urlsplit(self.endpoint)
        local = url.hostname in {"127.0.0.1", "localhost", "::1"}
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or url.scheme not in ({"http", "https"} if local else {"https"})
                or any(c.isspace() or ord(c)<32 for c in self.endpoint)
                or chr(92) in self.endpoint or url.port == 0
                or url.path.rstrip("/").endswith("/chat/completions")):
            raise ValueError("invalid endpoint")
        key = self.key.get_secret_value()
        if (not local and not key) or len(key)>4096 or any(not 33<=ord(c)<=126 for c in key):
            raise ValueError("invalid key")
        if key and (key in self.model or key in self.endpoint):
            raise ValueError("credentials belong in the key field")


def register(app, db, prefix, embedded):
    db.connections = {}
    path = prefix + "/connections"

    @app.post(path)
    async def add(request: Request):
        if not embedded:
            raise ValueError("临时连接需用 python run.py 启动一体化工作台")
        try:
            profile = Connection.model_validate_json(await request.body())
            profile.validate_endpoint()
        except (ValidationError, ValueError):
            raise ValueError("请检查模型名、密钥及 API 根地址。远程服务需 HTTPS 和密钥，本机可用 HTTP。") from None
        if len(db.connections) >= 20:
            raise ValueError("临时连接已满，请先移除不用的连接")
        ident = token_hex(16)
        db.connections[ident] = profile
        return dict(id=ident, model=profile.model, host=urlsplit(profile.endpoint).netloc)

    @app.delete(path + "/{ident}")
    def remove(ident: str):
        db.connections.pop(ident, None)
        return {"removed": True}


def scoped(db, ident):
    if not ident:
        return db
    profile = db.connections.get(ident)
    if not profile:
        raise ValueError("临时模型连接已失效，请重新添加后发起新分析")
    view = copy(db)
    view.cfg = replace(db.cfg, mode="hosted", model=profile.model,
                       endpoint=profile.endpoint.rstrip("/"), key_env="",
                       connection_key=profile.key, using_local=False)
    return view
