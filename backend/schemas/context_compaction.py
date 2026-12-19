from pydantic import BaseModel, ConfigDict, Field


class CompactionStages(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    historical_tool_results: bool = Field(
        default=True,
        strict=True,
        description="Shorten large tool results in the model input.",
        examples=[True, False],
    )
    historical_attachments: bool = Field(
        default=True,
        strict=True,
        description="Replace historical attachments with references when possible.",
        examples=[True, False],
    )
    current_turn: bool = Field(
        default=True,
        strict=True,
        description="Reduce completed tool exchanges in the active turn at the trigger.",
        examples=[True, False],
    )
    auto_compact: bool = Field(
        default=True,
        strict=True,
        description="Generate a history summary automatically at the trigger. Manual requests remain available.",
        examples=[True, False],
    )
    summary_repair: bool = Field(
        default=True,
        strict=True,
        description=(
            "Retry once for empty or truncated output, attempted tool calls, or context "
            "over the target budget. Manual compaction skips the budget retry when it "
            "saves no tokens. Summary format is not checked."
        ),
        examples=[True, False],
    )


class ContextCompactionSettingsUpdate(CompactionStages):
    model_selection_id: int | None = Field(
        default=None,
        description="Summary model selection. Null follows the conversation model. Omitted fields remain unchanged.",
        examples=[None, 1],
    )


class ContextCompactionSettingsResponse(ContextCompactionSettingsUpdate):
    enabled: bool = Field(
        default=True, description="Server allows context compaction.", examples=[True]
    )
