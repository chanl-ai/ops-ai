// The shape of every function in the TypeScript and JavaScript files named on stdin, one path a line, for
// scripts/check_second_copies.py, which reads Python the same way. Prints one JSON row for each function of the size
// given as the first argument or more, for a callback written in place the second:
// [path, line, name, digest, [line, name] of the function around it or null].
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const ts = createRequire(new URL('../apps/console/package.json', import.meta.url))('typescript');
const K = ts.SyntaxKind;
const [FLOOR, INLINE_FLOOR] = process.argv.slice(2).map(Number);
const CONSTANT = /^[A-Z][A-Z0-9_]*$/;
const TEXT = new Set([
  K.JsxText, K.StringLiteral, K.NumericLiteral, K.RegularExpressionLiteral,
  K.NoSubstitutionTemplateLiteral, K.TemplateHead, K.TemplateMiddle, K.TemplateTail,
]);
const TYPES = new Set([K.TypeParameter, K.TypeAliasDeclaration, K.InterfaceDeclaration]);
// `export` and `default` say where a function is offered, not what it does.
const OFFERS = new Set([K.ExportKeyword, K.DefaultKeyword]);

// Calls that hand back the function they are given: what they wrap is the constant's own function.
const WRAPS = new Set(['memo', 'forwardRef', 'useCallback', 'cache']);

const isCode = (node) => ts.isFunctionLike(node) && node.body !== undefined;

/** Whether the function is one by name: declared, a class member, or what a constant holds, wrapped or not. */
function isNamed(fn) {
  if (ts.isFunctionDeclaration(fn) || ts.isClassLike(fn.parent)) return true;
  let holder = fn.parent;
  while (ts.isCallExpression(holder)) {
    const called = ts.isPropertyAccessExpression(holder.expression) ? holder.expression.name : holder.expression;
    if (!WRAPS.has(called.text)) return false;
    holder = holder.parent;
  }
  return ts.isVariableDeclaration(holder);
}

/** The function's own name, else that of what holds it: a constant, a property or a class member. */
function nameOf(node) {
  for (let n = node; n && !ts.isSourceFile(n) && !ts.isBlock(n); n = n.parent) {
    if (n.name && ts.isIdentifier(n.name)) {
      const owner = ts.isClassLike(n.parent) && n.parent.name;
      return owner ? `${owner.text}.${n.name.text}` : n.name.text;
    }
  }
  return '(unnamed)';
}

/** The names the function gives itself: arguments, locals, what it takes apart, and functions inside it. */
function boundIn(fn) {
  const bound = new Set();
  const look = (node) => {
    const gives = ts.isVariableDeclaration(node) || ts.isParameter(node) || ts.isBindingElement(node) || isCode(node);
    if (gives && node !== fn && node.name && ts.isIdentifier(node.name)) bound.add(node.name.text);
    ts.forEachChild(node, look);
  };
  look(fn);
  return bound;
}

/** Whether the name belongs to something outside: a member, an object's key, a JSX attribute. */
function isKey(node) {
  const p = node.parent;
  if (ts.isBindingElement(p)) return p.propertyName === node;
  return p.name === node && (ts.isPropertyAccessExpression(p) || ts.isPropertyAssignment(p) || ts.isJsxAttribute(p));
}

/** The function's tree as text: its own names numbered as they first appear, types, literals and constants left out. */
function shapeOf(fn) {
  const bound = boundIn(fn);
  const order = new Map();
  const out = [];
  let size = 0;
  const walk = (node) => {
    if (ts.isTypeNode(node) || TYPES.has(node.kind) || OFFERS.has(node.kind) || node === fn.name) return;
    if (ts.isParenthesizedExpression(node)) {
      walk(node.expression);
      return;
    }
    size += 1;
    if (ts.isIdentifier(node)) {
      if (isKey(node)) out.push(node.text);
      else if (bound.has(node.text)) {
        if (!order.has(node.text)) order.set(node.text, order.size);
        out.push(`$${order.get(node.text)}`);
      } else out.push(CONSTANT.test(node.text) ? '#' : node.text);
      return;
    }
    if (TEXT.has(node.kind)) {
      out.push(`#${node.kind}`);
      return;
    }
    out.push('(', isCode(node) ? 'fn' : node.kind, node.operator ?? '');
    ts.forEachChild(node, walk);
    out.push(')');
  };
  walk(fn);
  return { size, text: out.join(' ') };
}

function report(path) {
  const kind = /\.[jt]sx$/.test(path) ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const source = ts.createSourceFile(path, readFileSync(path, 'utf8'), ts.ScriptTarget.Latest, true, kind);
  const [wrong] = source.parseDiagnostics;
  if (wrong) throw new Error(`${path} cannot be read: ${ts.flattenDiagnosticMessageText(wrong.messageText, ' ')}`);
  const look = (node, around) => {
    let inside = around;
    if (isCode(node)) {
      const { size, text } = shapeOf(node);
      if (size >= (isNamed(node) ? FLOOR : INLINE_FLOOR)) {
        const line = source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1;
        const digest = createHash('sha256').update(text).digest('hex').slice(0, 16);
        inside = [line, nameOf(node)];
        process.stdout.write(`${JSON.stringify([path, ...inside, digest, around])}\n`);
      }
    }
    ts.forEachChild(node, (child) => look(child, inside));
  };
  look(source, null);
}

readFileSync(0, 'utf8').split('\n').filter(Boolean).forEach(report);
