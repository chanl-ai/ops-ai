/** Why meaning search cannot run, in words, from the embedding model's last refusal code: the base's settings and a
 * search trace say the same thing, so nobody reads "0 of N embedded" as embedding still in progress. */
const WHY: Record<string, string> = {
  alias_not_found: 'this installation has no embedding model yet; a workspace admin adds one under Settings › Model aliases',
  no_price: 'the embedding model has no price, so the spending cap refuses it; a workspace admin sets one under Settings › Model aliases',
  daily_spend_cap: "today's spending cap for knowledge is reached; embedding starts again tomorrow",
  budget_reached: "the team's model budget is spent",
  provider_unreachable: 'the embedding model did not answer; it is tried again shortly',
  provider_timeout: 'the embedding model did not answer in time; it is tried again shortly',
  models_unreachable: 'the model service did not answer; it is tried again shortly',
  timeout: 'the embedding model did not answer in time',
};

/** The reason alone, for a sentence that already says which search was skipped. */
export function refusalWhy(code: string): string {
  return WHY[code] ?? `the embedding model refused (${code})`;
}

export function embeddingRefusal(code: string): string {
  return `Search by meaning is off: ${refusalWhy(code)}.`;
}
