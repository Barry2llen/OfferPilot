const TOKEN_LIMIT = 2_000;

/** Estimate only this clipboard event, in quarter-token units to avoid rounding. */
export function needsPasteAttachment(text: string): boolean {
  let units = 0;
  for (const character of text) {
    units += character.charCodeAt(0) <= 0x7f ? 1 : 4;
    if (units > TOKEN_LIMIT * 4) return true;
  }
  return false;
}
