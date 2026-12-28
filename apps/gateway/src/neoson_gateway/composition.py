"""Montagem do motor a partir da configuração (composition root do gateway)."""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from neoson_core.engine import (
    AgentLoop,
    Budget,
    CuratedMemory,
    EchoEngine,
    Engine,
    LLMProvider,
    PolicyEngine,
)
from neoson_core.engine.actions import ActionService, action_context
from neoson_core.engine.circuit import CircuitBreakerProvider
from neoson_core.engine.compute import ComputeQueue
from neoson_core.engine.delegation import DelegationLimits
from neoson_core.engine.episodes import EpisodeClock
from neoson_core.engine.game_clock import GameClock
from neoson_core.engine.integrations import (
    CalendarReader,
    CalendarWriter,
    EmailReader,
    IntegrationError,
    MailWriter,
)
from neoson_core.engine.notifications import NotificationStore, Quiet
from neoson_core.engine.signals import SignalClock
from neoson_core.engine.sleep import SleepCycle
from neoson_core.engine.task_clock import TaskClock
from neoson_core.engine.voice import (
    FallbackTranscriber,
    Synthesizer,
    Transcriber,
    VoiceLimits,
    VoicePipeline,
)
from neoson_core.infrastructure.actions import SqliteActionStore
from neoson_core.infrastructure.config import ConfigError, ServerSettings
from neoson_core.infrastructure.config_changes import record_config_change
from neoson_core.infrastructure.signals import SqliteCalendarWrites, SystemHealth
from neoson_core.infrastructure.speech_usage import SqliteSpeechUsage
from neoson_core.media.assets import MediaAssetStore
from neoson_core.media.cutout import BiRefNetCutout
from neoson_core.media.generation import ImageProvider
from neoson_core.media.studio import StudioDraftStore
from neoson_core.memory.autonomy import SqliteAutonomy
from neoson_core.memory.background_budget import SqliteBackgroundBudget
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.memory.document_jobs import DocumentExtractor
from neoson_core.memory.document_search import SqliteDocumentSearch
from neoson_core.memory.documents import DocumentLimits, DocumentStore
from neoson_core.memory.episodes import SqliteEpisodeStore
from neoson_core.memory.functions import SqliteFunctionRequests
from neoson_core.memory.game import SqliteGameStore
from neoson_core.memory.goals import SqliteGoalStore
from neoson_core.memory.graph_backend import graph_store
from neoson_core.memory.notes import SqliteNoteStore
from neoson_core.memory.notifications import SqliteNotificationStore
from neoson_core.memory.profile import SqliteOwnerProfile
from neoson_core.memory.search import SqliteHistorySearch
from neoson_core.memory.self_review import SqliteSelfReview
from neoson_core.memory.session_store import SqliteConversationStore
from neoson_core.memory.sleep import SqliteSleepSteps
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_core.providers.fake_speech import FakeSpeech
from neoson_core.providers.openai_images import OpenAIImageProvider, OpenAIStickerVision
from neoson_core.providers.openai_provider import OpenAIProvider
from neoson_core.providers.openai_speech import OpenAISpeech
from neoson_core.providers.piper_speech import PiperError, PiperSpeech
from neoson_core.providers.speech_effects import EffectSynthesizer
from neoson_core.providers.whisper_speech import WhisperError, WhisperSpeech
from neoson_core.routing.lab_plan import digest
from neoson_core.routing.policy_registry import PolicyRegistry
from neoson_core.routing.session_router import SessionRouter
from neoson_core.skills.registry import SqliteSkillRegistry
from neoson_core.telemetry.pricing import Price, price_for
from neoson_core.tools.browser import BrowserFill, BrowserRead, BrowserSubmit
from neoson_core.tools.built import BUILT_TOOLS
from neoson_core.tools.coding import CodeCheck
from neoson_core.tools.conversation import EndConversation, ScreenView, VoiceReply
from neoson_core.tools.decisions import DecisionRecord, InitiativeFeedback
from neoson_core.tools.documents import DocumentSave
from neoson_core.tools.functions import FunctionList, FunctionRequest
from neoson_core.tools.game import (
    GameCorrect,
    GameLog,
    GameReport,
    GameSetup,
    GameSpend,
)
from neoson_core.tools.goals import GoalCreate, GoalList, GoalUpdate
from neoson_core.tools.mail_triage import EmailFlag, EmailMove, EmailReplyDraft
from neoson_core.tools.media import StickerBatch, StickerCreate
from neoson_core.tools.media_studio import PhotoStudio
from neoson_core.tools.memory_facts import MemoryForget, MemorySave
from neoson_core.tools.memory_search import MemorySearch
from neoson_core.tools.microsoft_oauth import MicrosoftOAuth
from neoson_core.tools.microsoft_read import MicrosoftPersonalReader
from neoson_core.tools.microsoft_write import MicrosoftPersonalWriter
from neoson_core.tools.notes import (
    NoteCategoryCreate,
    NoteDelete,
    NoteSave,
    NoteSearch,
    NoteUpdate,
)
from neoson_core.tools.oauth_store import LocalTokenStore
from neoson_core.tools.owner_profile import ProfileForget, ProfileSave
from neoson_core.tools.personal_fake import DisabledPersonalReader, FakePersonalReader
from neoson_core.tools.personal_read import CalendarList, EmailList
from neoson_core.tools.personal_sandbox import (
    DisabledPersonalWriter,
    SqlitePersonalSandbox,
)
from neoson_core.tools.personal_write import (
    CalendarCreate,
    CalendarDelete,
    CalendarUpdate,
    EmailDraft,
)
from neoson_core.tools.registry import Tool, ToolRegistry
from neoson_core.tools.sandbox import (
    FileRead,
    FileWrite,
    PythonRun,
    ShellRun,
    SocketSandbox,
    unix_socket,
)
from neoson_core.tools.tasks import TaskCancel, TaskCreate, TaskList, TaskUpdate
from neoson_core.tools.weather import WeatherForecast

