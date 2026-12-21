from db.models import ModelProviderORM
from exceptions import UnsupportedModelProviderError
from schemas.model_provider import ModelProvider

_DOMAIN_TO_DATABASE_PROVIDER = {
    "OpenAI": "openai",
    "Google": "google",
    "Anthropic": "anthropic",
    "DeepSeek": "deepseek",
    "OpenAI Compatible": "openai compatible",
}
_DATABASE_TO_DOMAIN_PROVIDER = {
    database_value: domain_value
    for domain_value, database_value in _DOMAIN_TO_DATABASE_PROVIDER.items()
}


def model_provider_from_orm(provider: ModelProviderORM) -> ModelProvider:
    domain_provider = _DATABASE_TO_DOMAIN_PROVIDER.get(provider.provider)
    if domain_provider is None:
        raise UnsupportedModelProviderError(
            f"Unsupported provider value: {provider.provider}"
        )

    return ModelProvider(
        provider=domain_provider,
        name=provider.name,
        base_url=provider.base_url,
        api_key=provider.api_key,
        catalog_provider_id=provider.catalog_provider_id,
    )


def provider_to_database_value(provider: str) -> str:
    database_provider = _DOMAIN_TO_DATABASE_PROVIDER.get(provider)
    if database_provider is None:
        raise UnsupportedModelProviderError(f"Unsupported provider value: {provider}")
    return database_provider


__all__ = ["model_provider_from_orm", "provider_to_database_value"]
