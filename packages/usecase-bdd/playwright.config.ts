// One project per layer runs the same feature files. UC_URL names the stack's console; UC_REPORT where the HTML
// report goes.
import { defineConfig } from '@playwright/test';
import { defineBddConfig } from 'playwright-bdd';

const testDir = defineBddConfig({ features: 'features/**/*.feature', steps: 'steps/**/*.ts' });

export default defineConfig({
  testDir,
  timeout: 300_000,
  workers: 1,
  reporter: [['line'], ['json'], ['html', { open: 'never', outputFolder: process.env.UC_REPORT ?? 'report' }]],
  use: { viewport: { width: 1440, height: 1000 } },
  projects: [
    { name: 'api' },
    { name: 'sdk' },
    { name: 'ui', use: { trace: 'on', video: 'on', screenshot: 'on' } },
  ],
});