if TYPE_CHECKING:
    from neoson_core.tools.outlook_mcp import OutlookMCP
from neoson_core.tools.web_fetch import WebFetch, WebFetcher
from neoson_core.tools.web_search import WebSearch
from neoson_gateway.camera import CameraLook, CameraPhoto, PhotoLook
from neoson_gateway.memory import MemoryBackends
from neoson_gateway.persona import system_prompt
from neoson_gateway.queries import QueryConfig
from neoson_gateway.routing_runtime import (
    BoundProvider,
    binding_for,
    runtime_hash,
    runtime_parts,
    write_binding,
)
from neoson_gateway.sleep import GatewaySleepSources

# Ferramentas que o gateway registra; as skills só podem declarar estas.
TOOL_NAMES = (
    EndConversation.name,
    CalendarList.name,
    EmailList.name,
    CalendarCreate.name,
    CalendarUpdate.name,
    CalendarDelete.name,
    EmailDraft.name,
    EmailReplyDraft.name,
    EmailFlag.name,
    EmailMove.name,
    MemorySearch.name,
    MemorySave.name,
    MemoryForget.name,
    ProfileSave.name,
    ProfileForget.name,
    TaskCreate.name,
    TaskList.name,
    TaskUpdate.name,
    TaskCancel.name,
    GoalCreate.name,
    GoalUpdate.name,
    GoalList.name,
    NoteSave.name,
    NoteUpdate.name,
    NoteDelete.name,
    NoteSearch.name,
    NoteCategoryCreate.name,
    DecisionRecord.name,
    InitiativeFeedback.name,
    FunctionRequest.name,
    FunctionList.name,
    GameLog.name,
    GameSpend.name,
    GameCorrect.name,
    GameReport.name,
    GameSetup.name,
)
# Registradas só quando ligadas; skills podem declará-las mesmo assim.
OPTIONAL_TOOL_NAMES = (
    WebFetch.name,
    WebSearch.name,
    WeatherForecast.name,
    CameraLook.name,
    CameraPhoto.name,
    PhotoLook.name,
    ScreenView.name,
    VoiceReply.name,
    StickerCreate.name,
    StickerBatch.name,
    DocumentSave.name,
    ShellRun.name,
    PythonRun.name,
    FileRead.name,
    FileWrite.name,
    BrowserRead.name,
    BrowserFill.name,
    BrowserSubmit.name,
    CodeCheck.name,
    PhotoStudio.name,
)
SKILL_TOOL_NAMES = TOOL_NAMES + OPTIONAL_TOOL_NAMES


