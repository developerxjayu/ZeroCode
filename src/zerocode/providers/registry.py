"""Configured providers, their models, and which model a session uses."""

from __future__ import annotations

from ..secrets import Secrets
from ..storage import Session, Store, new_id
from .adapters import Thinking, describe_thinking, thinking_capability
from .base import (PRESETS, THINKING_STYLES, ModelInfo, Provider, ProviderError, input_kinds,
                   validate_base_url)
from .catalog import Catalog
from .client import ProviderClient


# Errors that another key may avoid, and how long (seconds) to rest the failing one.
KEY_ERRORS = {"rate_limit": 60.0, "credits": 3600.0, "auth": 3600.0}


class ModelUnavailable(Exception):
    pass


class Registry:
    def __init__(self, store: Store, secrets: Secrets, client: ProviderClient | None = None):
        self.store = store
        self.secrets = secrets
        self.client = client or ProviderClient()
        self.catalog = Catalog(secrets.path.parent, self.client.transport)

    def providers(self) -> list[Provider]:
        """The four built-ins (configured or not) followed by custom providers."""
        rows = {row["id"]: row for row in self.store.provider_rows()}
        result = []
        for provider_id, (name, url) in PRESETS.items():
            row = rows.pop(provider_id, None)
            provider = Provider.from_dict(row) if row else Provider(provider_id, name, provider_id, url)
            provider.configured = bool(row) and bool(self.secrets.get(provider_id))
            result.append(provider)
        for row in rows.values():
            provider = Provider.from_dict(row)
            provider.configured = True
            result.append(provider)
        return result

    def get(self, provider_id: str | None) -> Provider | None:
        return next((p for p in self.providers() if p.id == provider_id), None)

    def save(self, provider: Provider) -> None:
        self.store.save_provider_row(provider.to_dict())

    def configure(self, provider: Provider, key: str | None, base_url: str) -> Provider:
        """Store endpoint and credentials. ``key=None`` keeps the existing key."""
        url = validate_base_url(base_url)
        stored = self.get(provider.id)
        if (self.secrets.get(provider.id) and stored and url != stored.base_url
                and not (key or "").strip()):
            raise ProviderError(
                "invalid", "Enter the key again when changing the address, so it isn't sent elsewhere by mistake.")
        moved = stored is not None and url != stored.base_url
        provider.base_url = url
        if key is not None and key.strip():
            # A new address gets only the key just typed; extra keys stay with the old one.
            if moved:
                self.secrets.set(provider.id, key)
            else:
                self.secrets.replace_first(provider.id, key)
        if provider.kind != "custom" and not self.secrets.get(provider.id):
            raise ProviderError("invalid", "An API key is required.")
        self.save(provider)
        provider.configured = True
        return provider

    def add_custom(self, name: str, key: str, base_url: str, thinking_style: str = "none") -> Provider:
        name = " ".join(name.split())
        if not name or len(name) > 40:
            raise ProviderError("invalid", "Enter a provider name of up to 40 characters.")
        if any(p.name.lower() == name.lower() for p in self.providers()):
            raise ProviderError("invalid", f"A provider named “{name}” already exists.")
        if thinking_style not in THINKING_STYLES:
            raise ProviderError("invalid", f"Thinking style must be one of: {', '.join(THINKING_STYLES)}")
        provider = Provider(f"custom-{new_id()}", name, "custom", validate_base_url(base_url),
                            thinking_style=thinking_style)
        return self.configure(provider, key, provider.base_url)

    async def with_key(self, provider_id: str, operation, on_rotate=None):
        """Run ``operation(key)``, moving to another saved key when one hits a limit."""
        tried: set[str] = set()
        while True:
            key = self.secrets.get(provider_id)
            try:
                return await operation(key)
            except ProviderError as error:
                rest = KEY_ERRORS.get(error.kind)
                if rest is None:
                    raise
                tried.add(key)
                wait = error.retry_after if error.kind == "rate_limit" and error.retry_after else rest
                following = self.secrets.rotate(provider_id, key, wait)
                if following is None or following in tried:
                    raise
                if on_rotate:
                    on_rotate(key, following, error)

    async def refresh_models(self, provider: Provider, timeout: float = 30) -> list[ModelInfo]:
        """Fetch the model list, keeping manual entries and enabled choices."""
        models = await self.with_key(
            provider.id, lambda key: self.client.list_models(provider, key, timeout))
        if not models:
            raise ProviderError("invalid", "The provider returned no models. You can add a model ID by hand.")
        current = self.get(provider.id) or provider
        found = {m.id for m in models}
        models += [m for m in current.models if m.id in current.enabled and m.id not in found]
        for model in models:  # keep what was fetched when the model was selected
            old = current.model(model.id)
            if old and old is not model:
                model.thinking = old.thinking
                model.inputs = model.inputs if model.inputs is not None else old.inputs
                model.context_length = model.context_length or old.context_length
                model.max_output = model.max_output or old.max_output
        current.models = models
        self.save(current)
        provider.models = models
        return models

    async def fetch_model_config(self, provider_id: str, model_id: str) -> Thinking | None:
        """Look up a model's thinking levels and limits and remember them."""
        provider = self.get(provider_id)
        model = provider.model(model_id) if provider else None
        if model is None:
            return None
        live = None
        if provider.kind == "openrouter":  # its model list is detailed and current
            try:
                listed = await self.with_key(
                    provider_id, lambda key: self.client.list_models(provider, key, 15))
                live = next((m for m in listed if m.id == model_id), None)
            except ProviderError:
                pass
        entry = await self.catalog.lookup(provider.kind, model_id)
        # Re-read: settings may have changed while we were waiting.
        provider = self.get(provider_id)
        model = provider.model(model_id) if provider else None
        if model is None:
            return None
        if live:
            model.reasoning = live.reasoning
            model.supported_parameters = live.supported_parameters
            model.context_length = live.context_length or model.context_length
            model.max_output = live.max_output or model.max_output
        limit = (entry or {}).get("limit") or {}
        model.context_length = model.context_length or int(limit.get("context") or 0)
        model.max_output = model.max_output or int(limit.get("output") or 0)
        listed_inputs = ((entry or {}).get("modalities") or {}).get("input")
        inputs = (live.inputs if live else None) or input_kinds(listed_inputs)
        if inputs:
            model.inputs = inputs
        found = describe_thinking(provider, model, entry)
        if found is not None:
            model.thinking = found  # otherwise keep what an earlier fetch learned
        self.save(provider)
        return thinking_capability(provider, model)

    def add_manual_model(self, provider_id: str, model_id: str) -> None:
        provider = self.get(provider_id)
        model_id = model_id.strip()
        if not provider or not model_id or any(c.isspace() for c in model_id):
            raise ProviderError("invalid", "Enter a model ID without spaces.")
        if not provider.model(model_id):
            provider.models.append(ModelInfo(model_id))
        if model_id not in provider.enabled:
            provider.enabled.append(model_id)
        self.save(provider)
        self._adopt(provider_id, model_id)

    def set_enabled(self, provider_id: str, model_id: str, enabled: bool) -> None:
        provider = self.get(provider_id)
        if not provider:
            return
        chosen = set(provider.enabled)
        chosen.add(model_id) if enabled else chosen.discard(model_id)
        provider.enabled = [m.id for m in provider.models if m.id in chosen]
        self.save(provider)
        if enabled:
            self._adopt(provider_id, model_id)
        else:
            self._forget_selection(provider_id, model_id)

    def _adopt(self, provider_id: str, model_id: str) -> None:
        """The first model enabled becomes the current one, so chat works at once."""
        settings = self.store.load_settings()
        if not self._usable(settings.default_model) and not self._usable(settings.last_model):
            settings.last_model = [provider_id, model_id]
            self.store.save_settings(settings)

    def delete(self, provider_id: str) -> None:
        self.store.delete_provider_row(provider_id)
        self.secrets.delete(provider_id)
        self._forget_selection(provider_id)

    def _forget_selection(self, provider_id: str, model_id: str | None = None) -> None:
        """Never leave a default pointing at a removed provider or disabled model."""
        settings = self.store.load_settings()
        for name in ("default_model", "last_model"):
            value = getattr(settings, name)
            if value and value[0] == provider_id and model_id in (None, value[1]):
                setattr(settings, name, None)
        self.store.save_settings(settings)

    def enabled_models(self) -> list[tuple[Provider, list[ModelInfo]]]:
        groups = []
        for provider in self.providers():
            models = [m for m in provider.models if m.id in provider.enabled]
            if provider.configured and models:
                groups.append((provider, models))
        return groups

    def _usable(self, pair) -> tuple[Provider, ModelInfo] | None:
        if not pair or not pair[0]:
            return None
        provider = self.get(pair[0])
        if not provider or not provider.configured or pair[1] not in provider.enabled:
            return None
        model = provider.model(pair[1])
        return (provider, model) if model else None

    def resolve(self, session: Session | None) -> tuple[Provider, ModelInfo]:
        """Session override, then global default, then the last model used."""
        if session and session.provider_id:
            found = self._usable((session.provider_id, session.model_id))
            if found:
                return found
            raise ModelUnavailable(
                f"The model “{session.model_id}” chosen for this chat is no longer available. Pick another.")
        settings = self.store.load_settings()
        found = self._usable(settings.default_model) or self._usable(settings.last_model)
        if found:
            return found
        if self.enabled_models():
            raise ModelUnavailable("Select a model to continue.")
        raise ModelUnavailable(
            "No model is set up yet. Open the menu → Settings → API Providers, add a key and enable a model.")
