"""Hermes model-provider plugin: GitHub Copilot through the GitHub Copilot OpenAI bridge.

Selecting provider `copilot-bridge` (config `model.provider: copilot-bridge`, `--provider copilot-bridge`
or `/model`) runs the bridge (https://github.com/paq85/github-copilot-openai-bridge) in the
background. The plugin downloads and installs the pinned bridge release as soon as Hermes loads it;
the bridge starts on first use and exits by itself when idle.
"""

import importlib.util
from decimal import Decimal, InvalidOperation
from pathlib import Path

from providers import register_provider
from providers.base import ProviderProfile

# Load the sibling module by path so this works however Hermes imports the plugin package.
_spec = importlib.util.spec_from_file_location("copilot_bridge_process", Path(__file__).with_name("bridge_process.py"))
_bp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bp)

# `manual:` makes Hermes treat the entry as explicit configuration (see seed_pool_credentials).
POOL_SOURCE = "manual:copilot-bridge-plugin"
POOL_SOURCES = (POOL_SOURCE, "copilot-bridge-plugin")  # 1.0.1 seeded the second one
_FALLBACK_BASE = ("auto", "fusion", "fusion-high", "claude-sonnet-5.5", "claude-opus-5.5", "claude-haiku-5.5", "gpt-6.1-sol", "gpt-6-luna")
# Models with a long-context tier. Hermes shows its "Large context" switch only when the provider
# also lists `<model>-900k`, and it serves this list whenever its cached live catalog is
# invalidated (e.g. credential files changed) until the next refresh: without the siblings the
# switch would vanish.
_FALLBACK_LONG = ("fusion", "claude-sonnet-5.5", "claude-opus-5.5", "claude-haiku-5.5", "gpt-6-luna")
FALLBACK_MODELS = _FALLBACK_BASE + tuple(f"{m}-900k" for m in _FALLBACK_LONG)

USD_PER_AIU = Decimal("0.01")


def _aiu_cost(usage):
    """Return the billed AIU cost for one response, or None when unavailable."""
    raw = getattr(usage, "raw_usage", None)
    units = raw.get("ai_units") if isinstance(raw, dict) else None
    if units is None:
        return None
    try:
        amount = Decimal(str(units)) * USD_PER_AIU
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not amount.is_finite() or amount < 0:
        return None
    from agent.usage_pricing import CostResult, format_cost_label
    return CostResult(
        amount_usd=amount, status="actual", source="provider_cost_api", label=format_cost_label(amount),
        pricing_version="copilot-aiu", notes=(f"{units} AIU billed by Copilot (1 AIU = $0.01)",),
    )


def _fetch_pricing(*, force_refresh=False):
    """Per-model prices for Hermes' model picker ({id: {prompt, completion, ...}}, USD per token)."""
    from hermes_cli import models_pricing as mp
    key = "copilot-bridge:" + _bp.base_url()
    if not force_refresh:
        cached = mp._cached_catalog(key)
        if cached is not None:
            return cached
    try:
        _bp.ensure_running()
    except Exception:
        return {}
    prices = _bp.list_pricing()
    if prices is None:
        return {}
    mp._remember_provider_cache_key("copilot-bridge", key)
    return mp._cache_catalog(key, prices, ttl_seconds=3600)


def _register_pricing():
    """Hermes has no plugin hook for picker prices yet: add this provider to its price table."""
    try:
        from hermes_cli import models_pricing as mp
        mp._PRICING_FETCHERS["copilot-bridge"] = _fetch_pricing
    except Exception:
        pass  # a Hermes without that table simply shows no prices


