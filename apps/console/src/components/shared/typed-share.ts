/**
 * What the text typed into a number box means once typing is over: the number, or null when the box is empty or holds
 * no number. An empty box is empty, never 0, a number half typed ("0.") is read as far as it goes, and a comma is a
 * decimal point ("0,7"). The range is not judged here; the form's own rule does that.
 */
export function typedShare(text: string): number | null {
  const typed = text.trim();
  if (!/^(\d+[.,]?\d*|[.,]\d+)$/.test(typed)) return null;
  return Number(typed.replace(',', '.'));
}

/** The number a form holds while its box shows `text`: the typed number, or with none, the one the box had when typing began. */
export function heldShare(text: string, from: number): number {
  return typedShare(text) ?? from;
}