def build_engine(
    settings: ServerSettings, *, background: bool = False, with_tools: bool = True
) -> Engine:
    """`background`: engine das tarefas, com teto de tokens e breaker próprios.

    `with_tools=False`: só conversa, para pedidos que levam os dados no texto (ciclo de
    sono), sem nada que conteúdo de fora possa acionar.
    """
    if settings.llm_provider == "echo":
        return EchoEngine()
    if settings.openai_api_key is None:
        raise ConfigError(
            "OPENAI_API_KEY é obrigatória com NEOSON_LLM_PROVIDER=openai."
        )
    if not settings.llm_model:
        raise ConfigError(
            "NEOSON_LLM_MODEL é obrigatório com NEOSON_LLM_PROVIDER=openai."
        )
    binding = binding_for(settings)
    registry = PolicyRegistry(settings.db_path)
    provider: LLMProvider = BoundProvider(settings, registry)
    if settings.llm_circuit_failures:
        provider = CircuitBreakerProvider(
            provider,
            failures=settings.llm_circuit_failures,
            reset_seconds=settings.llm_circuit_reset_seconds,
        )
    zone = ZoneInfo(settings.timezone)
    memory = SqliteCuratedMemory(settings.db_path)

    def clock() -> datetime:
        return datetime.now(zone)

    return AgentLoop(
        provider=provider,
        router=SessionRouter(registry, binding, runtime_hash(settings)),
        budget=Budget(
            max_steps=settings.max_agent_steps,
            timeout_seconds=settings.run_timeout_seconds,
            max_tokens=settings.background_max_tokens if background else None,
        ),
        tools=build_tools(settings, memory, clock) if with_tools else None,
        policy=PolicyEngine(settings.approval_mode),
        clock=clock,
        store=SqliteConversationStore(settings.db_path),
        history_max_messages=settings.history_max_messages,
        memory=memory,
        memory_max_facts=settings.memory_max_facts,
        profile=SqliteOwnerProfile(settings.db_path),
        skills=SqliteSkillRegistry(settings.db_path),
        system_prompt=system_prompt(),
        episodes=SqliteEpisodeStore(settings.db_path),
        approval_runtime=runtime_hash(settings),
        delegation_limits=delegation_limits(settings),
        autonomy=SqliteAutonomy(settings.db_path),
    )


def record_config(settings: ServerSettings) -> list[str] | None:
    """Na subida: registra quais partes da configuração mudaram, sem os valores."""
    if settings.llm_provider == "echo":
        return None
    parts = runtime_parts(settings)
    return record_config_change(
        settings.db_path,
        digest(parts),
        {key: digest(value) for key, value in parts.items()},
    )


def delegation_limits(settings: ServerSettings) -> DelegationLimits | None:
    """Delegação só com opt-in explícito; skills não podem declará-la."""
    if not settings.delegation_enabled:
        return None
    if settings.max_subagents < 1:
        raise ConfigError(
            "NEOSON_MAX_SUBAGENTS deve ser >= 1 com NEOSON_DELEGATION_ENABLED=true."
        )
    if settings.delegation_max_output_tokens >= settings.delegation_max_tokens:
        raise ConfigError(
            "NEOSON_DELEGATION_MAX_OUTPUT_TOKENS deve ser menor que "
            "NEOSON_DELEGATION_MAX_TOKENS."
        )
    return DelegationLimits(
        max_attempts=settings.max_subagents,
        max_tokens=settings.delegation_max_tokens,
        max_output_tokens=settings.delegation_max_output_tokens,
        timeout_seconds=settings.delegation_timeout_seconds,
    )


def build_actions(settings: ServerSettings) -> ActionService | None:
    if settings.llm_provider == "echo":
        return None
    zone = ZoneInfo(settings.timezone)
    tools = build_tools(
        settings, SqliteCuratedMemory(settings.db_path), lambda: datetime.now(zone)
    )
    policy = PolicyEngine(settings.approval_mode)
    return ActionService(
        SqliteActionStore(settings.db_path),
        tools,
        policy,
        action_context(runtime_hash(settings), policy, tools),
        settings.run_timeout_seconds,
        SqliteSkillRegistry(settings.db_path),
    )


def build_compute(settings: ServerSettings) -> ComputeQueue | None:
    if not settings.compute_enabled:
        return None
    if (
        settings.compute_api_token is None
        or not settings.compute_api_token.get_secret_value()
    ):
        raise ConfigError(
            "NEOSON_COMPUTE_API_TOKEN é obrigatório com processamento remoto."
        )
    if settings.compute_api_token == settings.api_token:
        raise ConfigError(
            "NEOSON_COMPUTE_API_TOKEN deve ser diferente de NEOSON_API_TOKEN."
        )
    return DocumentExtractor(document_store(settings))


def document_store(settings: ServerSettings) -> DocumentStore:
    return DocumentStore(
        settings.db_path,
        settings.documents_path,
        settings.vault_path,
        DocumentLimits(
            max_bytes=settings.document_max_bytes,
            max_chars=settings.document_max_chars,
            chunk_chars=settings.document_chunk_chars,
            pdf_max_bytes=settings.document_pdf_max_bytes,
            image_max_bytes=settings.document_image_max_bytes,
            max_pages=settings.document_max_pages,
            max_pixels=settings.document_max_pixels,
            extract_timeout_seconds=settings.document_extract_timeout_seconds,
            ocr_timeout_seconds=settings.document_ocr_timeout_seconds,
            ocr_min_confidence=settings.document_ocr_min_confidence,
            tesseract_command=tuple(settings.document_tesseract_command),
        ),
    )


