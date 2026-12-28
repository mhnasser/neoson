"""Composition root para perfis vinculados; chaves nunca entram no contexto público."""

from uuid import UUID

from neoson_core.engine import LLMProvider, LLMRequest, LLMResponse
from neoson_core.engine.integrations import IntegrationError
from neoson_core.infrastructure.config import ServerSettings
from neoson_core.providers.openai_provider import OpenAIProvider
from neoson_core.routing.lab_plan import digest
from neoson_core.routing.policy_config import ModelBinding
from neoson_core.routing.policy_registry import PolicyRegistry
from neoson_core.tools.oauth_store import LocalTokenStore


def write_binding(settings: ServerSettings) -> str:
    if settings.personal_write_provider == "outlook_mcp":
        return digest(outlook_binding(settings))
    if settings.personal_write_provider != "microsoft":
        return settings.personal_write_provider
    try:
        tokens = LocalTokenStore(settings.microsoft_write_token_path).load()
        UUID(tokens.binding)
        return tokens.binding
    except (IntegrationError, ValueError, TypeError):
        return "unavailable"


def outlook_binding(settings: ServerSettings) -> dict[str, object]:
    return {
        "command": settings.outlook_mcp_command,
        "account": settings.outlook_mcp_account_id,
        "config_dir": str(settings.outlook_mcp_config_dir.resolve())
        if settings.outlook_mcp_config_dir
        else None,
        "version": settings.outlook_mcp_version,
        "interface": "outlook-mcp-v1",
        "timeout": 20,
        "max_bytes": 1048576,
    }


def binding_for(settings: ServerSettings) -> ModelBinding:
    if settings.llm_provider != "openai" or not settings.llm_model:
        raise ValueError("Roteamento exige modelo e provedor explícitos.")
    return ModelBinding(
        profile=settings.primary_model_profile,
        model=settings.llm_model,
        reasoning_effort=settings.llm_reasoning_effort,
    )


def runtime_hash(settings: ServerSettings) -> str:
    return digest(runtime_parts(settings))


def runtime_parts(settings: ServerSettings) -> dict[str, object]:
    """O que entra no `runtime_hash`; a chave de cada parte nomeia a mudança."""
    return {
        "binding": binding_for(settings).model_dump(mode="json"),
        "prices": {m: p.model_dump() for m, p in settings.llm_prices.items()},
        "steps": settings.max_agent_steps,
        "timeout": settings.run_timeout_seconds,
        "approval": settings.approval_mode,
        "history": settings.history_max_messages,
        "timezone": settings.timezone,
        "tools_version": "gateway-tools-v5",
        **(
            {
                "media": {
                    "version": "media-stickers-v2",  # v2: photo_look no WhatsApp
                    "provider": settings.media_provider,
                }
            }
            if settings.media_enabled
            else {}
        ),
        "personal_provider": settings.personal_provider,
        "microsoft_client": settings.microsoft_client_id,
        "microsoft_tenant": settings.microsoft_tenant,
        "personal_write_provider": settings.personal_write_provider,
        "personal_write_binding": write_binding(settings),
        "personal_sandbox": str(settings.personal_sandbox_db_path.resolve())
        if settings.personal_write_provider == "fake"
        else None,
        "runtime_version": "session-routing-v1",
        **(
            {"outlook_mcp": outlook_binding(settings)}
            if "outlook_mcp"
            in (settings.personal_provider, settings.personal_write_provider)
            else {}
        ),
        # Opcionais só entram ligados: o hash das instalações sem eles não muda.
        **(
            {"mcp_servers": digest(settings.mcp_servers_file.read_text("utf-8"))}
            if settings.mcp_servers_file is not None
            else {}
        ),
        **(
            {"memory_graph": "graph-search-v1"} if settings.memory_graph_enabled else {}
        ),
        **(
            {
                "web_fetch": {
                    "version": "web-fetch-v1",
                    "domains": sorted(settings.web_fetch_allowed_domains),
                }
            }
            if settings.web_fetch_enabled
            else {}
        ),
        **(
            {"voice_reply": "voice-reply-v1"}
            if settings.voice_provider != "disabled"
            else {}
        ),
        **(
            {"weather": "weather-forecast-v1"}
            if settings.weather_latitude is not None
            else {}
        ),
        **(
            {
                "camera_look": {
                    "version": "camera-look-v3",  # v3: camera_photo no WhatsApp
                    "model": settings.camera_look_model or settings.llm_model,
                }
            }
            if settings.camera_look_enabled
            else {}
        ),
        **(
            {
                "delegation": {
                    "attempts": settings.max_subagents,
                    "timeout": settings.delegation_timeout_seconds,
                    "tokens": settings.delegation_max_tokens,
                    "output_tokens": settings.delegation_max_output_tokens,
                }
            }
            if settings.delegation_enabled
            else {}
        ),
    }


class BoundProvider:
    def __init__(self, settings: ServerSettings, registry: PolicyRegistry) -> None:
        if settings.openai_api_key is None:
            raise ValueError("Credencial do provedor ausente.")
        self.settings, self.registry = settings, registry
        self.providers: dict[str, LLMProvider] = {}

    async def complete(self, request: LLMRequest) -> LLMResponse:
        binding = self.registry.resolve(request.model_profile)
        provider = self.providers.get(request.model_profile)
        if provider is None:
            assert self.settings.openai_api_key is not None
            provider = OpenAIProvider.from_api_key(
                api_key=self.settings.openai_api_key.get_secret_value(),
                models={request.model_profile: binding.model},
                timeout_seconds=self.settings.run_timeout_seconds,
                reasoning_effort=binding.reasoning_effort,
            )
            self.providers[request.model_profile] = provider
        return await provider.complete(request)
