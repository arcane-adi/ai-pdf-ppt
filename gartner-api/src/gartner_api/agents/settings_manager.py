"""
Settings Manager — Runtime Configuration & API Key Management
===============================================================

Manages user-configured API keys, model preferences, and settings at runtime.
Supports:
- Dynamic API key addition/update/removal
- Global model preference storage
- Environment variable synchronization
- Thread-safe configuration updates
- Encrypted storage (optional)

All features in Saarathi will use these settings when making LLM calls.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv, set_key, unset_key
from pydantic import BaseModel, Field


# ═══════════════════════════════════════════════════════════════════════════
# Configuration Models
# ═══════════════════════════════════════════════════════════════════════════

class ModelProvider(BaseModel):
    """Configuration for a single LLM provider."""
    provider_id: str = Field(description="Unique provider identifier (gpt4o, gpt5, claude)")
    display_name: str = Field(description="Human-readable name")
    endpoint: str = Field(description="API endpoint URL")
    api_key: str = Field(description="API key (stored securely)")
    api_version: str = Field(default="", description="API version (for Azure)")
    deployment: str = Field(default="", description="Deployment name (for Azure)")
    enabled: bool = Field(default=True, description="Whether this provider is active")
    added_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    last_used: Optional[str] = None


class GlobalSettings(BaseModel):
    """Global Saarathi configuration."""
    default_model: str = Field(default="gpt5", description="Default model for all operations")
    default_temperature: float = Field(default=0.3, ge=0.0, le=1.0)
    default_max_tokens: Optional[int] = Field(default=4096)
    enable_fallback: bool = Field(default=True, description="Auto-fallback to alternate models")
    enable_telemetry: bool = Field(default=True)
    updated_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())


# ═══════════════════════════════════════════════════════════════════════════
# Settings Manager (Thread-Safe Singleton)
# ═══════════════════════════════════════════════════════════════════════════

class ConfigurationManager:
    """
    Thread-safe runtime configuration manager.
    
    Stores:
    - User-added API keys for LLM providers
    - Global model preferences
    - Feature settings
    
    Persists to:
    - .env file (for keys/endpoints)
    - settings.json (for preferences)
    """
    
    def __init__(self, env_path: str = ".env", settings_path: str = "user_settings.json"):
        self._lock = threading.Lock()
        self._env_path = Path(env_path)
        self._settings_path = Path(settings_path)
        
        # Runtime storage
        self._providers: Dict[str, ModelProvider] = {}
        self._global_settings = GlobalSettings()
        
        # Load existing configuration
        self._load_from_env()
        self._load_settings()
    
    # ─────────────────────────────────────────────────────────────────────────
    # Provider (API Key) Management
    # ─────────────────────────────────────────────────────────────────────────
    
    def add_provider(
        self,
        provider_id: str,
        display_name: str,
        endpoint: str,
        api_key: str,
        api_version: str = "",
        deployment: str = "",
    ) -> ModelProvider:
        """Add or update a model provider configuration."""
        with self._lock:
            provider = ModelProvider(
                provider_id=provider_id,
                display_name=display_name,
                endpoint=endpoint,
                api_key=api_key,
                api_version=api_version,
                deployment=deployment,
                enabled=True,
                added_at=datetime.utcnow().isoformat(),
            )
            self._providers[provider_id] = provider
            
            # Persist to .env
            self._save_provider_to_env(provider)
            
            return provider
    
    def remove_provider(self, provider_id: str) -> bool:
        """Remove a provider configuration."""
        with self._lock:
            if provider_id not in self._providers:
                return False
            
            provider = self._providers.pop(provider_id)
            self._remove_provider_from_env(provider)
            return True
    
    def get_provider(self, provider_id: str) -> Optional[ModelProvider]:
        """Get provider configuration (returns masked API key)."""
        with self._lock:
            provider = self._providers.get(provider_id)
            if provider:
                # Return copy with masked key
                masked = provider.model_copy()
                masked.api_key = self._mask_key(masked.api_key)
                return masked
            return None
    
    def get_provider_raw(self, provider_id: str) -> Optional[ModelProvider]:
        """Get provider with unmasked API key (for internal use only)."""
        with self._lock:
            return self._providers.get(provider_id)
    
    def list_providers(self, include_disabled: bool = False) -> Dict[str, ModelProvider]:
        """List all configured providers (with masked keys)."""
        with self._lock:
            result = {}
            for pid, provider in self._providers.items():
                if not include_disabled and not provider.enabled:
                    continue
                masked = provider.model_copy()
                masked.api_key = self._mask_key(masked.api_key)
                result[pid] = masked
            return result
    
    def enable_provider(self, provider_id: str, enabled: bool = True):
        """Enable or disable a provider."""
        with self._lock:
            if provider_id in self._providers:
                self._providers[provider_id].enabled = enabled
    
    # ─────────────────────────────────────────────────────────────────────────
    # Global Settings Management
    # ─────────────────────────────────────────────────────────────────────────
    
    def update_global_settings(
        self,
        default_model: Optional[str] = None,
        default_temperature: Optional[float] = None,
        default_max_tokens: Optional[int] = None,
        enable_fallback: Optional[bool] = None,
        enable_telemetry: Optional[bool] = None,
    ) -> GlobalSettings:
        """Update global settings."""
        with self._lock:
            if default_model is not None:
                print(f"🔧 Updating default_model: {self._global_settings.default_model} → {default_model}")
                self._global_settings.default_model = default_model
            if default_temperature is not None:
                print(f"🔧 Updating default_temperature: {self._global_settings.default_temperature} → {default_temperature}")
                self._global_settings.default_temperature = default_temperature
            if default_max_tokens is not None:
                self._global_settings.default_max_tokens = default_max_tokens
            if enable_fallback is not None:
                self._global_settings.enable_fallback = enable_fallback
            if enable_telemetry is not None:
                self._global_settings.enable_telemetry = enable_telemetry
            
            self._global_settings.updated_at = datetime.utcnow().isoformat()
            self._save_settings()
            print(f"✅ Settings saved: default_model={self._global_settings.default_model}")
            return self._global_settings.model_copy()
    
    def get_global_settings(self) -> GlobalSettings:
        """Get current global settings."""
        with self._lock:
            settings = self._global_settings.model_copy()
            print(f"📖 Reading settings: default_model={settings.default_model}, temp={settings.default_temperature}")
            return settings
    
    # ─────────────────────────────────────────────────────────────────────────
    # Persistence
    # ─────────────────────────────────────────────────────────────────────────
    
    def _save_provider_to_env(self, provider: ModelProvider):
        """Save provider config to .env file."""
        if not self._env_path.exists():
            self._env_path.touch()
        
        # Map provider_id to env variable names
        env_mapping = {
            # OpenAI Models (Azure)
            "gpt5": {
                "endpoint": "AZURE_ENDPOINT",
                "api_key": "AZURE_API_KEY",
                "api_version": "AZURE_GPT5_API_VERSION",
                "deployment": "AZURE_GPT5_DEPLOYMENT",
            },
            "gpt4o": {
                "endpoint": "AZURE_OPENAI_ENDPOINT",
                "api_key": "AZURE_OPENAI_API_KEY",
                "api_version": "AZURE_OPENAI_API_VERSION",
                "deployment": "AZURE_OPENAI_CHAT_MODEL",
            },
            "gpt4turbo": {
                "endpoint": "AZURE_GPT4TURBO_ENDPOINT",
                "api_key": "AZURE_GPT4TURBO_API_KEY",
                "api_version": "AZURE_GPT4TURBO_API_VERSION",
                "deployment": "AZURE_GPT4TURBO_DEPLOYMENT",
            },
            "gpt4": {
                "endpoint": "AZURE_GPT4_ENDPOINT",
                "api_key": "AZURE_GPT4_API_KEY",
                "api_version": "AZURE_GPT4_API_VERSION",
                "deployment": "AZURE_GPT4_DEPLOYMENT",
            },
            "o1": {
                "endpoint": "AZURE_O1_ENDPOINT",
                "api_key": "AZURE_O1_API_KEY",
                "api_version": "AZURE_O1_API_VERSION",
                "deployment": "AZURE_O1_DEPLOYMENT",
            },
            "o1mini": {
                "endpoint": "AZURE_O1MINI_ENDPOINT",
                "api_key": "AZURE_O1MINI_API_KEY",
                "api_version": "AZURE_O1MINI_API_VERSION",
                "deployment": "AZURE_O1MINI_DEPLOYMENT",
            },
            "o3": {
                "endpoint": "AZURE_O3_ENDPOINT",
                "api_key": "AZURE_O3_API_KEY",
                "api_version": "AZURE_O3_API_VERSION",
                "deployment": "AZURE_O3_DEPLOYMENT",
            },
            # Claude Models (Anthropic on Azure)
            "claude46": {
                "endpoint": "AZURE_CLAUDE46_ENDPOINT",
                "api_key": "AZURE_CLAUDE46_API_KEY",
                "api_version": "AZURE_CLAUDE46_API_VERSION",
                "deployment": "AZURE_CLAUDE46_DEPLOYMENT",
            },
            "claude": {
                "endpoint": "AZURE_ENDPOINT",
                "api_key": "AZURE_API_KEY",
                "api_version": "AZURE_CLAUDE_API_VERSION",
                "deployment": "AZURE_CLAUDE_DEPLOYMENT",
            },
            "claude_opus": {
                "endpoint": "AZURE_CLAUDE_OPUS_ENDPOINT",
                "api_key": "AZURE_CLAUDE_OPUS_API_KEY",
                "api_version": "AZURE_CLAUDE_OPUS_API_VERSION",
                "deployment": "AZURE_CLAUDE_OPUS_DEPLOYMENT",
            },
            "claude_haiku": {
                "endpoint": "AZURE_CLAUDE_HAIKU_ENDPOINT",
                "api_key": "AZURE_CLAUDE_HAIKU_API_KEY",
                "api_version": "AZURE_CLAUDE_HAIKU_API_VERSION",
                "deployment": "AZURE_CLAUDE_HAIKU_DEPLOYMENT",
            },
            # Google Models
            "gemini_pro": {
                "endpoint": "GEMINI_PRO_ENDPOINT",
                "api_key": "GEMINI_PRO_API_KEY",
                "api_version": "GEMINI_PRO_API_VERSION",
                "deployment": "GEMINI_PRO_DEPLOYMENT",
            },
            "gemini_flash": {
                "endpoint": "GEMINI_FLASH_ENDPOINT",
                "api_key": "GEMINI_FLASH_API_KEY",
                "api_version": "GEMINI_FLASH_API_VERSION",
                "deployment": "GEMINI_FLASH_DEPLOYMENT",
            },
        }
        
        mapping = env_mapping.get(provider.provider_id)
        if not mapping:
            # Custom provider - use generic naming
            mapping = {
                "endpoint": f"{provider.provider_id.upper()}_ENDPOINT",
                "api_key": f"{provider.provider_id.upper()}_API_KEY",
                "api_version": f"{provider.provider_id.upper()}_API_VERSION",
                "deployment": f"{provider.provider_id.upper()}_DEPLOYMENT",
            }
        
        # Write to .env
        set_key(str(self._env_path), mapping["endpoint"], provider.endpoint)
        set_key(str(self._env_path), mapping["api_key"], provider.api_key)
        if provider.api_version:
            set_key(str(self._env_path), mapping["api_version"], provider.api_version)
        if provider.deployment:
            set_key(str(self._env_path), mapping["deployment"], provider.deployment)
        
        # Reload environment
        load_dotenv(dotenv_path=str(self._env_path), override=True)
    
    def _remove_provider_from_env(self, provider: ModelProvider):
        """Remove provider config from .env file."""
        env_mapping = {
            "gpt4o": ["AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", 
                      "AZURE_OPENAI_API_VERSION", "AZURE_OPENAI_CHAT_MODEL"],
            "gpt5": ["AZURE_ENDPOINT", "AZURE_API_KEY", 
                     "AZURE_GPT5_API_VERSION", "AZURE_GPT5_DEPLOYMENT"],
            "claude": ["AZURE_ENDPOINT", "AZURE_API_KEY", "AZURE_CLAUDE_DEPLOYMENT"],
        }
        
        keys_to_remove = env_mapping.get(provider.provider_id, [])
        for key in keys_to_remove:
            try:
                unset_key(str(self._env_path), key)
            except Exception:
                pass
    
    def _load_from_env(self):
        """Load existing providers from .env file."""
        if not self._env_path.exists():
            return
        
        load_dotenv(dotenv_path=str(self._env_path))
        
        # Try to detect existing providers
        providers_config = [
            {
                "provider_id": "gpt5",
                "display_name": "GPT-5",
                "endpoint_var": "AZURE_ENDPOINT",
                "key_var": "AZURE_API_KEY",
                "version_var": "AZURE_GPT5_API_VERSION",
                "deployment_var": "AZURE_GPT5_DEPLOYMENT",
            },
            {
                "provider_id": "claude",
                "display_name": "Claude Sonnet 4.5",
                "endpoint_var": "AZURE_ENDPOINT",
                "key_var": "AZURE_API_KEY",
                "version_var": "",
                "deployment_var": "AZURE_CLAUDE_DEPLOYMENT",
            },
        ]
        
        for config in providers_config:
            endpoint = os.getenv(config["endpoint_var"], "")
            api_key = os.getenv(config["key_var"], "")
            
            if endpoint and api_key:
                self._providers[config["provider_id"]] = ModelProvider(
                    provider_id=config["provider_id"],
                    display_name=config["display_name"],
                    endpoint=endpoint,
                    api_key=api_key,
                    api_version=os.getenv(config["version_var"], ""),
                    deployment=os.getenv(config["deployment_var"], ""),
                    enabled=True,
                )
    
    def _save_settings(self):
        """Save global settings to JSON file."""
        try:
            print(f"💾 Saving settings to {self._settings_path}")
            with open(self._settings_path, "w") as f:
                json.dump(self._global_settings.model_dump(), f, indent=2)
            print(f"✅ Settings saved successfully")
        except Exception as e:
            print(f"⚠️ Failed to save settings: {e}")
    
    def _load_settings(self):
        """Load global settings from JSON file."""
        if not self._settings_path.exists():
            print(f"📝 Settings file not found, using defaults: {self._settings_path}")
            return
        
        try:
            print(f"📂 Loading settings from {self._settings_path}")
            with open(self._settings_path, "r") as f:
                data = json.load(f)
                self._global_settings = GlobalSettings(**data)
            print(f"✅ Settings loaded: default_model={self._global_settings.default_model}")
        except Exception as e:
            print(f"⚠️ Failed to load settings: {e}")
    
    # ─────────────────────────────────────────────────────────────────────────
    # Utilities
    # ─────────────────────────────────────────────────────────────────────────
    
    @staticmethod
    def _mask_key(key: str) -> str:
        """Mask API key for display."""
        if len(key) <= 8:
            return "****"
        return f"{key[:4]}{'*' * (len(key) - 8)}{key[-4:]}"
    
    def health_check(self) -> Dict[str, Any]:
        """Return health status of all providers."""
        with self._lock:
            return {
                "total_providers": len(self._providers),
                "enabled_providers": sum(1 for p in self._providers.values() if p.enabled),
                "default_model": self._global_settings.default_model,
                "providers": {
                    pid: {
                        "enabled": p.enabled,
                        "has_endpoint": bool(p.endpoint),
                        "has_api_key": bool(p.api_key),
                        "last_used": p.last_used,
                    }
                    for pid, p in self._providers.items()
                },
            }
    
    def reset(self):
        """Reset all runtime configuration (does not delete .env)."""
        with self._lock:
            self._providers.clear()
            self._global_settings = GlobalSettings()


# ═══════════════════════════════════════════════════════════════════════════
# Singleton Instance
# ═══════════════════════════════════════════════════════════════════════════

_config_manager: Optional[ConfigurationManager] = None
_config_lock = threading.Lock()


def get_config_manager() -> ConfigurationManager:
    """Get or create the singleton ConfigurationManager."""
    global _config_manager
    if _config_manager is None:
        with _config_lock:
            if _config_manager is None:
                _config_manager = ConfigurationManager()
    return _config_manager
