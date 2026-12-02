from __future__ import annotations

from schemas.config.base import ContextCompactionConfig
from schemas.model_provider import ModelConnection
from schemas.model_selection import ModelSelection
from services.model_capacity_service import ModelCapacityService, ResolvedModelCapacity
from utils.logger import logger
from utils.model_connection import resolve_model_connection

from ..models.output_limits import main_output_limit
from .models import ContextBudget
from .protocols import ContextBudgetPolicy


def model_budget_error(selection: ModelSelection) -> str:
    return f"Invalid model context budget for {selection.provider.name}/{selection.model_name}"


class DefaultContextBudgetPolicy(ContextBudgetPolicy):
    """Freeze the capacity and output settings used to budget one main request."""

    def __init__(
        self,
        config: ContextCompactionConfig,
        capacity_service: ModelCapacityService | None = None,
    ) -> None:
        self.config = config
        self.capacity_service = capacity_service or ModelCapacityService(config)

    def resolve(self, model_selection: ModelSelection) -> ContextBudget:
        connection = resolve_model_connection(model_selection)
        return self.prepare(
            model_selection,
            connection,
            self.capacity_service.resolve(model_selection, connection),
        )

    def prepare(
        self,
        selection: ModelSelection,
        connection: ModelConnection,
        capacity: ResolvedModelCapacity,
    ) -> ContextBudget:
        output_limit = self.request_output_limit(selection, connection, capacity)
        budget = ContextBudget(
            max_context_tokens=capacity.limits.context_window_tokens,
            reserved_output_tokens=max(
                self.config.reserved_output_tokens, output_limit or 0
            ),
            safety_margin_tokens=self.config.safety_margin_tokens,
            trigger_input_ratio=self.config.trigger_input_ratio,
            target_input_ratio=self.config.target_input_ratio,
            capacity=capacity,
            request_output_limit=output_limit,
            connection=connection,
        )
        logger.debug(
            "Compaction budget resolved: connection={}, model={}, semantics={}, output_limit={}, "
            "output_reserve={}, safety_margin={}, hard={}, trigger={}, target={}",
            selection.provider.name,
            selection.model_name,
            capacity.budget_semantics,
            output_limit,
            budget.reserved_output_tokens,
            budget.safety_margin_tokens,
            budget.available_input_tokens,
            budget.trigger_input_tokens,
            budget.target_input_tokens,
        )
        return budget

    def request_output_limit(
        self,
        selection: ModelSelection,
        connection: ModelConnection,
        capacity: ResolvedModelCapacity,
    ) -> int | None:
        return main_output_limit(
            selection,
            connection,
            self.config.reserved_output_tokens,
            capacity.limits.max_output_tokens,
        )


__all__ = ["DefaultContextBudgetPolicy"]
