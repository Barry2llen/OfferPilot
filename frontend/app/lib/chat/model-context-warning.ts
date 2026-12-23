export interface ContextWindowModel {
  context_window_tokens: number;
  capacity?: { available_input_tokens: number | null };
}

export function shouldWarnForSmallerContextWindow(
  hasExistingThread: boolean,
  currentModel: ContextWindowModel | null,
  nextModel: ContextWindowModel | null,
): boolean {
  if (!hasExistingThread || !currentModel || !nextModel) return false;
  const currentBudget = currentModel.capacity ? currentModel.capacity.available_input_tokens : currentModel.context_window_tokens;
  const nextBudget = nextModel.capacity ? nextModel.capacity.available_input_tokens : nextModel.context_window_tokens;
  return currentBudget !== null && nextBudget !== null && nextBudget < currentBudget;
}
