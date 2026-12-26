/**
 * A service's address as the console was given it, or undefined when the service is not there. A finished build is given
 * its addresses when it starts (packages/usecase-runner/src/console-build.ts), and a service left out is an empty string
 * in it. The check runs in the browser: comparing the variable itself would be decided once, while building.
 */
export function address(value: string | undefined): string | undefined {
  return value !== undefined && /^https?:\/\//.test(value) ? value : undefined;
}
