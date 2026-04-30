from __future__ import annotations

import os, threading, concurrent.futures, time, asyncio
from datetime import datetime, timedelta
from functools import lru_cache, wraps
from typing import Tuple, Dict, Any, Callable, Optional
from dotenv import load_dotenv
from azure.identity import ClientSecretCredential, get_bearer_token_provider
from langchain_openai import AzureChatOpenAI, AzureOpenAIEmbeddings
from openai import AzureOpenAI
from anthropic import AnthropicFoundry

# ENV

ENV_PATH = os.getenv("ENV_PATH", os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", ".env"))
load_dotenv(dotenv_path=ENV_PATH)


# GLOBAL CACHING DECORATORS
# ------------------------------------------------------------------
# These two caches back every `@global_cached` / `@async_global_cached`
# decorator in the codebase. The previous implementation used plain dicts
# with TTL-on-read only and no size cap, which caused two distinct memory
# leaks:
#   1. Expired entries were only pruned when the same key was re-queried,
#      so keys that are never repeated (e.g. user queries, request IDs,
#      anything containing an object's memory address) stuck around forever.
#   2. No size cap → the dicts could grow indefinitely on a long-running
#      server, holding entire SQL result rows / LLM responses in RAM.
#
# The new implementation uses OrderedDict (LRU) with a hard max size and
# proactive eviction of expired entries whenever the cache is accessed.
# ------------------------------------------------------------------
from collections import OrderedDict

_GLOBAL_CACHE_MAX_ENTRIES = int(os.getenv("GLOBAL_CACHE_MAX_ENTRIES", "2048"))
_global_cache_lock = threading.Lock()
_async_global_cache_lock = threading.Lock()

_async_global_cache: "OrderedDict[str, Any]" = OrderedDict()
_async_global_cache_expiry: "Dict[str, datetime]" = {}

_global_cache: "OrderedDict[str, Any]" = OrderedDict()
_global_cache_expiry: "Dict[str, datetime]" = {}


def _prune_expired(cache: "OrderedDict[str, Any]", expiry: "Dict[str, datetime]") -> None:
    """Drop all entries whose TTL has elapsed. Caller must hold the lock."""
    now = datetime.now()
    # Copy keys to avoid mutation-during-iteration
    for key in list(expiry.keys()):
        if expiry.get(key, datetime.min) <= now:
            cache.pop(key, None)
            expiry.pop(key, None)


def _enforce_cache_size(
    cache: "OrderedDict[str, Any]", expiry: "Dict[str, datetime]"
) -> None:
    """Evict oldest entries (LRU) until cache is within the size cap."""
    while len(cache) > _GLOBAL_CACHE_MAX_ENTRIES:
        oldest_key, _ = cache.popitem(last=False)
        expiry.pop(oldest_key, None)


def async_global_cached(ttl_minutes=60):
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            cache_key = f"{func.__module__}.{func.__name__}:{args}:{kwargs}"
            with _async_global_cache_lock:
                _prune_expired(_async_global_cache, _async_global_cache_expiry)
                if cache_key in _async_global_cache:
                    _async_global_cache.move_to_end(cache_key)
                    return _async_global_cache[cache_key]
            result = await func(*args, **kwargs)
            with _async_global_cache_lock:
                _async_global_cache[cache_key] = result
                _async_global_cache_expiry[cache_key] = (
                    datetime.now() + timedelta(minutes=ttl_minutes)
                )
                _async_global_cache.move_to_end(cache_key)
                _enforce_cache_size(_async_global_cache, _async_global_cache_expiry)
            return result
        return wrapper
    return decorator


def global_cached(ttl_minutes=60):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            cache_key = f"{func.__module__}.{func.__name__}:{args}:{kwargs}"
            with _global_cache_lock:
                _prune_expired(_global_cache, _global_cache_expiry)
                if cache_key in _global_cache:
                    _global_cache.move_to_end(cache_key)
                    return _global_cache[cache_key]
            result = func(*args, **kwargs)
            with _global_cache_lock:
                _global_cache[cache_key] = result
                _global_cache_expiry[cache_key] = (
                    datetime.now() + timedelta(minutes=ttl_minutes)
                )
                _global_cache.move_to_end(cache_key)
                _enforce_cache_size(_global_cache, _global_cache_expiry)
            return result
        return wrapper
    return decorator


def clear_global_caches() -> dict:
    """Manually flush both global caches. Handy from admin endpoints."""
    with _global_cache_lock:
        n_sync = len(_global_cache)
        _global_cache.clear()
        _global_cache_expiry.clear()
    with _async_global_cache_lock:
        n_async = len(_async_global_cache)
        _async_global_cache.clear()
        _async_global_cache_expiry.clear()
    return {"sync_evicted": n_sync, "async_evicted": n_async}


# AZURE / MODEL CONFIG
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
AZURE_API_KEY = os.getenv("AZURE_OPENAI_API_KEY")  # legacy fallback only
AZURE_API_VER = os.getenv("AZURE_OPENAI_API_VERSION", "2023-05-15")

# Azure AD (service principal) credentials used for all Azure OpenAI calls.
# The cloud team migrated shared LLM resources from API-key auth to AAD
# bearer-token auth (scope: https://cognitiveservices.azure.com/.default).
AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET")
AZURE_COGNITIVE_SCOPE = os.getenv(
    "AZURE_COGNITIVE_SCOPE", "https://cognitiveservices.azure.com/.default"
)


@lru_cache(maxsize=1)
def _get_azure_credential() -> ClientSecretCredential:
    """Build a single ClientSecretCredential from env vars (cached process-wide)."""
    if not (AZURE_TENANT_ID and AZURE_CLIENT_ID and AZURE_CLIENT_SECRET):
        raise RuntimeError(
            "Azure AD credentials missing: set AZURE_TENANT_ID, "
            "AZURE_CLIENT_ID and AZURE_CLIENT_SECRET in the environment."
        )
    return ClientSecretCredential(
        tenant_id=AZURE_TENANT_ID,
        client_id=AZURE_CLIENT_ID,
        client_secret=AZURE_CLIENT_SECRET,
    )


@lru_cache(maxsize=1)
def _get_azure_token_provider():
    """Bearer-token provider for Azure Cognitive Services (auto-refreshes)."""
    return get_bearer_token_provider(_get_azure_credential(), AZURE_COGNITIVE_SCOPE)

CHAT_DEPLOYMENT = os.getenv("AZURE_OPENAI_CHAT_MODEL", "gpt-5-Saarathi")

# Embeddings now live on a dedicated Azure Cognitive Services resource
# (separate from the chat-completion endpoint), supplied by the cloud team.
AZURE_EMBEDDINGS_ENDPOINT = os.getenv(
    "AZURE_EMBEDDINGS_ENDPOINT",
    "https://bdo-internal01-resource.cognitiveservices.azure.com/",
)
AZURE_EMBEDDINGS_API_VERSION = os.getenv(
    "AZURE_EMBEDDINGS_API_VERSION", "2024-02-01"
)
EMBED_DEPLOYMENT = os.getenv(
    "AZURE_OPENAI_EMBEDDING_MODEL", "text-embedding-3-large"
)

AZURE_GPT5_ENDPOINT = os.getenv("AZURE_ENDPOINT", "https://bdo-internal01-resource.services.ai.azure.com/")
AZURE_GPT5_API_KEY = os.getenv("AZURE_API_KEY", "")
AZURE_GPT5_API_VER = os.getenv("AZURE_GPT5_API_VERSION", "2024-12-01-preview")
AZURE_GPT5_DEPLOYMENT = os.getenv("AZURE_GPT5_DEPLOYMENT", "gpt-5-Saarathi")

CLAUDE_ENDPOINT_BASE = os.getenv("AZURE_ENDPOINT", "https://bdo-internal01-resource.services.ai.azure.com/")
CLAUDE_ENDPOINT = (CLAUDE_ENDPOINT_BASE.rstrip("/") + "/anthropic") if CLAUDE_ENDPOINT_BASE else ""
CLAUDE_API_KEY = os.getenv("AZURE_API_KEY", "")
CLAUDE_DEPLOYMENT = os.getenv("AZURE_CLAUDE_DEPLOYMENT", "claude-sonnet-4-5-saarathi02")

CLAUDE46_ENDPOINT = os.getenv(
    "AZURE_CLAUDE46_ENDPOINT",
    "https://bdo-internal01-resource.services.ai.azure.com/anthropic/",
)
CLAUDE46_API_KEY = os.getenv("AZURE_CLAUDE46_API_KEY", "") or CLAUDE_API_KEY
CLAUDE46_DEPLOYMENT = os.getenv("AZURE_CLAUDE46_DEPLOYMENT", "claude-sonnet-4-6")

CLAUDE_MAX_RETRIES = int(os.getenv("CLAUDE_MAX_RETRIES", "3"))
CLAUDE_RETRY_DELAY = float(os.getenv("CLAUDE_RETRY_DELAY", "1.0"))

SUPPORTED_CHAT_MODELS = {
    "gpt5": {"label": "GPT-5", "provider": "azure-openai"},
    "claude-sonnet-4.5": {"label": "Claude Sonnet 4.5", "provider": "anthropic"},
    "claude-sonnet-4.6": {"label": "Claude Sonnet 4.6", "provider": "anthropic"},
}


THREAD_POOL_WORKERS = int(os.getenv("THREAD_POOL_WORKERS", min(32, (os.cpu_count() or 4) * 5)))

_SHARED_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=THREAD_POOL_WORKERS
)


