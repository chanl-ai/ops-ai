/**
 * The start of a file's bytes as text, read from a link and stopped once `cap` characters are in hand: the rest of a
 * 50 MB log is never decoded or held. `complete` says the whole file was read. A link the browser can fetch is a signed
 * storage link or a blob link the preview hook made.
 */
export async function readCappedText(url: string, cap: number): Promise<{ text: string; complete: boolean }> {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`The file could not be read (${res.status}).`);
  if (!res.body) return { text: await res.text(), complete: true };
  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let text = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return { text: text + decoder.decode(), complete: true };
    text += decoder.decode(value, { stream: true });
    if (text.length > cap) {
      await reader.cancel();
      return { text, complete: false };
    }
  }
}
