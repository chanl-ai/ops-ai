/** A shown page and how its text was got: the text layer, OCR, both (mixed), the vision model, or none. */
type LayoutPage = { number: number; source: string };

/** The shown pages whose text OCR read in whole or in part, each once, in page order. */
export function layoutOcrPages(pages: readonly LayoutPage[]): number[] {
  const found = pages.filter((p) => p.source === 'ocr' || p.source === 'mixed').map((p) => p.number);
  return [...new Set(found)].sort((a, b) => a - b);
}

/** The part of a read's `readingTier` that says who read each page: the vision model, the text layer, or OCR. */
type TierPages = { pages?: readonly { page: number; reader: string }[] | null } | null | undefined;

/** The pages a read's own page data says OCR read, each once, in page order. */
export function ocrPages(tier: TierPages): number[] {
  const found = (tier?.pages ?? []).filter((p) => p.reader === 'ocr').map((p) => p.page);
  return [...new Set(found)].sort((a, b) => a - b);
}
