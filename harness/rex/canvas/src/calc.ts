/**
 * Safe recursive-descent arithmetic and expression evaluator for rex-canvas.
 * Zero dynamic code evaluation, zero prototype chain traversal, bounded depth/tokens.
 */

import { FORBIDDEN_KEYS } from "./sanitize.ts";

export type CalcScalar = number | string | boolean;

export interface CalcContext {
  form: Record<string, CalcScalar>;
  selected: Record<string, Record<string, CalcScalar>>;
}

export class CalcError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "CalcError";
  }
}

export const MAX_CALC_LENGTH = 16384;
export const MAX_CALC_TOKENS = 2048;
export const MAX_CALC_DEPTH = 64;
export const MAX_EVAL_DEPTH = 1024;
export const MAX_CALL_ARGS = 32;

const ALLOWED_ROOTS = new Set(["form", "selected"]);
const CALC_FORBIDDEN_IDENTS = new Set([
  ...FORBIDDEN_KEYS,
  "globalThis",
  "window",
  "process",
  "Bun",
  "Function",
]);

type Token =
  | { kind: "num"; value: number; pos: number }
  | { kind: "str"; value: string; pos: number }
  | { kind: "ident"; value: string; pos: number }
  | { kind: "op"; value: string; pos: number }
  | { kind: "punct"; value: string; pos: number }
  | { kind: "eof"; pos: number };

const TWO_CHAR_OPS = new Set(["==", "!=", "<=", ">=", "&&", "||"]);
const ONE_CHAR_OPS = new Set(["+", "-", "*", "/", "%", "<", ">", "!", "?", ":"]);
const PUNCT_CHARS = new Set(["(", ")", ",", "."]);

