// The shape of every function in the TypeScript and JavaScript files named on stdin, one path a line, for
// scripts/check_second_copies.py, which reads Python the same way. Prints one JSON row for each function of the size
// given as the first argument or more, for a callback written in place the second:
// [path, line, name, digest, [line, name] of the function around it or null]. A smaller one has null for its digest: it
// is not compared, and its name is still taken in its file.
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
// Words and signs that say where a function is offered or how it is written, not what it does.
const FORM = new Set([
  K.ExportKeyword, K.DefaultKeyword, K.PublicKeyword, K.PrivateKeyword, K.ProtectedKeyword, K.ReadonlyKeyword,
  K.OverrideKeyword, K.EqualsGreaterThanToken,
]);
// An address or a SQL statement says what the code works on, so its text counts; other text does not.
const ADDRESS_OR_SQL = /^(\/\w|https?:\/\/)|\b(SELECT|INSERT INTO|UPDATE|FROM|JOIN)\s/;

// Calls that hand back the function they are given: what they wrap is the constant's own function.
const WRAPS = new Set(['memo', 'forwardRef', 'useCallback', 'cache']);

const isCode = (node) => ts.isFunctionLike(node) && node.body !== undefined;

/** Around `node`, past the brackets and types that change nothing: `(x)`, `x as T`, `x satisfies T`, `x!`. */
function outward(node) {
  let out = node.parent;
  while (isWrapping(out)) out = out.parent;
  return out;
}

const isWrapping = (n) => ts.isParenthesizedExpression(n) || ts.isAsExpression(n) || ts.isSatisfiesExpression(n) || ts.isNonNullExpression(n);

/** Whether the function is one by name: declared, a class member, or what a constant holds, wrapped, in an object or not. */
function isNamed(fn) {
  if (ts.isFunctionDeclaration(fn)) return true;
  let holder = ts.isMethodDeclaration(fn) || ts.isAccessor(fn) || ts.isConstructorDeclaration(fn) ? fn : outward(fn);
  while (!ts.isClassLike(holder.parent) && !ts.isVariableDeclaration(holder)) {
    if (ts.isCallExpression(holder)) {
      const called = ts.isPropertyAccessExpression(holder.expression) ? holder.expression.name : holder.expression;
      if (!WRAPS.has(called.text)) return false;
    } else if (!ts.isObjectLiteralElement(holder) && !ts.isObjectLiteralExpression(holder)) return false;
    holder = outward(holder);
  }
  return true;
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

const isMember = (fn) => ts.isClassLike(fn.parent) || ts.isObjectLiteralExpression(fn.parent);

/** The name a function calls itself by: its declaration's, or that of the constant that holds it. */
function ownName(fn) {
  const named = fn.name ? fn : outward(fn);
  return (fn.name || ts.isVariableDeclaration(named)) && ts.isIdentifier(named.name) ? named.name.text : undefined;
}

/** The names the function gives itself: its own, arguments, locals, what it takes apart, and functions inside it. */
function boundIn(fn) {
  const own = ownName(fn);
  // A member calls itself as `this.name`; the bare name is another function's.
  const bound = new Set(own && !isMember(fn) ? [own] : []);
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
  return p.name === node && (ts.isPropertyAccessExpression(p) || ts.isPropertyAssignment(p) || ts.isJsxAttribute(p));
}

/** The function's tree as text: its own names numbered as they first appear, types, literals and constants left out. */
function shapeOf(fn) {
  const bound = boundIn(fn);
  const own = ownName(fn);
  const order = new Map();
  const out = [];
  let size = 0;
  const free = (name) => {
    if (bound.has(name)) {
      if (!order.has(name)) order.set(name, order.size);
      out.push(`$${order.get(name)}`);
    } else out.push(CONSTANT.test(name) ? '#' : name);
  };
  const inside = (kind, children) => {
    out.push('(', kind);
    children();
    out.push(')');
  };
  const walk = (node) => {
    if (ts.isTypeNode(node) || TYPES.has(node.kind) || FORM.has(node.kind) || node === fn.name) return;
    if (isWrapping(node)) {
      walk(node.expression);
      return;
    }
    // The line breaks between JSX tags.
    if (ts.isJsxText(node) && node.containsOnlyTriviaWhiteSpaces) return;
    size += 1;
    if (ts.isIdentifier(node)) {
      if (isKey(node)) out.push(node.text === own && node.parent.expression?.kind === K.ThisKeyword ? '$own' : node.text);
      else free(node.text);
    } else if (TEXT.has(node.kind)) {
      out.push(ADDRESS_OR_SQL.test(node.text) ? JSON.stringify(node.text) : `#${node.kind}`);
    } else if (ts.isShorthandPropertyAssignment(node)) {
      // `{ name }` is `{ name: name }`.
      size += 1;
      inside(`${K.PropertyAssignment} `, () => {
        out.push(node.name.text);
        free(node.name.text);
      });
    } else if (ts.isBindingElement(node) && ts.isObjectBindingPattern(node.parent)) {
      // What a function takes apart from its own arguments is an argument; from another value, a member of it.
      const key = node.propertyName ?? node.name;
      inside(node.kind, () => {
        if (!ts.isParameter(node.parent.parent) && ts.isIdentifier(key)) out.push(key.text);
        for (const part of [node.dotDotDotToken, node.name, node.initializer]) if (part) walk(part);
      });
    } else if (ts.isArrowFunction(node) && !ts.isBlock(node.body)) {
      // `=> x` is `=> { return x }`.
      size += 2;
      inside('fn ', () => {
        for (const part of [...(node.modifiers ?? []), ...node.parameters]) walk(part);
        inside(`${K.Block} `, () => inside(`${K.ReturnStatement} `, () => walk(node.body)));
      });
    } else {
      inside(`${isCode(node) ? 'fn' : node.kind} ${node.operator ?? ''}`, () => ts.forEachChild(node, walk));
    }
  };
  walk(fn);
  return { size, text: out.join(' ') };
}

function report(path) {
  const kind = path.endsWith('.ts') ? ts.ScriptKind.TS : ts.ScriptKind.TSX;
  const source = ts.createSourceFile(path, readFileSync(path, 'utf8'), ts.ScriptTarget.Latest, true, kind);
  const [wrong] = source.parseDiagnostics;
  if (wrong) throw new Error(`${path} cannot be read: ${ts.flattenDiagnosticMessageText(wrong.messageText, ' ')}`);
  const look = (node, around) => {
    let inside = around;
    if (isCode(node)) {
      const { size, text } = shapeOf(node);
      const place = [source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1, nameOf(node)];
      const compared = size >= (isNamed(node) ? FLOOR : INLINE_FLOOR);
      const digest = compared ? createHash('sha256').update(text).digest('hex').slice(0, 16) : null;
      process.stdout.write(`${JSON.stringify([path, ...place, digest, around])}\n`);
      if (compared) inside = place;
    }
    ts.forEachChild(node, (child) => look(child, inside));
  };
  look(source, null);
}

readFileSync(0, 'utf8').split('\n').filter(Boolean).forEach(report);
