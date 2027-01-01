// What the ui scripts share to read a knowledge base's Test panel, whose chunks and run details sit in folds.

/** Open the fold `testId` (`pg-chunks`, `pg-how`) of `scope` if it is closed. False when the result has no such fold. */
async function unfold(scope, testId) {
  const fold = scope.getByTestId(testId);
  if (!(await fold.count())) return false;
  if ((await fold.getAttribute('data-state')) === 'closed') await fold.click();
  return true;
}

/**
 * Wait for the result of the run on `page`, then open its chunks and its line on how it ran. The chunks start closed
 * under a written answer, and a run that found nothing has none: the return value says whether there are chunks.
 */
export async function openResult(page, timeout = 60_000) {
  await page.getByTestId('pg-how').waitFor({ timeout });
  await unfold(page, 'pg-how');
  await page.getByTestId('pg-summary').waitFor({ timeout });
  return unfold(page, 'pg-chunks');
}