def run_in_executor(fn, *args, **kwargs):
    return _SHARED_EXECUTOR.submit(fn, *args, **kwargs).result()


async def run_in_executor_async(fn, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_SHARED_EXECUTOR, lambda: fn(*args, **kwargs))


# ------------------------------------------------------------------
# Chat Completion compatibility shim
# ------------------------------------------------------------------
# Newer Azure OpenAI deployments (gpt-4o on api-version>=2024-08-01-preview,
# gpt-5, o1/o3 families) REJECT the legacy `max_tokens` parameter with:
#   400 invalid_request_error / unsupported_parameter
#   "Unsupported parameter: 'max_tokens' is not supported with this model.
#    Use 'max_completion_tokens' instead."
#
# Older deployments (gpt-35-turbo, some gpt-4 on api-version=2023-05-15) still
# only understand `max_tokens`. To stay compatible with both, this helper
# always tries `max_completion_tokens` first and falls back to `max_tokens`
# if the server explicitly says the new name isn't supported. The mapping is
# cached per (endpoint, deployment) so we only pay the fallback cost once.

_chat_param_name_cache: "Dict[Tuple[str, str], str]" = {}
_chat_param_name_lock = threading.Lock()


def _resolve_max_tokens_param(client_endpoint: str, deployment: str) -> Optional[str]:
    """Return 'max_completion_tokens' or 'max_tokens' if we've learned it; else None."""
    with _chat_param_name_lock:
        return _chat_param_name_cache.get((client_endpoint, deployment))