class CopilotBridgeProfile(ProviderProfile):
    """Starts the bridge lazily: only when the provider is actually used or listed."""

    def create_client(self, **client_kwargs):
        _bp.ensure_running()
        return None  # use the standard OpenAI client against the bridge

    def ensure_image_bridge(self, endpoint: str, *, api_key: str) -> None:
        """Prepare the registered loopback endpoint for the image companion."""
        from hermes_constants import get_process_hermes_home, get_routing_process_hermes_home, hermes_home_key

        if not (hermes_home_key() == hermes_home_key(get_process_hermes_home())
                == hermes_home_key(get_routing_process_hermes_home())):
            raise ValueError("image bootstrap requires this profile's own Hermes process")
        if endpoint != _IMAGE_ENDPOINT.rstrip("/"):
            raise ValueError("image endpoint differs from the registered bridge endpoint")
        _bp.ensure_image_bridge(endpoint, api_key=api_key, managed_port=_IMAGE_MANAGED_PORT)

    def fetch_models(self, *, api_key=None, base_url=None, timeout=8.0):
        try:
            _bp.ensure_running()
        except Exception:
            return None
        return _bp.list_models(timeout) or None

    def build_extra_body(self, *, session_id=None, **context):
        """Tell the bridge which Hermes conversation a request belongs to.

        The bridge then continues that conversation's own Copilot session (look-alike conversations
        never share one) and can say exactly why a session could not be continued.
        """
        return {"session_key": f"hermes:{session_id}"} if session_id else {}

    def get_usage_cost(self, model, usage):
        """Price a request from the AI units the bridge reports (1 AIU = US$0.01)."""
        return _aiu_cost(usage)

    def resolve_api_key_secret(self):
        # The local bridge needs no real credential (Copilot auth is the Copilot CLI's login), so the
        # plugin supplies the key itself: nothing to configure after install. It is the same value
        # the plugin-started bridge requires (COPILOT_BRIDGE_API_KEY overrides both sides).
        return _bp.api_key(), "copilot-bridge plugin"

    def seed_pool_credentials(self, *, suppressed_sources=frozenset(), explicitly_configured=False):
        # Hermes' model pickers only list providers with a credential: /model accepts any pool
        # entry, but the desktop pickers (Settings, chat composer) only "explicitly configured"
        # ones, which for a pool entry means a `manual:` source. resolve_api_key_secret() is only
        # used at request time. Installing and enabling this plugin is the user's explicit choice,
        # so the plugin seeds its own key as a manual entry and the provider is listed right after
        # install. Overriding this also replaces Hermes' generic env seeding; api_key() already
        # honours COPILOT_BRIDGE_API_KEY.
        if suppressed_sources & set(POOL_SOURCES):  # `hermes auth remove copilot-bridge ...`
            return []
        return [{"source": POOL_SOURCE, "access_token": _bp.api_key(), "base_url": _bp.base_url(),
                 "label": "copilot-bridge plugin (local bridge)"}]

    def remove_credential_source(self, source):
        # Hermes doesn't suppress a removed `manual:` entry, so without this the seeding above
        # would bring it back on the next load.
        if source in POOL_SOURCES:
            return POOL_SOURCES, ("Set COPILOT_BRIDGE_API_KEY, or reinstall the plugin, to list GitHub Copilot (bridge) again.",)
        return None


_IMAGE_ENDPOINT, _IMAGE_MANAGED_PORT = _bp.configured_endpoint()
register_provider(
    CopilotBridgeProfile(
        name="copilot-bridge",
        display_name="GitHub Copilot (bridge)",
        description="GitHub Copilot via the local GitHub Copilot OpenAI bridge: session continuation, prompt cache, Fusion, reasoning",
        env_vars=("COPILOT_BRIDGE_API_KEY", "COPILOT_BRIDGE_BASE_URL"),
        base_url=_IMAGE_ENDPOINT,
        auth_type="api_key",
        default_aux_model="claude-haiku-5.5",
        fallback_models=FALLBACK_MODELS,
        supports_vision=True,
    )
)

_register_pricing()

# A (re)started gateway replaces a stale, detached bridge left over from before the restart.
_bp.restart_with_gateway()

# Get the bridge ready right away (download + npm ci), so the first message doesn't wait for it.
_bp.prepare_in_background()
