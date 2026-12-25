import { existsSync, readFileSync, statSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import ts from 'typescript';

// The console's unit tests run on plain Node, which reads neither JSX nor the `@/` alias. These hooks let a test
// import a real component and draw it with react-dom/server: `@/` and extensionless imports resolve as the bundler
// resolves them, and each source file is compiled the way the type check reads it.

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
/** Modules a test draws a plain stand-in for, by the name they are imported under: a frame that only draws in a browser. */
const standIns = new Map<string, string>();

/**
 * Draw `replacement` (a path under src, or an absolute path) wherever `specifier` is imported from then on. For a
 * primitive that draws nothing outside a browser, such as a sheet's portal, so the component inside it can be read.
 */
export function standIn(specifier: string, replacement: string): void {
  standIns.set(specifier, replacement.startsWith('/') ? replacement : join(SRC, replacement));
}

const ENDINGS = ['', '.ts', '.tsx', '/index.ts', '/index.tsx'];
const isFile = (path: string) => existsSync(path) && statSync(path).isFile();

function sourceFile(path: string): string | undefined {
  return ENDINGS.map((end) => path + end).find(isFile);
}

registerHooks({
  resolve(specifier, context, next) {
    const swapped = standIns.get(specifier);
    if (swapped) return { url: pathToFileURL(swapped).href, shortCircuit: true };
    const from = context.parentURL?.startsWith('file:') ? fileURLToPath(context.parentURL) : undefined;
    const base = specifier.startsWith('@/') ? join(SRC, specifier.slice(2)) : specifier.startsWith('.') && from?.startsWith(SRC) ? join(dirname(from), specifier) : undefined;
    const found = base && sourceFile(base);
    if (found) return { url: pathToFileURL(found).href, shortCircuit: true };
    if (specifier.endsWith('.css')) return { url: 'data:text/javascript,', shortCircuit: true };
    try {
      return next(specifier, context);
    } catch (error) {
      // A package path written without its file ending, as a bundler takes it (`next/link`).
      if (!specifier.startsWith('.') && !specifier.endsWith('.js')) return next(`${specifier}.js`, context);
      throw error;
    }
  },
  load(url, context, next) {
    if (!url.startsWith('file:') || !/\.(tsx?|json)$/.test(url)) return next(url, context);
    const path = fileURLToPath(url);
    if (!path.startsWith(SRC)) return next(url, context);
    // A JSON file read as the bundler reads it, with no import attribute.
    if (path.endsWith('.json')) return { format: 'module', source: `export default ${readFileSync(path, 'utf8')};`, shortCircuit: true };
    const { outputText } = ts.transpileModule(readFileSync(path, 'utf8'), {
      fileName: path,
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
    });
    return { format: 'module', source: outputText, shortCircuit: true };
  },
});