def _remember_max_tokens_param(client_endpoint: str, deployment: str, name: str) -> None:
    with _chat_param_name_lock:
        _chat_param_name_cache[(client_endpoint, deployment)] = name


def safe_chat_completion(
    client: Any,
    *,
    model: str,
    messages: list,
    max_tokens: Optional[int] = None,
    **kwargs: Any,
):
    """Call `client.chat.completions.create` with a token-param compat shim.

    Always pass the desired cap via the `max_tokens=` kwarg to this helper —
    we'll translate it to whichever parameter name the deployment accepts.
    All other kwargs (temperature, top_p, tools, ...) are forwarded as-is.
    """
    endpoint = str(getattr(client, "_base_url", "") or getattr(client, "base_url", ""))
    preferred = _resolve_max_tokens_param(endpoint, model)

    def _call(param_name: Optional[str]):
        call_kwargs = dict(kwargs)
        if max_tokens is not None and param_name is not None:
            call_kwargs[param_name] = max_tokens
        return client.chat.completions.create(
            model=model, messages=messages, **call_kwargs
        )

    # Fast path: we've already learned which name this deployment wants.
    if preferred is not None:
        return _call(preferred)

    # Try the new name first — required by gpt-4o/gpt-5/o1/o3 on recent APIs.
    try:
        result = _call("max_completion_tokens")
        _remember_max_tokens_param(endpoint, model, "max_completion_tokens")
        return result
    except Exception as e:
        # Fall back only if the server specifically complained about the
        # parameter name. Any other 4xx/5xx must propagate unchanged.
        msg = str(e).lower()
        body = getattr(e, "body", None)
        body_msg = ""
        if isinstance(body, dict):
            inner = body.get("error") if isinstance(body.get("error"), dict) else body
            if isinstance(inner, dict):
                body_msg = str(inner.get("message", "")).lower()
        combined = f"{msg} {body_msg}"
        if (
            "max_completion_tokens" in combined
            and ("unsupported" in combined or "unknown" in combined or "unrecognized" in combined)
        ):
            result = _call("max_tokens")
            _remember_max_tokens_param(endpoint, model, "max_tokens")
            return result
        raise