function tokenize(input: string): Token[] {
  if (input.length > MAX_CALC_LENGTH) {
    throw new CalcError(`calc expression exceeds max length (${MAX_CALC_LENGTH})`);
  }
  const tokens: Token[] = [];
  let i = 0;
  const len = input.length;

  const pushToken = (tok: Token) => {
    if (tokens.length >= MAX_CALC_TOKENS) {
      throw new CalcError(`calc expression exceeds max token count (${MAX_CALC_TOKENS})`);
    }
    tokens.push(tok);
  };

  while (i < len) {
    const ch = input[i]!;
    if (ch === " " || ch === "\t" || ch === "\n" || ch === "\r") {
      i++;
      continue;
    }

    // Numbers: 123, 123.45, .5
    if (
      (ch >= "0" && ch <= "9") ||
      (ch === "." && i + 1 < len && input[i + 1]! >= "0" && input[i + 1]! <= "9")
    ) {
      const start = i;
      let sawDot = false;
      while (i < len) {
        const c = input[i]!;
        if (c >= "0" && c <= "9") {
          i++;
        } else if (c === "." && !sawDot) {
          sawDot = true;
          i++;
        } else {
          break;
        }
      }
      const raw = input.slice(start, i);
      const num = Number(raw);
      if (!Number.isFinite(num)) {
        throw new CalcError(`Invalid number literal '${raw}' at position ${start}`);
      }
      pushToken({ kind: "num", value: num, pos: start });
      continue;
    }

    // String literals: '...' or "..."
    if (ch === "'" || ch === '"') {
      const quote = ch;
      const start = i;
      i++;
      let out = "";
      let closed = false;
      while (i < len) {
        const c = input[i]!;
        if (c === "\\") {
          if (i + 1 >= len) {
            throw new CalcError(`Unterminated escape in string at position ${start}`);
          }
          const next = input[i + 1]!;
          if (next === "n") out += "\n";
          else if (next === "t") out += "\t";
          else out += next;
          i += 2;
          continue;
        }
        if (c === quote) {
          closed = true;
          i++;
          break;
        }
        out += c;
        i++;
      }
      if (!closed) {
        throw new CalcError(`Unterminated string literal at position ${start}`);
      }
      pushToken({ kind: "str", value: out, pos: start });
      continue;
    }

    // Identifiers
    if ((ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z") || ch === "_") {
      const start = i;
      i++;
      while (i < len) {
        const c = input[i]!;
        if (
          (c >= "a" && c <= "z") ||
          (c >= "A" && c <= "Z") ||
          (c >= "0" && c <= "9") ||
          c === "_"
        ) {
          i++;
        } else {
          break;
        }
      }
      pushToken({ kind: "ident", value: input.slice(start, i), pos: start });
      continue;
    }

    const two = input.slice(i, i + 2);
    if (TWO_CHAR_OPS.has(two)) {
      pushToken({ kind: "op", value: two, pos: i });
      i += 2;
      continue;
    }

    if (ONE_CHAR_OPS.has(ch)) {
      pushToken({ kind: "op", value: ch, pos: i });
      i++;
      continue;
    }

    if (PUNCT_CHARS.has(ch)) {
      pushToken({ kind: "punct", value: ch, pos: i });
      i++;
      continue;
    }

    throw new CalcError(`Unexpected character '${ch}' at position ${i}`);
  }

  tokens.push({ kind: "eof", pos: len });
  return tokens;
}

type Expr =
  | { type: "lit"; value: CalcScalar }
  | { type: "path"; parts: string[] }
  | { type: "call"; name: string; args: Expr[] }
  | { type: "unary"; op: string; arg: Expr }
  | { type: "binary"; op: string; left: Expr; right: Expr }
  | { type: "ternary"; cond: Expr; whenTrue: Expr; whenFalse: Expr };

const ALLOWED_FUNCTIONS = new Set(["min", "max", "round", "floor", "ceil", "abs", "clamp", "fmt_usd"]);

class Parser {
  private readonly tokens: Token[];
  private idx = 0;
  private depth = 0;

  constructor(tokens: Token[]) {
    this.tokens = tokens;
  }

  private withDepth<T>(fn: () => T): T {
    this.depth++;
    if (this.depth > MAX_CALC_DEPTH) {
      throw new CalcError(`Expression exceeds max nesting depth (${MAX_CALC_DEPTH})`);
    }
    try {
      return fn();
    } finally {
      this.depth--;
    }
  }

  private peek(): Token {
    return this.tokens[this.idx]!;
  }

  private consume(): Token {
    const tok = this.tokens[this.idx]!;
    this.idx++;
    return tok;
  }

  private matchOp(op: string): boolean {
    const tok = this.peek();
    if (tok.kind === "op" && tok.value === op) {
      this.idx++;
      return true;
    }
    return false;
  }

  private matchPunct(p: string): boolean {
    const tok = this.peek();
    if (tok.kind === "punct" && tok.value === p) {
      this.idx++;
      return true;
    }
    return false;
  }

  parse(): Expr {
    const expr = this.parseTernary();
    const end = this.peek();
    if (end.kind !== "eof") {
      throw new CalcError(
        `Unexpected token '${end.kind === "ident" || end.kind === "op" || end.kind === "punct" ? end.value : end.kind}' at position ${end.pos}`
      );
    }
    return expr;
  }

  private parseTernary(): Expr {
    const cond = this.parseOr();
    if (this.matchOp("?")) {
      return this.withDepth(() => {
        const whenTrue = this.parseTernary();
        if (!this.matchOp(":")) {
          throw new CalcError(`Expected ':' in ternary expression at position ${this.peek().pos}`);
        }
        const whenFalse = this.parseTernary();
        return { type: "ternary", cond, whenTrue, whenFalse };
      });
    }
    return cond;
  }

  private parseOr(): Expr {
    let left = this.parseAnd();
    while (this.matchOp("||")) {
      const right = this.parseAnd();
      left = { type: "binary", op: "||", left, right };
    }
    return left;
  }

  private parseAnd(): Expr {
    let left = this.parseEquality();
    while (this.matchOp("&&")) {
      const right = this.parseEquality();
      left = { type: "binary", op: "&&", left, right };
    }
    return left;
  }

  private parseEquality(): Expr {
    let left = this.parseRelational();
    while (true) {
      if (this.matchOp("==")) {
        left = { type: "binary", op: "==", left, right: this.parseRelational() };
      } else if (this.matchOp("!=")) {
        left = { type: "binary", op: "!=", left, right: this.parseRelational() };
      } else {
        break;
      }
    }
    return left;
  }

  private parseRelational(): Expr {
    let left = this.parseAdditive();
    while (true) {
      if (this.matchOp("<=")) {
        left = { type: "binary", op: "<=", left, right: this.parseAdditive() };
      } else if (this.matchOp(">=")) {
        left = { type: "binary", op: ">=", left, right: this.parseAdditive() };
      } else if (this.matchOp("<")) {
        left = { type: "binary", op: "<", left, right: this.parseAdditive() };
      } else if (this.matchOp(">")) {
        left = { type: "binary", op: ">", left, right: this.parseAdditive() };
      } else {
        break;
      }
    }
    return left;
  }

  private parseAdditive(): Expr {
    let left = this.parseMultiplicative();
    while (true) {
      if (this.matchOp("+")) {
        left = { type: "binary", op: "+", left, right: this.parseMultiplicative() };
      } else if (this.matchOp("-")) {
        left = { type: "binary", op: "-", left, right: this.parseMultiplicative() };
      } else {
        break;
      }
    }
    return left;
  }

  private parseMultiplicative(): Expr {
    let left = this.parseUnary();
    while (true) {
      if (this.matchOp("*")) {
        left = { type: "binary", op: "*", left, right: this.parseUnary() };
      } else if (this.matchOp("/")) {
        left = { type: "binary", op: "/", left, right: this.parseUnary() };
      } else if (this.matchOp("%")) {
        left = { type: "binary", op: "%", left, right: this.parseUnary() };
      } else {
        break;
      }
    }
    return left;
  }

  private parseUnary(): Expr {
    if (this.matchOp("-")) {
      return this.withDepth(() => ({ type: "unary", op: "-", arg: this.parseUnary() }));
    }
    if (this.matchOp("+")) {
      return this.withDepth(() => ({ type: "unary", op: "+", arg: this.parseUnary() }));
    }
    if (this.matchOp("!")) {
      return this.withDepth(() => ({ type: "unary", op: "!", arg: this.parseUnary() }));
    }
    return this.parsePrimary();
  }

  private parsePrimary(): Expr {
    const tok = this.peek();
    if (tok.kind === "num" || tok.kind === "str") {
      this.consume();
      return { type: "lit", value: tok.value };
    }

    if (this.matchPunct("(")) {
      return this.withDepth(() => {
        const inner = this.parseTernary();
        if (!this.matchPunct(")")) {
          throw new CalcError(`Expected ')' at position ${this.peek().pos}`);
        }
        return inner;
      });
    }

    if (tok.kind === "ident") {
      this.consume();
      if (tok.value === "true") return { type: "lit", value: true };
      if (tok.value === "false") return { type: "lit", value: false };

      if (this.matchPunct("(")) {
        if (!ALLOWED_FUNCTIONS.has(tok.value)) {
          throw new CalcError(`Disallowed function '${tok.value}' at position ${tok.pos}`);
        }
        return this.withDepth(() => {
          const args: Expr[] = [];
          if (!this.matchPunct(")")) {
            do {
              if (args.length >= MAX_CALL_ARGS) {
                throw new CalcError(`Too many arguments to '${tok.value}' (max ${MAX_CALL_ARGS})`);
              }
              args.push(this.parseTernary());
            } while (this.matchPunct(","));
            if (!this.matchPunct(")")) {
              throw new CalcError(`Expected ')' after arguments to '${tok.value}'`);
            }
          }
          return { type: "call", name: tok.value, args };
        });
      }

      const parts = [tok.value];
      while (this.matchPunct(".")) {
        const seg = this.peek();
        if (seg.kind !== "ident") {
          throw new CalcError(`Expected property identifier after '.' at position ${seg.pos}`);
        }
        this.consume();
        parts.push(seg.value);
      }

      for (const part of parts) {
        if (CALC_FORBIDDEN_IDENTS.has(part)) {
          throw new CalcError(`Forbidden identifier '${part}'`);
        }
      }
      if (!ALLOWED_ROOTS.has(parts[0]!) || parts.length < 2) {
        throw new CalcError(
          `Unknown reference '${parts.join(".")}' (expected form.<field> or selected.<tableId>.<field>)`
        );
      }
      if (parts[0] === "selected" && parts.length < 3) {
        throw new CalcError(`Reference '${parts.join(".")}' must be selected.<tableId>.<field>`);
      }
      return { type: "path", parts };
    }

    throw new CalcError(`Unexpected token at position ${tok.pos}`);
  }
}

export function finiteOrZero(n: number): number {
  if (!Number.isFinite(n)) return 0;
  return Object.is(n, -0) ? 0 : n;
}

function isNumericScalar(val: CalcScalar): boolean {
  if (typeof val === "number") return Number.isFinite(val);
  if (typeof val === "boolean") return true;
  const cleaned = val.trim().replace(/[$,_\s]/g, "");
  if (cleaned === "") return true;
  return Number.isFinite(Number(cleaned));
}

export function toFiniteNumber(val: CalcScalar | undefined): number {
  if (typeof val === "number") return finiteOrZero(val);
  if (typeof val === "boolean") return val ? 1 : 0;
  if (typeof val === "string") {
    const cleaned = val.trim().replace(/[$,_\s]/g, "");
    if (cleaned === "") return 0;
    return finiteOrZero(Number(cleaned));
  }
  return 0;
}

export function fmtUsd(value: CalcScalar, decimals?: number): string {
  const num = toFiniteNumber(value);
  if (!Number.isFinite(num) || num === 0) return "$0";
  const neg = num < 0;
  const abs = Math.abs(num);
  const digits =
    decimals !== undefined
      ? Math.max(0, Math.min(4, Math.trunc(decimals)))
      : Math.abs(abs - Math.round(abs)) < 1e-6
        ? 0
        : 2;
  const formatted = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(abs);
  return `${neg ? "-" : ""}$${formatted}`;
}

export function resolveSafePath(parts: string[], ctx: CalcContext): CalcScalar | undefined {
  for (const part of parts) {
    if (CALC_FORBIDDEN_IDENTS.has(part)) return undefined;
  }
  const root = parts[0];
  if (root === "form" && parts.length === 2) {
    const key = parts[1]!;
    if (!ctx.form || typeof ctx.form !== "object") return undefined;
    return Object.hasOwn(ctx.form, key) ? ctx.form[key] : undefined;
  }
  if (root === "selected" && parts.length === 3) {
    const tableId = parts[1]!;
    const field = parts[2]!;
    if (!ctx.selected || typeof ctx.selected !== "object") return undefined;
    if (!Object.hasOwn(ctx.selected, tableId)) return undefined;
    const row = ctx.selected[tableId];
    if (!row || typeof row !== "object") return undefined;
    return Object.hasOwn(row, field) ? row[field] : undefined;
  }
  return undefined;
}

function isTruthy(val: CalcScalar | undefined): boolean {
  if (typeof val === "boolean") return val;
  if (typeof val === "number") return Number.isFinite(val) && val !== 0;
  if (typeof val === "string") {
    const low = val.trim().toLowerCase();
    return low !== "" && low !== "false" && low !== "0";
  }
  return false;
}

function evalAst(node: Expr, ctx: CalcContext, depth = 0): CalcScalar {
  if (depth > MAX_EVAL_DEPTH) {
    throw new CalcError(`Expression evaluation exceeds max depth (${MAX_EVAL_DEPTH})`);
  }
  switch (node.type) {
    case "lit":
      return typeof node.value === "number" ? finiteOrZero(node.value) : node.value;
    case "path": {
      const resolved = resolveSafePath(node.parts, ctx);
      if (resolved === undefined) return 0;
      return typeof resolved === "number" ? finiteOrZero(resolved) : resolved;
    }
    case "unary": {
      const val = evalAst(node.arg, ctx, depth + 1);
      if (node.op === "-") return finiteOrZero(-toFiniteNumber(val));
      if (node.op === "+") return toFiniteNumber(val);
      return !isTruthy(val);
    }
    case "ternary":
      return isTruthy(evalAst(node.cond, ctx, depth + 1))
        ? evalAst(node.whenTrue, ctx, depth + 1)
        : evalAst(node.whenFalse, ctx, depth + 1);
    case "binary": {
      if (node.op === "&&") {
        const l = evalAst(node.left, ctx, depth + 1);
        return isTruthy(l) ? evalAst(node.right, ctx, depth + 1) : l;
      }
      if (node.op === "||") {
        const l = evalAst(node.left, ctx, depth + 1);
        return isTruthy(l) ? l : evalAst(node.right, ctx, depth + 1);
      }
      const left = evalAst(node.left, ctx, depth + 1);
      const right = evalAst(node.right, ctx, depth + 1);
      switch (node.op) {
        case "+":
          if (isNumericScalar(left) && isNumericScalar(right)) {
            return finiteOrZero(toFiniteNumber(left) + toFiniteNumber(right));
          }
          return String(left) + String(right);
        case "-":
          return finiteOrZero(toFiniteNumber(left) - toFiniteNumber(right));
        case "*":
          return finiteOrZero(toFiniteNumber(left) * toFiniteNumber(right));
        case "/": {
          const denom = toFiniteNumber(right);
          return denom === 0 ? 0 : finiteOrZero(toFiniteNumber(left) / denom);
        }
        case "%": {
          const denom = toFiniteNumber(right);
          return denom === 0 ? 0 : finiteOrZero(toFiniteNumber(left) % denom);
        }
        case "==":
          if (
            (typeof left === "number" && isNumericScalar(right)) ||
            (typeof right === "number" && isNumericScalar(left))
          ) {
            return toFiniteNumber(left) === toFiniteNumber(right);
          }
          return String(left) === String(right);
        case "!=":
          if (
            (typeof left === "number" && isNumericScalar(right)) ||
            (typeof right === "number" && isNumericScalar(left))
          ) {
            return toFiniteNumber(left) !== toFiniteNumber(right);
          }
          return String(left) !== String(right);
        case "<":
          return toFiniteNumber(left) < toFiniteNumber(right);
        case "<=":
          return toFiniteNumber(left) <= toFiniteNumber(right);
        case ">":
          return toFiniteNumber(left) > toFiniteNumber(right);
        case ">=":
          return toFiniteNumber(left) >= toFiniteNumber(right);
        default:
          throw new CalcError(`Unsupported operator '${node.op}'`);
      }
    }
    case "call": {
      const vals = node.args.map((a) => evalAst(a, ctx, depth + 1));
      switch (node.name) {
        case "min": {
          if (vals.length === 0) throw new CalcError("min() requires at least 1 argument");
          let best = toFiniteNumber(vals[0]);
          for (let i = 1; i < vals.length; i++) {
            const candidate = toFiniteNumber(vals[i]);
            if (candidate < best) best = candidate;
          }
          return finiteOrZero(best);
        }
        case "max": {
          if (vals.length === 0) throw new CalcError("max() requires at least 1 argument");
          let best = toFiniteNumber(vals[0]);
          for (let i = 1; i < vals.length; i++) {
            const candidate = toFiniteNumber(vals[i]);
            if (candidate > best) best = candidate;
          }
          return finiteOrZero(best);
        }
        case "round": {
          if (vals.length < 1 || vals.length > 2) {
            throw new CalcError("round(x[, decimals]) takes 1 or 2 args");
          }
          const x = toFiniteNumber(vals[0]);
          const d = vals.length === 2 ? Math.max(0, Math.min(8, Math.trunc(toFiniteNumber(vals[1])))) : 0;
          const factor = 10 ** d;
          const scaled = x * factor;
          if (!Number.isFinite(scaled)) return x;
          return finiteOrZero(Math.round(scaled) / factor);
        }
        case "floor": {
          if (vals.length !== 1) throw new CalcError("floor(x) takes 1 arg");
          return finiteOrZero(Math.floor(toFiniteNumber(vals[0])));
        }
        case "ceil": {
          if (vals.length !== 1) throw new CalcError("ceil(x) takes 1 arg");
          return finiteOrZero(Math.ceil(toFiniteNumber(vals[0])));
        }
        case "abs": {
          if (vals.length !== 1) throw new CalcError("abs(x) takes 1 arg");
          return finiteOrZero(Math.abs(toFiniteNumber(vals[0])));
        }
        case "clamp": {
          if (vals.length !== 3) throw new CalcError("clamp(x, lo, hi) takes 3 args");
          const x = toFiniteNumber(vals[0]);
          const a = toFiniteNumber(vals[1]);
          const b = toFiniteNumber(vals[2]);
          const lo = Math.min(a, b);
          const hi = Math.max(a, b);
          return finiteOrZero(Math.min(hi, Math.max(lo, x)));
        }
        case "fmt_usd": {
          if (vals.length < 1 || vals.length > 2) {
            throw new CalcError("fmt_usd(x[, decimals]) takes 1 or 2 args");
          }
          const dec = vals.length === 2 ? toFiniteNumber(vals[1]) : undefined;
          return fmtUsd(vals[0]!, dec);
        }
        default:
          throw new CalcError(`Disallowed function '${node.name}'`);
      }
    }
  }
}

export function validateCalc(expr: string): void {
  if (typeof expr !== "string" || !expr.trim()) {
    throw new CalcError("calc expression must be a non-empty string");
  }
  const tokens = tokenize(expr);
  new Parser(tokens).parse();
}

export function evaluateCalc(expr: string, ctx: CalcContext): CalcScalar {
  if (typeof expr !== "string" || !expr.trim()) {
    throw new CalcError("calc expression must be a non-empty string");
  }
  const tokens = tokenize(expr);
  const ast = new Parser(tokens).parse();
  return evalAst(ast, ctx, 0);
}