def build_clock(
    settings: ServerSettings, notifications: SqliteNotificationStore
) -> TaskClock | None:
    if not settings.clock_enabled:
        return None
    zone = ZoneInfo(settings.timezone)
    agents = settings.llm_provider == "openai"
    return TaskClock(
        SqliteTaskStore(settings.db_path),
        notifications,
        lambda: datetime.now(zone),
        lease_seconds=settings.run_timeout_seconds + 30,
        engine=build_engine(settings, background=True) if agents else None,
        budget=_background_budget(settings) if agents else None,
    )


def _prices(settings: ServerSettings) -> dict[str, Price]:
    return {
        m: Price(p.input, p.output, p.cached_input)
        for m, p in settings.llm_prices.items()
    }


def _background_budget(settings: ServerSettings) -> SqliteBackgroundBudget:
    price = price_for(settings.llm_model, _prices(settings))
    worst = (
        None
        if price is None
        else settings.background_max_tokens
        * max(price.input, price.output, price.cached_input or 0)
        / 1e6
    )
    return SqliteBackgroundBudget(
        settings.db_path,
        ZoneInfo(settings.timezone),
        settings.background_monthly_usd,
        worst,
    )


def build_sleep_cycle(
    settings: ServerSettings,
    notifications: NotificationStore,
    episodes: EpisodeClock | None,
) -> SleepCycle | None:
    """Ciclo de sono de madrugada; só com modelo de verdade (sem preço, não roda)."""
    if not settings.clock_enabled or settings.llm_provider != "openai":
        return None
    zone = ZoneInfo(settings.timezone)

    def clock() -> datetime:
        return datetime.now(zone)

    personal = settings.personal_provider != "disabled"
    calendar, email = personal_readers(settings, clock) if personal else (None, None)
    latitude, longitude = settings.weather_latitude, settings.weather_longitude
    budget = _background_budget(settings)
    return SleepCycle(
        SqliteSleepSteps(settings.db_path),
        GatewaySleepSources(
            settings.db_path,
            zone,
            SqliteCuratedMemory(settings.db_path),
            calendar=calendar,
            email=email,
            weather=WeatherForecast(
                latitude, longitude, settings.timezone, settings.weather_place
            )
            if latitude is not None and longitude is not None
            else None,
        ),
        build_engine(settings, background=True, with_tools=False),
        notifications,
        clock,
        budget,
        worst_usd=budget.worst_usd or 0.0,
        episodes=episodes,
        review=SqliteSelfReview(settings.db_path, zone),
    )


def build_memory_review(settings: ServerSettings) -> MemoryBackends | None:
    """Revisão da memória pelo painel; só com o motor que grava (o eco não grava)."""
    if settings.llm_provider == "echo":
        return None
    return MemoryBackends(
        SqliteCuratedMemory(settings.db_path),
        SqliteOwnerProfile(settings.db_path),
        graph_store(settings) if settings.memory_graph_enabled else None,
    )


def build_episode_clock(settings: ServerSettings) -> EpisodeClock | None:
    """Resume o que sai da janela do histórico; só com modelo de verdade e preço."""
    if not settings.clock_enabled or settings.llm_provider != "openai":
        return None
    zone = ZoneInfo(settings.timezone)
    return EpisodeClock(
        SqliteEpisodeStore(settings.db_path, _prices(settings), settings.llm_model),
        build_provider(settings),
        lambda: datetime.now(zone),
        _background_budget(settings),
        window=settings.history_max_messages,
        profile=settings.primary_model_profile,
    )


def build_game_clock(
    settings: ServerSettings, notifications: NotificationStore
) -> GameClock | None:
    if not settings.clock_enabled:
        return None
    zone = ZoneInfo(settings.timezone)
    return GameClock(
        SqliteGameStore(settings.db_path),
        notifications,
        lambda: datetime.now(zone),
        Quiet(settings.notify_quiet_start, settings.notify_quiet_end),
        settings.game_close_at,
        settings.game_interest_pct,
    )


def build_signal_clock(
    settings: ServerSettings, notifications: NotificationStore
) -> SignalClock | None:
    if not settings.clock_enabled:
        return None
    zone = ZoneInfo(settings.timezone)

    def clock() -> datetime:
        return datetime.now(zone)

    agenda = (
        settings.agenda_lead_minutes > 0 and settings.personal_provider != "disabled"
    )
    return SignalClock(
        notifications,
        clock,
        calendar=personal_readers(settings, clock)[0] if agenda else None,
        lead=timedelta(minutes=settings.agenda_lead_minutes),
        writes=SqliteCalendarWrites(settings.db_path),
        health=SystemHealth(settings.db_path, settings.backup_path),
    )