# RETRY DECORATOR (FROM CODE 2)

def retry_on_rate_limit(max_retries=CLAUDE_MAX_RETRIES, delay=CLAUDE_RETRY_DELAY):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    msg = str(e).lower()
                    if any(x in msg for x in ("rate", "429", "overload")):
                        if attempt < max_retries - 1:
                            time.sleep(delay * (2 ** attempt))
                            continue
                    raise
        return wrapper
    return decorator


# CLIENT WRAPPER (FROM CODE 2)

class _ClientWrapper:
    """
    Universal client wrapper that supports OpenAI, Claude, and Gemini models.
    Provides a consistent .invoke() and .ainvoke() interface regardless of underlying client.
    """
    def __init__(self, client, client_type, deployment_name=None):
        self.client = client
        self.client_type = client_type
        self.deployment_name = deployment_name or AZURE_GPT5_DEPLOYMENT

    def _format_prompt(self, prompt):
        """Convert prompt to appropriate format for the underlying client"""
        from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, AIMessage
        
        # If it's already a string, return as-is
        if isinstance(prompt, str):
            return prompt, [{"role": "user", "content": prompt}]
        
        # If it's a list of LangChain messages, convert to OpenAI format
        if isinstance(prompt, list):
            messages = []
            text_parts = []
            
            for msg in prompt:
                if isinstance(msg, SystemMessage):
                    messages.append({"role": "system", "content": msg.content})
                    text_parts.append(f"System: {msg.content}")
                elif isinstance(msg, HumanMessage):
                    messages.append({"role": "user", "content": msg.content})
                    text_parts.append(f"User: {msg.content}")
                elif isinstance(msg, AIMessage):
                    messages.append({"role": "assistant", "content": msg.content})
                    text_parts.append(f"Assistant: {msg.content}")
                elif isinstance(msg, dict):
                    # Already in OpenAI format
                    messages.append(msg)
                    text_parts.append(f"{msg.get('role', 'user')}: {msg.get('content', '')}")
            
            # Return both text version and message list
            return "\\n\\n".join(text_parts), messages
        
        # Single message object
        if isinstance(prompt, BaseMessage):
            return prompt.content, [{"role": "user", "content": prompt.content}]
        
        # Fallback
        return str(prompt), [{"role": "user", "content": str(prompt)}]

    def invoke(self, prompt, **kwargs):
        if self.client_type == "gpt4o":
            # Legacy LangChain AzureChatOpenAI - pass through directly
            return self.client.invoke(prompt)

        # For other types, format the prompt first
        text_prompt, messages = self._format_prompt(prompt)

        if self.client_type in ("gpt5", "openai"):
            # Newer Azure OpenAI API versions require max_completion_tokens
            if "max_tokens" in kwargs:
                kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
            # GPT-5 / o1 / o3 reject any explicit temperature value (only the
            # default 1.0 is allowed). Strip it before sending to avoid 400s.
            kwargs.pop("temperature", None)
            r = self.client.chat.completions.create(
                model=self.deployment_name,
                messages=messages,
                **kwargs,
            )
            return type("R", (), {"content": r.choices[0].message.content})()

        if self.client_type == "claude":
            # Claude via AnthropicFoundry - use messages format
            return self._invoke_claude_with_retry(messages, **kwargs)
        
        # Fallback for unknown types
        raise ValueError(f"Unknown client type: {self.client_type}")
    
    async def ainvoke(self, prompt, **kwargs):
        return await asyncio.to_thread(self.invoke, prompt, **kwargs)

    @retry_on_rate_limit()
    def _invoke_claude_with_retry(self, messages, **kwargs):
        model = self.deployment_name or CLAUDE_DEPLOYMENT

        if 'max_tokens' not in kwargs:
            kwargs['max_tokens'] = 4096

        # Claude rejects "role": "system" inside messages — extract to top-level param
        system_parts = []
        filtered = []
        for m in messages:
            if m.get("role") == "system":
                system_parts.append(m["content"])
            else:
                filtered.append(m)

        if system_parts and "system" not in kwargs:
            kwargs["system"] = "\n\n".join(system_parts)

        r = self.client.messages.create(
            model=model,
            messages=filtered,
            **kwargs,
        )
        return type("R", (), {"content": r.content[0].text})()


