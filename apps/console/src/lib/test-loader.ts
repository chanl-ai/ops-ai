// Lets a test import the console's and the embed's sources as they ship: node runs neither `@/…` imports nor TSX, so both
// are resolved and compiled as the bundler does. Importing this file registers it, so import the sources after it, with
// `await import`.
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const src = new URL('../', import.meta.url);
const ours = (url: string) => url.startsWith('file:') && !url.includes('/node_modules/');

registerHooks({
  resolve(specifier, context, next) {
    if (/^next\/[a-z]+$/.test(specifier)) return next(`${specifier}.js`, context);
    const relative = specifier.startsWith('.') && context.parentURL && ours(context.parentURL);
    const base = specifier.startsWith('@/') ? new URL(specifier.slice(2), src) : relative ? new URL(specifier, context.parentURL) : null;
    if (!base) return next(specifier, context);
    const found = ['', '.ts', '.tsx', '/index.ts', '/index.tsx'].map((end) => new URL(`${base.href}${end}`)).find((url) => /\.tsx?$/.test(url.pathname) && existsSync(fileURLToPath(url)));
    return found ? next(found.href, context) : next(specifier, context);
  },
  load(url, context, next) {
    if (url.endsWith('.css')) return { format: 'module', source: '', shortCircuit: true };
    if (ours(url) && url.endsWith('.json')) return { format: 'json', source: readFileSync(fileURLToPath(url), 'utf8'), shortCircuit: true };
    if (!ours(url) || !/\.tsx?$/.test(url)) return next(url, context);
    const compilerOptions = { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX };
    return { format: 'module', source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), { compilerOptions, fileName: url }).outputText, shortCircuit: true };
  },
});
