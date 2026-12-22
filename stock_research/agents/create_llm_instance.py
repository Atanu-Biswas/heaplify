from langchain_openai import ChatOpenAI

from stock_research.config.settings import settings


class LLMInstanceFactory:
    @staticmethod
    def create_open_router_llm_instance(model: str | None):
        if not settings.OPEN_ROUTER_API_KEY:
            raise RuntimeError("OPEN_ROUTER_API_KEY is not configured")
        if not model:
            raise RuntimeError("OpenRouter model is not configured")
        return ChatOpenAI(
            model=model,
            api_key=settings.OPEN_ROUTER_API_KEY,
            base_url=settings.OPENROUTER_BASE_URL,
        )