# LLM CLIENTS (FROM CODE 2)

@lru_cache(maxsize=1)
def get_llm(temp: float = 0.0):
    """Backward-compatible default chat client.

    Historically returned an Azure GPT-4o client. The cloud team has retired
    GPT-4o for this app, so all callers now transparently get the GPT-5
    client instead. Kept as a thin alias so existing imports continue to
    work without touching every call site.
    """
    return get_gpt5()


@lru_cache(maxsize=1)
def get_gpt5():
    """
    Get GPT-5 client.
    
    Checks settings manager for dynamic configuration first,
    falls back to environment variables.
    """
    # Try to get from settings manager
    try:
        from .agents.settings_manager import get_config_manager
        config = get_config_manager()
        provider = config.get_provider_raw("gpt5")
        
        if provider and provider.enabled:
            return _ClientWrapper(
                AzureOpenAI(
                    api_version=provider.api_version or AZURE_GPT5_API_VER,
                    azure_endpoint=provider.endpoint,
                    azure_ad_token_provider=_get_azure_token_provider(),
                ),
                "openai",
                provider.deployment or AZURE_GPT5_DEPLOYMENT,
            )
    except Exception as e:
        print(f"⚠️ Settings manager not available, using env: {e}")
    
    # Fallback to environment variables
    return _ClientWrapper(
        AzureOpenAI(
            api_version=AZURE_GPT5_API_VER,
            azure_endpoint=AZURE_GPT5_ENDPOINT,
            azure_ad_token_provider=_get_azure_token_provider(),
        ),
        "openai",
        AZURE_GPT5_DEPLOYMENT,
    )


