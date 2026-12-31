/** A chart's numbers and drawing settings, as its node holds them. The words around it are lines of their own. */
import { CHART_TYPES, type ChartPiece } from '../types/written.ts';

export type ChartData = Pick<ChartPiece, 'type' | 'categories' | 'series' | 'target' | 'attrs'>;

/** As files-service limits them. */
export const TARGET_LABEL_LIMIT = 80;
export const CHART_HEIGHT = { min: 10, max: 100 };

const finite = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n);
const strings = (v: unknown): v is string[] => Array.isArray(v) && v.every((s) => typeof s === 'string');

/** Only the fields a chart has, with the settings that are not set left out. A setting this console does not know stays. */
export function chartOnly({ type, categories, series, target, attrs }: ChartData): ChartData {
  const { labels, height, ...others } = attrs ?? {};
  const set = { ...others, ...(labels === true || labels === 'ends' ? { labels } : {}), ...(height ? { height } : {}) };
  return {
    type,
    categories,
    series: series.map(({ name, values }) => ({ name, values })),
    ...(target ? { target: { value: target.value, label: target.label } } : {}),
    ...(Object.keys(set).length ? { attrs: set as ChartData['attrs'] } : {}),
  };
}

/** Chart data read from pasted HTML, kept only when it is a whole chart within the limits. */
export function chartData(raw: string | null): ChartData | null {
  try {
    const c = JSON.parse(raw ?? '') as ChartData;
    const { target, attrs } = c;
    const height = attrs?.height;
    const whole =
      CHART_TYPES.includes(c.type) &&
      strings(c.categories) &&
      Array.isArray(c.series) &&
      c.series.every((s) => typeof s.name === 'string' && Array.isArray(s.values) && s.values.every(finite) && s.values.length === c.categories.length) &&
      (!target || (finite(target.value) && typeof target.label === 'string' && target.label.length <= TARGET_LABEL_LIMIT)) &&
      (height == null || (Number.isInteger(height) && height >= CHART_HEIGHT.min && height <= CHART_HEIGHT.max));
    return whole ? chartOnly(c) : null;
  } catch {
    return null;
  }
}
