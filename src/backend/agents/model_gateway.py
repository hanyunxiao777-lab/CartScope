"""Model service settings, thinking mode and normalized tool transport."""
from langchain_openai import ChatOpenAI

def llm(cfg, key):
    options = {}
    custom = getattr(cfg, "connection_key", None) is not None
    local = not custom and (cfg.using_local or cfg.endpoint == cfg.local_endpoint)
    thinking = local and cfg.local_thinking
    if local or custom:
        import httpx

        client = httpx.Client(trust_env=False, follow_redirects=False)
        if thinking:
            from ..agents.thinking_time import ThinkingClock
            client.thinking_clock = clock = ThinkingClock()
            client.event_hooks["request"].append(clock.start)
            client.event_hooks["response"].append(clock.wrap)
            options["streaming"] = True
        options["http_client"] = client
    model = ChatOpenAI(
        **options,
        model=cfg.model,
        api_key=key,
        base_url=cfg.endpoint,
        temperature=0,
        max_retries=0,
        timeout=cfg.tool_timeout,
        use_responses_api=False,
        extra_body=(
            {"chat_template_kwargs": {"enable_thinking": thinking}}
            if local and cfg.model.casefold().startswith(("qwen", "gemma"))
            else None if local or custom else {"thinking": {"type": "disabled"}}
        ),
    )
    protocol = cfg.local_tool_protocol if local else "native"
    if protocol == "auto":
        protocol = "json" if cfg.model.casefold().startswith("gemma") else "native"
    object.__setattr__(model, "_cartscope_tool_protocol", protocol)
    return model