@lru_cache(maxsize=1)
def get_claude():
    """
    Get Claude client.
    
    Checks settings manager for dynamic configuration first,
    falls back to environment variables.
    """
    # Try to get from settings manager
    try:
        from .agents.settings_manager import get_config_manager
        config = get_config_manager()
        provider = config.get_provider_raw("claude")
        
        if provider and provider.enabled:
            claude_endpoint = provider.endpoint.rstrip("/") + "/anthropic" if provider.endpoint else CLAUDE_ENDPOINT
            return _ClientWrapper(
                AnthropicFoundry(
                    azure_ad_token_provider=_get_azure_token_provider(),
                    base_url=claude_endpoint,
                ),
                "claude",
                provider.deployment or CLAUDE_DEPLOYMENT,
            )
    except Exception as e:
        print(f"⚠️ Settings manager not available, using env: {e}")
    
    # Fallback to environment variables
    return _ClientWrapper(
        AnthropicFoundry(
            azure_ad_token_provider=_get_azure_token_provider(),
            base_url=CLAUDE_ENDPOINT,
        ),
        "claude",
        CLAUDE_DEPLOYMENT,
    )


def get_gpt5_model():
    return get_gpt5()


def get_claude_model():
    return get_claude()


@lru_cache(maxsize=1)
def get_claude46():
    """
    Get Claude Sonnet 4.6 client.

    Claude 4.6 lives on a DIFFERENT Azure AI Services resource than 4.5,
    so it has its own endpoint / deployment / (optional) API key.
    """
    try:
        from .agents.settings_manager import get_config_manager
        config = get_config_manager()
        provider = config.get_provider_raw("claude46")

        if provider and provider.enabled:
            endpoint = provider.endpoint.rstrip("/")
            if not endpoint.endswith("/anthropic"):
                endpoint += "/anthropic"
            return _ClientWrapper(
                AnthropicFoundry(
                    azure_ad_token_provider=_get_azure_token_provider(),
                    base_url=endpoint,
                ),
                "claude",
                provider.deployment or CLAUDE46_DEPLOYMENT,
            )
    except Exception as e:
        print(f"⚠️ Settings manager not available for Claude 4.6, using env: {e}")

    return _ClientWrapper(
        AnthropicFoundry(
            azure_ad_token_provider=_get_azure_token_provider(),
            base_url=CLAUDE46_ENDPOINT,
        ),
        "claude",
        CLAUDE46_DEPLOYMENT,
    )


# EMBEDDINGS + OPENAI CLIENT (UNCHANGED NAME)

@lru_cache(maxsize=1)
def get_embeddings() -> AzureOpenAIEmbeddings:
    return AzureOpenAIEmbeddings(
        azure_deployment=EMBED_DEPLOYMENT,
        azure_ad_token_provider=_get_azure_token_provider(),
        azure_endpoint=AZURE_EMBEDDINGS_ENDPOINT,
        openai_api_version=AZURE_EMBEDDINGS_API_VERSION,
    )


@lru_cache(maxsize=1)
def get_openai_client() -> AzureOpenAI:
    return AzureOpenAI(
        azure_ad_token_provider=_get_azure_token_provider(),
        api_version=AZURE_API_VER,
        azure_endpoint=AZURE_OPENAI_ENDPOINT,
    )


# HEALTH + WARM START

def shared_health_snapshot() -> Dict[str, Any]:
    return {
        "timestamp": time.time(),
        "llm_cached": bool(get_llm.cache_info().currsize),
        "embeddings_cached": bool(get_embeddings.cache_info().currsize),
        "executor_pending": _SHARED_EXECUTOR._work_queue.qsize(),
    }


def warm_start():
    get_llm()
    get_gpt5()
    get_claude()
    get_claude46()
    get_embeddings()
    print("✅ Warm start complete.")


def reload_model_clients():
    """
    Clear all cached model clients and reload from current configuration.
    
    Call this after updating API keys via the settings manager to ensure
    all subsequent calls use the new credentials.
    """
    # Clear all LRU caches
    get_llm.cache_clear()
    get_gpt5.cache_clear()
    get_claude.cache_clear()
    get_claude46.cache_clear()
    get_embeddings.cache_clear()
    get_openai_client.cache_clear()
    
    # Reload environment variables
    load_dotenv(dotenv_path=ENV_PATH, override=True)
    
    # Re-cache with new config
    try:
        get_llm()
        get_gpt5()
        get_claude()
        get_claude46()
        get_embeddings()
        print("✅ Model clients reloaded with updated configuration")
    except Exception as e:
        print(f"⚠️ Error reloading model clients: {e}")