def build_notifications(settings: ServerSettings) -> SqliteNotificationStore:
    return SqliteNotificationStore(
        settings.db_path,
        ZoneInfo(settings.timezone),
        Quiet(settings.notify_quiet_start, settings.notify_quiet_end),
        settings.notify_daily_limit,
    )


def build_queries(settings: ServerSettings) -> QueryConfig | None:
    """Consultas só com o motor que grava conversas (o eco não usa banco)."""
    if settings.llm_provider == "echo":
        return None
    return QueryConfig(settings.db_path, ZoneInfo(settings.timezone))


def build_voice(settings: ServerSettings, engine: Engine) -> VoicePipeline | None:
    if settings.voice_provider == "disabled":
        return None
    limits = VoiceLimits(
        max_bytes=settings.voice_max_bytes,
        max_seconds=settings.voice_max_seconds,
        timeout_seconds=settings.voice_timeout_seconds,
        max_concurrency=settings.voice_max_concurrency,
        max_output_seconds=settings.voice_max_output_seconds,
    )
    if settings.voice_provider == "fake":
        if settings.llm_provider != "echo" or settings.env == "production":
            raise ConfigError(
                "Voz fake exige NEOSON_LLM_PROVIDER=echo fora de produção."
            )
    transcriber = build_transcriber(settings)
    synthesizer = build_synthesizer(settings)
    recorder = (
        SqliteSpeechUsage(
            settings.db_path,
            settings.voice_stt_price_per_minute_usd,
            settings.voice_tts_price_per_million_chars_usd,
        )
        if settings.llm_provider != "echo"
        else None
    )
    return VoicePipeline(
        engine,
        transcriber,
        synthesizer,
        limits,
        simulated=settings.voice_provider == "fake",
        max_speech_chars=settings.voice_max_speech_chars,
        stt_provider=_stt_provider(settings),
        tts_provider=_tts_provider(settings),
        record_usage=recorder,
    )


NOTE_LIMITS = VoiceLimits(
    max_bytes=44 + 180 * 32000,
    max_seconds=180,
    timeout_seconds=120,
    max_concurrency=1,
    max_output_seconds=180,
)


def build_voice_notes(voice: VoicePipeline, *, channel: str = "http") -> VoicePipeline:
    """Notas de voz: mesmos adaptadores do robô, mas limites e vaga próprios."""
    return VoicePipeline(
        voice.engine,
        voice.transcriber,
        voice.synthesizer,
        NOTE_LIMITS,
        simulated=voice.simulated,
        max_speech_chars=1500,
        stt_provider=voice.stt_provider,
        tts_provider=voice.tts_provider,
        record_usage=voice.record_usage,
        channel=channel,
        long_speech=True,
    )


def _stt_provider(settings: ServerSettings) -> str:
    if settings.voice_stt_provider == "same":
        return settings.voice_provider
    return settings.voice_stt_provider


def _tts_provider(settings: ServerSettings) -> str:
    if settings.voice_tts_provider == "same":
        return settings.voice_provider
    return settings.voice_tts_provider


def _pitch_factor(settings: ServerSettings) -> float:
    if settings.voice_effect == "squirrel_robot":
        return settings.voice_pitch_factor
    return 1.0


def _openai_speech(settings: ServerSettings) -> OpenAISpeech:
    if settings.openai_api_key is None:
        raise ConfigError("OPENAI_API_KEY é obrigatória para fala OpenAI.")
    return OpenAISpeech.from_api_key(
        settings.openai_api_key.get_secret_value(),
        timeout_seconds=settings.voice_timeout_seconds,
        stt_model=settings.voice_stt_model,
        tts_model=settings.voice_tts_model,
        voice=settings.voice_tts_voice,
        language=settings.voice_language,
        max_speech_chars=settings.voice_max_speech_chars,
        speed=1 / _pitch_factor(settings),
    )


def build_transcriber(settings: ServerSettings) -> Transcriber:
    provider = _stt_provider(settings)
    if provider == "fake":
        return FakeSpeech()
    if provider == "openai":
        return _openai_speech(settings)
    try:
        local = WhisperSpeech(
            settings.whisper_model,
            python=str(settings.whisper_python or "python3"),
            language=settings.voice_language,
            timeout_seconds=settings.voice_timeout_seconds,
        )
    except WhisperError:
        raise ConfigError("NEOSON_WHISPER_MODEL inválido.") from None
    if not settings.voice_stt_fallback_openai:
        return local
    # shortcut: o custo registra só o fornecedor configurado (whisper), também nas
    # transcrições da reserva; registrar o fornecedor por chamada se a reserva pesar.
    return FallbackTranscriber(local, _openai_speech(settings))


