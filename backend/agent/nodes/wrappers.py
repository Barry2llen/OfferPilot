from collections.abc import Callable
from copy import deepcopy
from functools import wraps
from inspect import iscoroutinefunction
from typing import Any

from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from utils.logger import logger


def require_fields(
    *required_fields: str,
    index: int | str = 0,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Decorator to ensure that the specified fields are present in the state before executing the node function.
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        def _validate_fields(*args: Any, **kwargs: Any) -> None:
            if isinstance(index, int):
                state = args[index]
            elif isinstance(index, str):
                state = kwargs.get(index)
                if state is None:
                    logger.error(
                        f"State not found in kwargs with key '{index}' for node '{func.__name__}'"
                    )
                    raise ValueError(f"State not found in kwargs with key '{index}'")
            else:
                raise ValueError("Index must be an integer or a string.")
            missing_fields = [
                field
                for field in required_fields
                if field not in state or state[field] is None
            ]
            if missing_fields:
                logger.error(
                    f"Missing required fields for node '{func.__name__}': {missing_fields}"
                )
                raise ValueError(
                    f"Missing required fields: {', '.join(missing_fields)}"
                )

        if iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                _validate_fields(*args, **kwargs)
                return await func(*args, **kwargs)

            return async_wrapper

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            _validate_fields(*args, **kwargs)
            return func(*args, **kwargs)

        return wrapper

    return decorator


def requires_permission[T: BaseTool]() -> Callable[[T], T]:
    """Mark a registered tool without changing the callable or execution schema."""

    def decorator(func: T) -> T:
        if "reason" in func.args or "reason" in getattr(
            func.args_schema, "model_fields", {}
        ):
            raise ValueError(f"{func.name}: reason is reserved for permission requests")
        func.metadata = {**(func.metadata or {}), "requires_permission": True}
        return func

    return decorator


def protected(tool: BaseTool) -> bool:
    return bool((tool.metadata or {}).get("requires_permission"))


def model_tool(tool: BaseTool) -> BaseTool:
    if not protected(tool) or "reason" in tool.args:
        return tool
    spec = deepcopy(convert_to_openai_tool(tool))
    params = spec["function"].setdefault("parameters", {"type": "object"})
    params.setdefault("properties", {})["reason"] = {
        "type": "string",
        "minLength": 1,
        "description": "Briefly explain the purpose and expected effect in the user's language. Do not retry a denied action.",
    }
    params.setdefault("required", []).append("reason")
    return tool.model_copy(update={"args_schema": params})


__all__ = ["model_tool", "protected", "require_fields", "requires_permission"]
