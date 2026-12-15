import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///./webhooks.db"
    api_key: str | None = None
    allow_private_targets: bool = False
    delivery_timeout_seconds: float = 10.0
    backoff_base_seconds: float = 30.0
    backoff_cap_seconds: float = 3600.0
    lease_seconds: int = 120
    auto_disable_threshold: int = 5

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            api_key=os.getenv("API_KEY") or None,
            allow_private_targets=os.getenv("ALLOW_PRIVATE_TARGETS", "").lower()
            in {"1", "true", "yes"},
            delivery_timeout_seconds=float(
                os.getenv("DELIVERY_TIMEOUT_SECONDS", "10")
            ),
            backoff_base_seconds=float(os.getenv("BACKOFF_BASE_SECONDS", "30")),
            backoff_cap_seconds=float(os.getenv("BACKOFF_CAP_SECONDS", "3600")),
            lease_seconds=int(os.getenv("LEASE_SECONDS", "120")),
            auto_disable_threshold=int(os.getenv("AUTO_DISABLE_THRESHOLD", "5")),
        )
