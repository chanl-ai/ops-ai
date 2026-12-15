/**
 * The start of a file's bytes as text, read from a link and stopped once `cap` characters are in hand: the stream is
 * cancelled there, so the rest of a 50 MB log is neither decoded nor held. `complete` says the whole file was read.
 * Pointed at a signed storage link this also stops the download; pointed at a blob link it stops the decoding only,
 * which is why the preview hook hands text types the signed link itself.
 */
export async function readCappedText(url: string, cap: number): Promise<{ text: string; complete: boolean }> {
  const res = await fetch(url);
  // The status is for the logs; the person is shown one plain sentence by the view.
  if (!res.ok) throw Object.assign(new Error('The file could not be read.'), { status: res.status });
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