def build_synthesizer(settings: ServerSettings) -> Synthesizer:
    provider, factor = _tts_provider(settings), _pitch_factor(settings)
    synthesizer: Synthesizer
    if provider == "piper":
        if settings.piper_model is None:
            raise ConfigError("NEOSON_PIPER_MODEL é obrigatório para TTS Piper.")
        try:
            synthesizer = PiperSpeech(
                settings.piper_model,
                python=str(settings.piper_python or "python3"),
                timeout_seconds=settings.voice_timeout_seconds,
                length_scale=factor,
                max_speech_chars=settings.voice_max_speech_chars,
                max_output_seconds=settings.voice_max_output_seconds,
            )
        except PiperError:
            raise ConfigError(
                "NEOSON_PIPER_MODEL exige modelo e JSON válidos."
            ) from None
    elif provider == "openai":
        synthesizer = _openai_speech(settings)
    else:
        synthesizer = FakeSpeech()
    if settings.voice_effect != "none":
        synthesizer = EffectSynthesizer(synthesizer, factor)
    return synthesizer


def build_provider(settings: ServerSettings) -> LLMProvider:
    if settings.llm_provider != "openai":
        raise ConfigError("A avaliação de skills exige NEOSON_LLM_PROVIDER=openai.")
    if settings.openai_api_key is None:
        raise ConfigError(
            "OPENAI_API_KEY é obrigatória com NEOSON_LLM_PROVIDER=openai "
            "(use NEOSON_LLM_PROVIDER=echo para desenvolver sem chave)."
        )
    if not settings.llm_model:
        raise ConfigError(
            "NEOSON_LLM_MODEL é obrigatório com NEOSON_LLM_PROVIDER=openai."
        )
    return OpenAIProvider.from_api_key(
        api_key=settings.openai_api_key.get_secret_value(),
        models={settings.primary_model_profile: settings.llm_model},
        timeout_seconds=settings.run_timeout_seconds,
        reasoning_effort=settings.llm_reasoning_effort,
    )


