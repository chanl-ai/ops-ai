/**
 * The loop kinds the Loop tab draws. A kind this install cannot run is left out, so a viewer never sees a feature
 * that is not there; the kind an agent already holds stays, or the radio group would show nothing chosen.
 */
export function loopKindsToShow<K extends { kind: string; available: boolean }>(kinds: K[], held: string): K[] {
  return kinds.filter((k) => k.available || k.kind === held);
}