def get_model_by_name(model_name: str, temperature: float = 0.3):
    """
    Get a model client by name - supports ANY user-configured provider.
    
    Args:
        model_name: Provider ID (e.g., "gpt5", "claude46", "gemini_pro", or any custom)
        temperature: Temperature setting (0.0-1.0)
    
    Returns:
        Model client wrapper that can be used with .invoke()
    """
    try:
        from .agents.settings_manager import get_config_manager
        config = get_config_manager()
        provider = config.get_provider_raw(model_name)
        
        if not provider:
            available = list(config.list_providers().keys())
            print(f"❌ Model '{model_name}' not found. Available: {available}")
            raise ValueError(
                f"Model '{model_name}' not configured. "
                f"Available models: {available}"
            )
        
        if not provider.enabled:
            print(f"❌ Model '{model_name}' is disabled")
            raise ValueError(f"Model '{model_name}' is disabled")
        
        print(f"📦 Creating client for {model_name}: endpoint={provider.endpoint}, deployment={provider.deployment}")
        
        # Determine model type from provider_id prefix or endpoint
        is_claude = (
            "claude" in provider.provider_id.lower() or
            "anthropic" in provider.endpoint.lower()
        )
        is_gemini = "gemini" in provider.provider_id.lower()
        is_openai = not is_claude and not is_gemini
        
        # Create appropriate client based on model type
        if is_claude:
            # Claude models use AnthropicFoundry
            claude_endpoint = provider.endpoint.rstrip("/")
            if not claude_endpoint.endswith("/anthropic"):
                claude_endpoint += "/anthropic"
            
            client = AnthropicFoundry(
                azure_ad_token_provider=_get_azure_token_provider(),
                base_url=claude_endpoint,
            )
            return _ClientWrapper(client, "claude", provider.deployment)
        
        elif is_gemini:
            # Gemini models - use Google's client (to be implemented)
            # For now, fall back to OpenAI-compatible API
            print(f"⚠️ Gemini support coming soon, treating as OpenAI-compatible")
            client = AzureOpenAI(
                api_version=provider.api_version or "v1",
                azure_endpoint=provider.endpoint,
                azure_ad_token_provider=_get_azure_token_provider(),
            )
            return _ClientWrapper(client, "openai", provider.deployment)
        
        else:
            # OpenAI models (GPT-4, GPT-5, o1, o3, etc.)
            # GPT-5 + o1/o3 are reasoning models: they ONLY accept the default
            # temperature (1.0) and reject any explicit temperature value with
            # 400 "unsupported_value". Route them through the raw AzureOpenAI
            # client (wrapped) so callers' `llm.temperature = 0.2` overrides
            # become harmless attribute writes that never reach the API.
            is_reasoning = provider.provider_id in ("gpt5", "o1", "o1mini", "o3")

            if is_reasoning:
                client = AzureOpenAI(
                    api_version=provider.api_version or "2024-12-01-preview",
                    azure_endpoint=provider.endpoint,
                    azure_ad_token_provider=_get_azure_token_provider(),
                )
                return _ClientWrapper(client, "openai", provider.deployment)
            else:
                # Standard GPT models
                return AzureChatOpenAI(
                    azure_deployment=provider.deployment or provider.provider_id,
                    azure_endpoint=provider.endpoint,
                    azure_ad_token_provider=_get_azure_token_provider(),
                    api_version=provider.api_version or "2024-08-01-preview",
                    temperature=temperature,
                )
    
    except ImportError:
        # Settings manager not available, fall back to hardcoded legacy behavior
        print(f"⚠️ Settings manager not available, using legacy model loading")
        model_name = model_name.lower()
        
        if model_name == "gpt5":
            return get_gpt5()
        elif model_name == "gpt5":
            return get_gpt5()
        elif model_name == "claude":
            return get_claude()
        else:
            raise ValueError(
                f"Model '{model_name}' not found in legacy mode. "
                f"Use 'gpt5', or 'claude'"
            )
    
    except Exception as e:
        print(f"⚠️ Error loading model '{model_name}': {e}")
        raise


