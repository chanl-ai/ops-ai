/** The sentence documents-service writes for a page OCR read: "Page 2 was read by OCR, so its text may hold misread characters." (`markdown.ocr_warnings`). */
const BY_OCR = /^Page (\d+) was read by OCR\b/;

/** The pages a read's warnings say OCR read, each once, in page order. Any other warning is skipped. */
export function ocrPages(warnings: readonly string[] | null | undefined): number[] {
  const pages = new Set<number>();
  for (const warning of warnings ?? []) {
    const found = BY_OCR.exec(warning);
    if (found) pages.add(Number(found[1]));
  }
  return [...pages].sort((a, b) => a - b);
}
