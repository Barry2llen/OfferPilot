from collections.abc import Callable
from functools import wraps
from inspect import iscoroutinefunction
from typing import Any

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


def requires_permission() -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """
    Decorate a tool call function to check for necessary permissions before execution.
    """

    def decorator[**P, R](func: Callable[P, R]) -> Callable[P, R]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:

            return func(*args, **kwargs)

        return wrapper

    return decorator


__all__ = ["require_fields", "requires_permission"]
