/**
 * The team brand on sample data, refusing as the contract says the service will. So that the refusal can be seen with
 * one sample person, a colleague saves once, before that person's second save.
 */
import type { Brand, BrandSave } from '../../../types/written.ts';
import { PLAIN, PLAIN_CHART } from '../../../written/theme.ts';
import type { WrittenApi } from '../../written-contract.ts';

const COLLEAGUE = 'Priya Shah';
const HEX = /^[0-9A-F]{6}$/;

type Refusal = (message: string, status: number, code: string) => Error;
const plain: Refusal = (message, status, code) => Object.assign(new Error(message), { status, code });

/** A team that has saved no brand yet: the standard look. */
const STANDARD: Brand = {
  version: null,
  name: '',
  colors: { brand: PLAIN.colors.brand, accent: PLAIN.colors.accent, text: PLAIN.colors.text },
  chart: PLAIN_CHART.slice(0, 3),
  headingFont: PLAIN.headingFont,
  textFont: PLAIN.textFont,
  textSize: PLAIN.textSize,
  logoFileId: null,
  logoOnBrandFileId: null,
  header: null,
  footer: { left: [[{ kind: 'field', field: 'title' }]], center: [], right: [[{ kind: 'field', field: 'pageNumber' }]] },
  can: { edit: true },
};

/** `refusal` makes the error a client would throw; the console passes its own. */
export function createBrandMock({ mayEdit = true, refusal = plain }: { mayEdit?: boolean; refusal?: Refusal } = {}): Pick<WrittenApi, 'brand' | 'saveBrand'> {
  let held: Brand = { ...STANDARD, can: { edit: mayEdit } };
  let saves = 0;
  const later = async () => structuredClone(held);
  const stored = (next: Omit<BrandSave, 'baseVersion'>, by: string) => {
    held = { ...structuredClone(next), version: (held.version ?? 0) + 1, savedBy: by, savedAt: new Date().toISOString(), can: held.can };
  };
  return {
    brand: later,
    saveBrand: async ({ baseVersion, ...next }) => {
      if (!held.can.edit) throw refusal('Your role can’t change the team’s brand.', 403, 'role_required');
      if (![...Object.values(next.colors), ...next.chart].every((c) => HEX.test(c))) throw refusal('A colour is six hex digits.', 422, 'invalid_piece');
      if (++saves === 2) {
        const { version: _version, can: _can, savedBy: _by, savedAt: _at, ...now } = held;
        stored({ ...now, colors: { ...now.colors, accent: '7C3AED' } }, COLLEAGUE);
      }
      if (baseVersion !== held.version) throw refusal('Someone else saved the brand.', 409, 'stale_revision');
      stored(next, 'You');
      return later();
    },
  };
}
