"""Async Redis client factory."""

from redis.asyncio import Redis

from app.core.config import Settings


def create_redis(settings: Settings) -> "Redis":
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        db=settings.redis_db,
        password=settings.redis_password.get_secret_value(),
        decode_responses=True,
        health_check_interval=30,
        socket_connect_timeout=5,
    )