def build_tools(
    settings: ServerSettings, memory: CuratedMemory, clock: Callable[[], datetime]
) -> ToolRegistry:
    calendar, email = personal_readers(settings, clock)
    calendar_writer, draft_writer = personal_writers(settings)
    destination = {
        "disabled": "integração desativada",
        "fake": "sandbox local simulado, sem efeito na conta real",
        "microsoft": "conta Microsoft do consentimento local de escrita",
        "outlook_mcp": "conta Microsoft vinculada no servidor Outlook MCP",
    }[settings.personal_write_provider]
    tasks = SqliteTaskStore(settings.db_path)
    goals = SqliteGoalStore(settings.db_path)
    notes = SqliteNoteStore(settings.db_path, ZoneInfo(settings.timezone))
    autonomy = SqliteAutonomy(settings.db_path)
    functions = SqliteFunctionRequests(settings.db_path)
    game = SqliteGameStore(settings.db_path)
    media = (
        MediaAssetStore(
            settings.db_path,
            settings.media_path,
            max_bytes=settings.media_max_bytes,
        )
        if settings.media_enabled
        else None
    )
    image_provider = build_image_provider(settings) if media is not None else None
    runner = None
    if settings.sandbox_enabled:
        from neoson_gateway.sandbox import GATE

        runner = SocketSandbox(unix_socket(settings.sandbox_socket), GATE)
        GATE.pause = runner.pause
    tools: list[Tool[Any]] = [
        EndConversation(),
        CalendarList(calendar),
        EmailList(email),
        CalendarCreate(calendar_writer, destination),
        CalendarUpdate(calendar_writer, destination),
        CalendarDelete(calendar_writer, destination),
        EmailDraft(draft_writer, destination),
        EmailReplyDraft(draft_writer),
        EmailFlag(draft_writer),
        EmailMove(draft_writer),
        MemorySearch(
            SqliteHistorySearch(settings.db_path, settings.history_max_messages),
            ZoneInfo(settings.timezone),
            # Só fatos revisados; desligado, a ferramenta fica como antes.
            graph_store(settings) if settings.memory_graph_enabled else None,
            documents=SqliteDocumentSearch(settings.db_path),
        ),
        MemorySave(memory),
        MemoryForget(memory),
        ProfileSave(SqliteOwnerProfile(settings.db_path)),
        ProfileForget(SqliteOwnerProfile(settings.db_path)),
        TaskCreate(tasks, clock),
        TaskList(tasks, clock),
        TaskUpdate(tasks, clock),
        TaskCancel(tasks),
        GoalCreate(goals),
        GoalUpdate(goals),
        GoalList(goals),
        NoteSave(notes),
        NoteUpdate(notes),
        NoteDelete(notes),
        NoteSearch(notes),
        NoteCategoryCreate(notes),
        DecisionRecord(autonomy),
        InitiativeFeedback(autonomy, clock),
        FunctionRequest(functions, runner),
        FunctionList(functions),
        # Publicadas pelo construtor de funções: cada uso pede o sim do dono.
        *(tool() for tool in BUILT_TOOLS),
        GameLog(game, clock),
        GameSpend(
            game, clock, settings.game_coins_per_real, settings.game_interest_pct
        ),
        GameCorrect(game, clock),
        GameReport(game, clock, settings.game_interest_pct),
        GameSetup(game, clock),
    ]
    if settings.voice_provider != "disabled":
        # A nota de voz usa a mesma síntese das respostas a áudios.
        tools.append(VoiceReply())
    if runner is not None:
        tools += [
            ShellRun(runner),
            PythonRun(runner),
            FileRead(runner),
            FileWrite(runner),
            CodeCheck(runner),
        ]
        if settings.sandbox_browser_enabled:
            tools += [
                BrowserRead(runner, media),
                BrowserFill(runner, media),
                BrowserSubmit(runner),
            ]
    if settings.camera_look_enabled:
        if settings.openai_api_key is None or not (
            settings.camera_look_model or settings.llm_model
        ):
            raise ConfigError("Câmera exige OPENAI_API_KEY e um modelo com visão.")
        tools.append(
            CameraLook(
                settings.openai_api_key.get_secret_value(),
                settings.camera_look_model or settings.llm_model or "",
            )
        )
        tools.append(ScreenView())
        if media is not None:
            tools.append(CameraPhoto(media))
    if media is not None:
        sticker_vision = (
            OpenAIStickerVision.from_api_key(
                settings.openai_api_key.get_secret_value(),
                settings.media_vision_model,
                timeout_seconds=20,
            )
            if settings.media_provider == "openai" and settings.openai_api_key
            else None
        )
        vision_model = settings.camera_look_model or settings.llm_model
        if sticker_vision is not None and settings.openai_api_key and vision_model:
            # O dono já autorizou mandar mídia à OpenAI ao escolher esse provedor.
            tools.append(
                PhotoLook(
                    settings.openai_api_key.get_secret_value(), vision_model, media
                )
            )
        cutout_model = settings.media_cutout_model
        if cutout_model is not None and not cutout_model.is_file():
            raise ConfigError("NEOSON_MEDIA_CUTOUT_MODEL não aponta para um arquivo.")
        cutout = BiRefNetCutout(cutout_model) if cutout_model else None
        tools.extend(
            [
                StickerCreate(media, image_provider, sticker_vision, cutout),
                StickerBatch(media, image_provider),
                DocumentSave(
                    media,
                    document_store(settings),
                    extract=settings.memory_graph_enabled,
                ),
                PhotoStudio(
                    media,
                    StudioDraftStore(settings.db_path),
                    image_provider,
                    sticker_vision,
                    cutout,
                ),
            ]
        )
    if settings.web_fetch_enabled:
        tools.append(
            WebFetch(
                WebFetcher(
                    timeout_seconds=settings.web_fetch_timeout_seconds,
                    max_bytes=settings.web_fetch_max_bytes,
                ),
                settings.web_fetch_allowed_domains,
                settings.web_fetch_max_chars,
                open_reading=settings.web_fetch_open
                if settings.web_fetch_open is not None
                else not settings.web_fetch_allowed_domains,
            )
        )
    if settings.brave_api_key is not None and settings.brave_api_key.get_secret_value():
        tools.append(WebSearch(settings.brave_api_key.get_secret_value()))
    latitude, longitude = settings.weather_latitude, settings.weather_longitude
    if (latitude is None) != (longitude is None):
        raise ConfigError(
            "NEOSON_WEATHER_LATITUDE e NEOSON_WEATHER_LONGITUDE vão juntas."
        )
    if latitude is not None and longitude is not None:
        tools.append(
            WeatherForecast(
                latitude, longitude, settings.timezone, settings.weather_place
            )
        )
    if settings.mcp_servers_file is not None:
        tools.extend(mcp_server_tools(settings.mcp_servers_file))
    return ToolRegistry(tools)


def mcp_server_tools(path: Path) -> list[Tool[Any]]:
    try:
        from neoson_core.tools.mcp_tools import load_servers, mcp_tools
    except ImportError:
        raise ConfigError("Servidores MCP requerem o extra opcional outlook.") from None
    try:
        return mcp_tools(load_servers(path))
    except ValueError as error:
        raise ConfigError(f"NEOSON_MCP_SERVERS_FILE: {error}") from None


