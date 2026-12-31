/** Names a camera, a clipboard or a screen capture gives a file, which describe nothing. */
const GIVEN = /^(image|pasted image|picture|photo|logo|untitled|download|screenshot|screen shot|img|dsc|pxl)?[\s\d().:apm-]*$/i;
const CAPTURE = /^(screenshot|screen shot)\b/i;
const ID = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i;

/** What a screen reader is told of a picture, from its file's name; empty when the name says nothing. */
export function pictureWords(name: string): string {
  const stem = name.replace(/\.[^.]*$/, '');
  if (ID.test(stem)) return '';
  const words = stem.replace(/[_\s]+/g, ' ').replace(/(?<=\p{L})-(?=\p{L})/gu, ' ').trim();
  return GIVEN.test(words) || CAPTURE.test(words) ? '' : words.slice(0, 500);
}
