/** Whether the agent's reply says what the base's written answer says, with [n] markers and spacing set aside. The
 * Test sheet then shows the agent's reply alone, so one answer is not read twice. */
export function sameAnswer(agentReply: string | undefined, baseAnswer: string | undefined): boolean {
  const plain = (s: string) => s.replace(/\s*\[\d+\]/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
  return !!agentReply && !!baseAnswer && plain(agentReply) === plain(baseAnswer);
}