def build_image_provider(settings: ServerSettings) -> ImageProvider | None:
    if settings.media_provider == "disabled":
        return None
    if settings.media_provider == "openai":
        if settings.openai_api_key is None:
            raise ConfigError("Mídia OpenAI exige OPENAI_API_KEY.")
        return OpenAIImageProvider.from_api_key(
            settings.openai_api_key.get_secret_value(),
            settings.media_model,
            settings.media_timeout_seconds,
        )
    raise ConfigError("Provedor de mídia desconhecido.")


def microsoft_oauth(
    settings: ServerSettings,
    *,
    write: bool = False,
    bind: bool = False,
) -> MicrosoftOAuth:
    if not settings.microsoft_client_id:
        raise ConfigError("NEOSON_MICROSOFT_CLIENT_ID é obrigatório para Microsoft.")
    try:
        if (
            write
            and settings.microsoft_write_token_path.resolve()
            == settings.microsoft_token_path.resolve()
        ):
            raise ConfigError("Caches OAuth de leitura e escrita devem ser separados.")
        return MicrosoftOAuth(
            settings.microsoft_client_id,
            settings.microsoft_tenant,
            LocalTokenStore(
                settings.microsoft_write_token_path
                if write
                else settings.microsoft_token_path
            ),
            write=write,
            expected_binding=write_binding(settings) if bind else None,
        )
    except IntegrationError:
        raise ConfigError(
            "NEOSON_MICROSOFT_CLIENT_ID ou NEOSON_MICROSOFT_TENANT inválido."
        ) from None


def personal_readers(
    settings: ServerSettings,
    clock: Callable[[], datetime],
) -> tuple[CalendarReader, EmailReader]:
    if settings.personal_provider == "disabled":
        disabled = DisabledPersonalReader()
        return disabled, disabled
    if settings.personal_provider == "fake":
        if settings.env == "production":
            raise ConfigError("Integrações fake não são permitidas em produção.")
        fake = FakePersonalReader.demo(clock)
        return fake, fake
    if settings.personal_provider == "outlook_mcp":
        mcp_reader = outlook_personal(settings)
        return mcp_reader, mcp_reader
    reader = MicrosoftPersonalReader(
        microsoft_oauth(settings), ZoneInfo(settings.timezone)
    )
    return reader, reader


def personal_writers(
    settings: ServerSettings,
) -> tuple[CalendarWriter, MailWriter]:
    if settings.personal_write_provider == "disabled":
        disabled = DisabledPersonalWriter()
        return disabled, disabled
    if settings.personal_write_provider == "fake":
        if settings.env == "production":
            raise ConfigError("Sandbox fake não é permitido em produção.")
        if settings.personal_sandbox_db_path.resolve() == settings.db_path.resolve():
            raise ConfigError("Sandbox exige banco separado das conversas.")
        sandbox = SqlitePersonalSandbox(settings.personal_sandbox_db_path)
        return sandbox, sandbox
    if settings.personal_write_provider == "outlook_mcp":
        mcp_writer = outlook_personal(settings, write=True)
        return mcp_writer, mcp_writer
    writer = MicrosoftPersonalWriter(microsoft_oauth(settings, write=True, bind=True))
    return writer, writer


def outlook_personal(
    settings: ServerSettings, *, write: bool = False, diagnostic: bool = False
) -> "OutlookMCP":
    if not settings.outlook_mcp_command or (
        not diagnostic and not settings.outlook_mcp_account_id
    ):
        raise ConfigError(
            "Configure NEOSON_OUTLOOK_MCP_COMMAND e NEOSON_OUTLOOK_MCP_ACCOUNT_ID; "
            "use mcp-status após o login local."
        )
    try:
        from neoson_core.tools.outlook_mcp import OutlookMCP
    except ImportError:
        raise ConfigError("Outlook MCP requer o extra opcional outlook.") from None
    try:
        return OutlookMCP(
            settings.outlook_mcp_command,
            ZoneInfo(settings.timezone),
            account_id=settings.outlook_mcp_account_id,
            config_dir=settings.outlook_mcp_config_dir,
            version=settings.outlook_mcp_version,
            write=write,
            triage=settings.outlook_mcp_triage,
        )
    except ValueError:
        raise ConfigError(
            "Configuração Outlook MCP inválida; o comando exige caminho absoluto."
        ) from None


def api_token(settings: ServerSettings) -> str:
    if settings.api_token is None:
        raise ConfigError(
            "NEOSON_API_TOKEN é obrigatório: os clientes enviam "
            '"Authorization: Bearer <token>".'
        )
    return settings.api_token.get_secret_value()
