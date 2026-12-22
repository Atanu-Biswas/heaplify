import logging
import os

from dotenv import load_dotenv

load_dotenv()


def env_flag(name: str) -> bool:
    """Read a TRUE/FALSE setting; anything unrecognized counts as FALSE."""
    value = os.getenv(name, "").strip().lower()
    if value not in ("", "true", "1", "yes", "on", "false", "0", "no", "off"):
        logging.getLogger(__name__).warning(
            "%s=%r is not TRUE or FALSE; using FALSE", name, value
        )
    return value in ("true", "1", "yes", "on")


class Settings:

    DATABASE_URL = os.getenv("DATABASE_URL")

    # TRUE: fetch new data from the sources. FALSE: use only the stored data.
    MANAGMENT_AND_GOVERNANCE_REFRESH = env_flag("MANAGMENT_AND_GOVERNANCE_REFRESH")

    API_HOST = os.getenv("API_HOST") or "127.0.0.1"
    API_PORT = int(os.getenv("API_PORT") or 8000)
    # Stocks analysed at the same time; more are queued.
    MAX_CONCURRENT_ANALYSES = int(os.getenv("MAX_CONCURRENT_ANALYSES") or 5)

    # The Langfuse client itself reads these and LANGFUSE_BASE_URL from the environment.
    LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY")
    LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY")

    UPSTOX_ACCESS_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN")

    UPSTOX_BASE_URL = os.getenv(
        "UPSTOX_BASE_URL",
        "https://api.upstox.com/v2"
    )

    UPSTOX_V3_BASE_URL = os.getenv(
        "UPSTOX_V3_BASE_URL"
    )

    OPENROUTER_BASE_URL = os.getenv(
        "OPENROUTER_BASE_URL",
        "https://openrouter.ai/api/v1",
    )

    OPEN_ROUTER_API_KEY = os.getenv("OPEN_ROUTER_API_KEY")

    OPEN_ROUTER_FINANCIAL_AGENT_MODEL = os.getenv(
        "OPEN_ROUTER_FINANCIAL_AGENT_MODEL"
    )

    OPEN_ROUTER_SUMMARY_MODEL = os.getenv(
        "OPEN_ROUTER_SUMMARY_MODEL"
    )

    OPEN_ROUTER_FINANCIAL_HEALTH_AGENT_MODEL = os.getenv(
        "OPEN_ROUTER_FINANCIAL_HEALTH_AGENT_MODEL"
    )
    OPEN_ROUTER_VALUATION_AGENT_MODEL = os.getenv(
        "OPEN_ROUTER_VALUATION_AGENT_MODEL"
        or os.getenv("OPEN_ROUTER_FINANCIAL_AGENT_MODEL")
    )
    OPEN_ROUTER_CORPORATE_GOVERNANCE_MODEL = os.getenv(
        "OPEN_ROUTER_CORPORATE_GOVERNANCE_MODEL"
        or os.getenv("OPEN_ROUTER_SUMMARY_MODEL")
    )
    OPEN_ROUTER_SHAREHOLDING_PATTERN_MODEL = (
        os.getenv("OPEN_ROUTER_SHAREHOLDING_PATTERN_MODEL")
        or os.getenv("OPEN_ROUTER_SUMMARY_MODEL")
    )
    # Writes the growth view; the searches use OPEN_ROUTER_SUMMARY_MODEL.
    OPEN_ROUTER_GROWTH_POTENTIAL_MODEL = (
        os.getenv("OPEN_ROUTER_GROWTH_POTENTIAL_MODEL")
        or "anthropic/claude-haiku-5.5"
    )
    # Scores and summarizes. Scores of different models must not be compared.
    OPEN_ROUTER_FINALIZE_MODEL = (
        os.getenv("OPEN_ROUTER_FINALIZE_MODEL")
        or "anthropic/claude-haiku-5.5"
    )
    OPEN_ROUTER_NEWS_AGENT_MODEL = (
        os.getenv("OPEN_ROUTER_NEWS_AGENT_MODEL")
        or os.getenv("OPEN_ROUTER_SUMMARY_MODEL")
    )
    OPEN_ROUTER_RELATED_PARTY_MODEL = (
        os.getenv("OPEN_ROUTER_RELATED_PARTY_MODEL")
        or os.getenv("OPEN_ROUTER_SUMMARY_MODEL")
    )
    OPEN_ROUTER_BUSINESS_RESPONSIBILITY_MODEL = (
        os.getenv("OPEN_ROUTER_BUSINESS_RESPONSIBILITY_MODEL")
        or os.getenv("OPEN_ROUTER_SUMMARY_MODEL")
    )
    


settings = Settings()