_MODEL_DISPATCH = {
    # GPT-4o has been retired; legacy keys now resolve to GPT-5.
    "gpt4o": get_gpt5,
    "gpt-4o": get_gpt5,
    "gpt5": get_gpt5,
    "gpt-5": get_gpt5,
    "claude": get_claude,
    "claude-sonnet-4.5": get_claude,
    "claude-sonnet-45": get_claude,
    "claude-sonnet-4.6": get_claude46,
    "claude-sonnet-46": get_claude46,
}

_MODEL_KEY_TO_CANONICAL = {
    "gpt4o": "gpt5", "gpt-4o": "gpt5",
    "gpt5": "gpt5", "gpt-5": "gpt5",
    "claude": "claude-sonnet-4.5",
    "claude-sonnet-4.5": "claude-sonnet-4.5", "claude-sonnet-45": "claude-sonnet-4.5",
    "claude-sonnet-4.6": "claude-sonnet-4.6", "claude-sonnet-46": "claude-sonnet-4.6",
}


def validate_model_name(model_name: Optional[str]) -> Optional[str]:
    """
    Validate a model name from the UI.

    Returns None when model_name is None/empty (meaning "use default").
    Raises ValueError for unrecognised model names so the API layer
    can return a 400 instead of silently falling back.
    """
    if not model_name:
        return None
    key = model_name.lower().strip().replace("_", "-")
    if key not in _MODEL_DISPATCH:
        valid = list(SUPPORTED_CHAT_MODELS.keys())
        raise ValueError(
            f"Unknown model '{model_name}'. "
            f"Supported models: {valid}"
        )
    return key


def resolve_model_label(model_name: Optional[str]) -> str:
    """Return the human-readable label for a model key (e.g. 'GPT-4o')."""
    if not model_name:
        return "Default"
    key = model_name.lower().strip().replace("_", "-")
    canonical = _MODEL_KEY_TO_CANONICAL.get(key, key)
    meta = SUPPORTED_CHAT_MODELS.get(canonical)
    return meta["label"] if meta else model_name


def get_model_for_request(model_name: Optional[str] = None):
    """
    Get a model client based on the user's per-request selection from the UI.

    Supported values: "gpt5", "claude-sonnet-4.5", "claude-sonnet-4.6".
    Falls back to get_default_model() when model_name is None.

    If the selected model fails to initialise, falls back to default and
    prints a warning (the caller can still succeed instead of 500-ing).
    """
    if not model_name:
        return get_default_model()

    key = model_name.lower().strip().replace("_", "-")
    factory = _MODEL_DISPATCH.get(key)

    if not factory:
        print(f"⚠️ Unknown model '{model_name}', falling back to default")
        return get_default_model()

    try:
        client = factory()
        print(f"🎯 Using user-selected model: {resolve_model_label(model_name)}")
        return client
    except Exception as e:
        print(f"⚠️ Model '{model_name}' failed to load: {e} — falling back to default")
        return get_default_model()


def get_default_model():
    """
    Get the user's configured default model from settings manager.
    
    Returns:
        Model client for the default model
    """
    try:
        from .agents.settings_manager import get_config_manager
        config = get_config_manager()
        settings = config.get_global_settings()
        
        print(f"🔍 Loading default model: {settings.default_model} (temp={settings.default_temperature})")
        
        model = get_model_by_name(settings.default_model, settings.default_temperature)
        
        print(f"✅ Successfully loaded model: {settings.default_model}")
        
        return model
    except Exception as e:
        print(f"⚠️ Could not load default model from settings: {e}")
        print(f"⚠️ Falling back to GPT-5")
        return get_gpt5()  # Fallback to GPT-5
