import uvicorn

from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.infrastructure.logs import configure_logging
from neoson_core.media.assets import MediaAssetStore
from neoson_core.memory.tasks import SqliteTaskStore
from neoson_gateway.app import create_app
from neoson_gateway.composition import (
    api_token,
    build_actions,
    build_clock,
    build_compute,
    build_engine,
    build_episode_clock,
    build_game_clock,
    build_memory_review,
    build_notifications,
    build_queries,
    build_signal_clock,
    build_sleep_cycle,
    build_voice,
    build_voice_notes,
    record_config,
)
from neoson_gateway.voice_replay import VoiceReplayGuard


def main() -> None:
    try:
        settings = load_settings()
        token = api_token(settings)
        engine = build_engine(settings)
        record_config(settings)
        voice = build_voice(settings, engine)
        compute = build_compute(settings)
        notifications = build_notifications(settings)
        clock = build_clock(settings, notifications)
        game_clock = build_game_clock(settings, notifications)
        signals = build_signal_clock(settings, notifications)
        episodes = build_episode_clock(settings)
        sleep = build_sleep_cycle(settings, notifications, episodes)
    except ConfigError as error:
        raise SystemExit(str(error)) from None

    configure_logging(
        settings.log_level,
        "gateway",
        fmt=settings.log_format,
        file=settings.log_file,
        max_bytes=settings.log_max_bytes,
        backups=settings.log_backups,
    )
    # Sem log_config próprio: os logs do uvicorn seguem o formato configurado acima.
    uvicorn.run(
        create_app(
            engine,
            token,
            actions=build_actions(settings),
            voice=voice,
            voice_notes=None
            if voice is None
            else build_voice_notes(voice, channel="whatsapp"),
            queries=build_queries(settings),
            compute=compute,
            compute_api_token=settings.compute_api_token.get_secret_value()
            if settings.compute_api_token is not None
            else None,
            notifications=notifications,
            clock=clock,
            game_clock=game_clock,
            signals=signals,
            episodes=episodes,
            sleep=sleep,
            memory=build_memory_review(settings),
            clock_interval_seconds=settings.clock_interval_seconds,
            tasks=SqliteTaskStore(settings.db_path),
            voice_replay=VoiceReplayGuard(
                settings.db_path, settings.voice_request_window_seconds
            )
            if settings.voice_replay_protection_enabled and voice is not None
            else None,
            media_store=(
                MediaAssetStore(
                    settings.db_path,
                    settings.media_path,
                    max_bytes=settings.media_max_bytes,
                )
                if settings.media_enabled
                else None
            ),
        ),
        host=settings.gateway_host,
        port=settings.gateway_port,
        log_level=settings.log_level.lower(),
        log_config=None,
    )


if __name__ == "__main__":
    main()
