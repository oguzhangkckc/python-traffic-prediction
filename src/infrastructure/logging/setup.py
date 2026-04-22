"""
Yapılandırılmış loglama — structlog + Python logging entegrasyonu.
Geliştirme ortamında renkli, production'da JSON formatında log üretir.
"""

from __future__ import annotations

import logging
import sys

import structlog

from config.settings import get_settings


def setup_logging() -> None:
    """
    Uygulama başlarken bir kez çağrılır.
    - dev: renkli, okunabilir konsol çıktısı
    - prod: makine tarafından ayrıştırılabilir JSON logları
    """
    settings = get_settings()
    log_level = getattr(logging, settings.app.log_level.upper(), logging.INFO)

    # Shared processors — her iki modda da çalışır
    shared_processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.StackInfoRenderer(),
    ]

    if settings.app.is_production:
        # Production: JSON çıktısı (Datadog, CloudWatch, vb. ile uyumlu)
        processors = shared_processors + [
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ]
    else:
        # Development: Renkli, okunabilir çıktı
        processors = shared_processors + [
            structlog.dev.ConsoleRenderer(colors=True),
        ]

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Standart kütüphane loglarını da yönlendir
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
    )

    # Gürültülü kütüphaneleri sustur
    for noisy_lib in ("sqlalchemy.engine", "httpx", "httpcore"):
        logging.getLogger(noisy_lib).setLevel(logging.WARNING)
