/** A shown page and how its text was got: the text layer, OCR, both (mixed), the vision model, or none. */
type LayoutPage = { number: number; source: string };

/** The shown pages whose text OCR read in whole or in part, each once, in page order. */
export function layoutOcrPages(pages: readonly LayoutPage[]): number[] {
  const found = pages.filter((p) => p.source === 'ocr' || p.source === 'mixed').map((p) => p.number);
  return [...new Set(found)].sort((a, b) => a - b);
}
