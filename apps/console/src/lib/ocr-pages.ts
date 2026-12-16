/** The part of a read's `readingTier` that says who read each page: the vision model, the text layer, or OCR. */
type TierPages = { pages?: readonly { page: number; reader: string }[] | null } | null | undefined;

/** The pages a read's own page data says OCR read, each once, in page order. */
export function ocrPages(tier: TierPages): number[] {
  const found = (tier?.pages ?? []).filter((p) => p.reader === 'ocr').map((p) => p.page);
  return [...new Set(found)].sort((a, b) => a - b);
}
