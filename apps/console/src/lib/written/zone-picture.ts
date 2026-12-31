/** The one picture a header or footer holds: where it goes and how large it may be. Free of React for `node --test`. */
import type { Line, Run, Zone } from '../types/written.ts';
import { px, THIRDS } from './zones.ts';

type Third = keyof Zone;
export type ZonePictureRun = Extract<Run, { kind: 'image' }>;

/** The widths the service takes, and the one a picture arrives at. */
export const ZONE_PICTURE_MM = { least: 5, most: 80, usual: 25 };

export const PICTURE_ONCE = 'A header or footer holds one picture. Remove the one there first.';

/**
 * The nearest width a header's or footer's picture can have, in whole millimetres: what the service takes, no wider
 * than the text, and no taller than the third of the page the Word file gives a header. `shape` is height over width.
 */
export function fitZoneWidth(mm: number, { shape, textMm, tallMm, placeMm = Infinity }: { shape: number; textMm: number; tallMm: number; /** From `mostZoneWidth`. */ placeMm?: number }): number {
  const most = Math.min(ZONE_PICTURE_MM.most, placeMm, Math.floor(textMm),shape > 0 ? Math.floor(tallMm / shape) : Infinity);
  return Math.max(ZONE_PICTURE_MM.least, Math.min(most, Math.round(mm)));
}

/**
 * The Word file's widths of the three places beside a picture, and the picture's size there, from the rule both share
 * (packages/contracts/zone-cases.json). A width measured on screen cannot be written into a file, so the screen takes
 * these instead.
 */
const CHAR_MM = 1.746;
const LINE_MM = 3.873;
const ROOM_MM = 4.233;

/** What a run of words or a field reads as in print; a page number counts as three characters. */
export type Printed = (run: Exclude<Run, { kind: 'image' }>) => string;

export function zonePlaces(zone: Zone, textMm: number, printed: Printed): [number, number, number] {
  const wide = (line: Line) => line.reduce((sum, run) => sum + (run.kind === 'image' ? run.widthMm : [...printed(run)].length * CHAR_MM), 0);
  const [left, center, right] = THIRDS.map((third) => Math.max(0, ...zone[third].map(wide)));
  const middle = zone.center.some((line) => line.length) ? Math.min(center + ROOM_MM, (textMm * 2) / 3) : 1;
  const rest = textMm - middle;
  if (middle > 1) return [rest / 2, middle, rest / 2];
  const asked = left + right;
  const side = asked <= rest ? left + (rest - asked) / 2 : (rest * left) / asked;
  return [side, middle, rest - side];
}

export interface ZoneRoomMm {
  textMm: number;
  /** A third of the page's height. */
  tallMm: number;
}

/** The place a zone's picture stands in, and how tall it may be beside the other lines there; null without one. */
export function picturePlace(zone: Zone, room: ZoneRoomMm, printed: Printed) {
  const at = THIRDS.findIndex((third) => zone[third].some((line) => line.some((run) => run.kind === 'image')));
  if (at < 0) return null;
  const columnsMm = zonePlaces(zone, room.textMm, printed);
  const others = zone[THIRDS[at]].filter((line) => !line.some((run) => run.kind === 'image')).length;
  return { columnsMm, wideMm: columnsMm[at], tallMm: room.tallMm - LINE_MM * others };
}

export function zonePictureMm(zone: Zone, { shape, ...room }: ZoneRoomMm & { shape: number }, printed: Printed): [number, number] | null {
  const place = picturePlace(zone, room, printed);
  if (!place) return null;
  const wide = Math.min(pictureOf(zone)!.widthMm, place.wideMm, place.tallMm / shape);
  return [wide, wide * shape];
}

/** The width past which a dragged picture is drawn no larger: a handle never moves while the picture does not. */
export function mostZoneWidth(zone: Zone, room: ZoneRoomMm & { shape: number }, printed: Printed): number {
  const drawn = (widthMm: number) => {
    const sized = Object.fromEntries(THIRDS.map((third) => [third, zone[third].map((line) => line.map((run) => (run.kind === 'image' ? { ...run, widthMm } : run)))])) as unknown as Zone;
    return zonePictureMm(sized, room, printed)?.[0] ?? widthMm;
  };
  const largest = drawn(ZONE_PICTURE_MM.most);
  let most = ZONE_PICTURE_MM.most;
  while (most > ZONE_PICTURE_MM.least && drawn(most - 1) >= largest - 0.05) most -= 1;
  return most;
}

/**
 * How a header's picture is drawn, on the sheet and in the box typed in: its own width, within its column and `tall`
 * pixels, keeping its shape and against the side its words stand on.
 */
export const zonePictureStyle = (widthMm: number, third: Third, tall: string) => `width:${px(widthMm)}px;max-width:100%;max-height:${tall};object-fit:contain;object-position:${third} bottom`;

export function pictureOf(zone: Zone): ZonePictureRun | null {
  for (const third of THIRDS)
    for (const line of zone[third]) for (const run of line) if (run.kind === 'image') return run;
  return null;
}

/** The zone with a picture at the end of one of its places; null where it holds one already. */
export function withPicture(zone: Zone, third: Third, picture: Omit<ZonePictureRun, 'kind'>): Zone | null {
  if (pictureOf(zone)) return null;
  const lines: Line[] = zone[third];
  return { ...zone, [third]: [...lines.slice(0, -1), [...(lines.at(-1) ?? []), { kind: 'image', ...picture }]] };
}

/**
 * The width in millimetres after a corner is dragged `moved` screen pixels to the right on a sheet drawn at `scale`.
 * One held in the middle grows on both sides, so its corner keeps under the pointer at twice the change.
 */
export function draggedMm({ mm, moved, scale, corner, align }: { mm: number; moved: number; scale: number; corner: 'left' | 'right'; align: Third }): number {
  const grown = (corner === 'right' ? moved : -moved) * (align === 'center' ? 2 : 1);
  return mm + ((grown / scale) * 25.4) / 96;
}
