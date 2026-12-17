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

class Scanner {
  private pos = 0;

  constructor(private readonly input: string) {}

  private scanNumber(): Token {
    const pos = this.pos;
    while (this.pos < this.input.length && /[0-9]/.test(this.input[this.pos])) this.pos++;
    if (this.input[this.pos] === ".") {
      this.pos++;
      while (this.pos < this.input.length && /[0-9]/.test(this.input[this.pos])) this.pos++;
    }
    const raw = this.input.slice(pos, this.pos);
    const value = Number(raw);
    if (!Number.isFinite(value)) {
      throw new CalcError(`Invalid number literal '${raw}' at position ${pos}`);
    }
    return { kind: "num", value, pos };
  }

  private scanString(): Token {
    const pos = this.pos;
    const quote = this.input[this.pos++];
    let value = "";
    while (this.pos < this.input.length) {
      const ch = this.input[this.pos++];
      if (ch === quote) return { kind: "str", value, pos };
      if (ch !== "\\") {
        value += ch;
        continue;
      }
      if (this.pos >= this.input.length) {
        throw new CalcError(`Unterminated escape in string at position ${pos}`);
      }
      const next = this.input[this.pos++];
      value += next === "n" ? "\n" : next === "t" ? "\t" : next;
    }
    throw new CalcError(`Unterminated string literal at position ${pos}`);
  }

  private scanIdent(): Token {
    const pos = this.pos++;
    while (this.pos < this.input.length && /[A-Za-z0-9_]/.test(this.input[this.pos])) this.pos++;
    return { kind: "ident", value: this.input.slice(pos, this.pos), pos };
  }

  private scanOperator(): Token {
    const pos = this.pos;
    const pair = this.input.slice(pos, pos + 2);
    const value = TWO_CHAR_OPS.has(pair) ? pair : this.input[pos];
    this.pos += value.length;
    if (PUNCT_CHARS.has(value)) return { kind: "punct", value, pos };
    if (value.length === 2 || ONE_CHAR_OPS.has(value)) return { kind: "op", value, pos };
    throw new CalcError(`Unexpected character '${value}' at position ${pos}`);
  }

  private scanToken(ch: string): Token {
    if (/[0-9]/.test(ch) || (ch === "." && /[0-9]/.test(this.input[this.pos + 1]))) {
      return this.scanNumber();
    }
    if (ch === "'" || ch === '"') return this.scanString();
    if (/[A-Za-z_]/.test(ch)) return this.scanIdent();
    return this.scanOperator();
  }

  tokenize(): Token[] {
    if (this.input.length > MAX_CALC_LENGTH) {
      throw new CalcError(`calc expression exceeds max length (${MAX_CALC_LENGTH})`);
    }
    const tokens: Token[] = [];
    while (this.pos < this.input.length) {
      const ch = this.input[this.pos];
      if (/[ \t\n\r]/.test(ch)) {
        this.pos++;
        continue;
      }
      const token = this.scanToken(ch);
      if (tokens.length >= MAX_CALC_TOKENS) {
        throw new CalcError(`calc expression exceeds max token count (${MAX_CALC_TOKENS})`);
      }
      tokens.push(token);
    }
    tokens.push({ kind: "eof", pos: this.pos });
    return tokens;
  }
}

type Expr =
  | { type: "lit"; value: CalcScalar }
  | { type: "path"; parts: string[] }
  | { type: "call"; name: string; args: Expr[] }
  | { type: "unary"; op: string; arg: Expr }
  | { type: "binary"; op: string; left: Expr; right: Expr }
  | { type: "ternary"; cond: Expr; whenTrue: Expr; whenFalse: Expr };

const ALLOWED_FUNCTIONS = new Set(["min", "max", "round", "floor", "ceil", "abs", "clamp", "fmt_usd"]);

const PRECEDENCE = [
  ["||"], ["&&"], ["==", "!="], ["<=", ">=", "<", ">"], ["+", "-"], ["*", "/", "%"],
];

class Parser {
  private idx = 0;
  private depth = 0;

  constructor(private readonly tokens: Token[]) {}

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
    const cond = this.parseBinary(0);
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

  private parseBinary(level: number): Expr {
    const operators = PRECEDENCE[level];
    if (!operators) return this.parseUnary();
    let left = this.parseBinary(level + 1);
    while (true) {
      const tok = this.peek();
      if (tok.kind !== "op" || !operators.includes(tok.value)) return left;
      this.consume();
      const right = this.parseBinary(level + 1);
      left = { type: "binary", op: tok.value, left, right };
    }
  }

  private parseUnary(): Expr {
    const tok = this.peek();
    if (tok.kind !== "op" || !["-", "+", "!"].includes(tok.value)) return this.parsePrimary();
    this.consume();
    return this.withDepth(() => ({ type: "unary", op: tok.value, arg: this.parseUnary() }));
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
        return this.withDepth(() => this.parseCall(tok.value));
      }
      return this.parsePath(tok.value);
    }
    throw new CalcError(`Unexpected token at position ${tok.pos}`);
  }

  private parseCall(name: string): Expr {
    const args: Expr[] = [];
    if (!this.matchPunct(")")) {
      do {
        if (args.length >= MAX_CALL_ARGS) {
          throw new CalcError(`Too many arguments to '${name}' (max ${MAX_CALL_ARGS})`);
        }
        args.push(this.parseTernary());
      } while (this.matchPunct(","));
      if (!this.matchPunct(")")) {
        throw new CalcError(`Expected ')' after arguments to '${name}'`);
      }
    }
    return { type: "call", name, args };
  }

  private parsePath(root: string): Expr {
    const parts = [root];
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

function ownValue<T>(obj: Record<string, T> | undefined, key: string): T | undefined {
  if (!obj || typeof obj !== "object" || !Object.hasOwn(obj, key)) return undefined;
  return obj[key];
}

export function resolveSafePath(parts: string[], ctx: CalcContext): CalcScalar | undefined {
  for (const part of parts) {
    if (CALC_FORBIDDEN_IDENTS.has(part)) return undefined;
  }
  const [root, key, field] = parts;
  if (root === "form" && parts.length === 2) return ownValue(ctx.form, key);
  if (root === "selected" && parts.length === 3) return ownValue(ownValue(ctx.selected, key), field);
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

function equalScalars(left: CalcScalar, right: CalcScalar): boolean {
  if (
    (typeof left === "number" && isNumericScalar(right)) ||
    (typeof right === "number" && isNumericScalar(left))
  ) {
    return toFiniteNumber(left) === toFiniteNumber(right);
  }
  return String(left) === String(right);
}

const OPERATORS: Record<string, (a: number, b: number) => number | boolean> = {
  "+": (a, b) => a + b,
  "-": (a, b) => a - b,
  "*": (a, b) => a * b,
  "/": (a, b) => b === 0 ? 0 : a / b,
  "%": (a, b) => b === 0 ? 0 : a % b,
  "<": (a, b) => a < b,
  "<=": (a, b) => a <= b,
  ">": (a, b) => a > b,
  ">=": (a, b) => a >= b,
};

function applyBinary(op: string, left: CalcScalar, right: CalcScalar): CalcScalar {
  if (op === "==" || op === "!=") {
    const equal = equalScalars(left, right);
    return op === "==" ? equal : !equal;
  }
  if (op === "+" && !(isNumericScalar(left) && isNumericScalar(right))) {
    return String(left) + String(right);
  }
  if (!Object.hasOwn(OPERATORS, op)) throw new CalcError(`Unsupported operator '${op}'`);
  const result = OPERATORS[op](toFiniteNumber(left), toFiniteNumber(right));
  return typeof result === "number" ? finiteOrZero(result) : result;
}

function extreme(name: "min" | "max", vals: CalcScalar[]): number {
  if (!vals.length) throw new CalcError(`${name}() requires at least 1 argument`);
  const choose = name === "min" ? Math.min : Math.max;
  let best = toFiniteNumber(vals[0]);
  for (let i = 1; i < vals.length; i++) best = choose(best, toFiniteNumber(vals[i]));
  return finiteOrZero(best);
}

function roundValue(vals: CalcScalar[]): number {
  if (vals.length < 1 || vals.length > 2) throw new CalcError("round(x[, decimals]) takes 1 or 2 args");
  const x = toFiniteNumber(vals[0]);
  const digits = Math.max(0, Math.min(8, Math.trunc(toFiniteNumber(vals[1]))));
  const factor = 10 ** digits;
  const scaled = x * factor;
  return Number.isFinite(scaled) ? finiteOrZero(Math.round(scaled) / factor) : x;
}

function applyCall(name: string, vals: CalcScalar[]): CalcScalar {
  switch (name) {
    case "min":
    case "max":
      return extreme(name, vals);
    case "round":
      return roundValue(vals);
    case "floor":
    case "ceil":
    case "abs":
      if (vals.length !== 1) throw new CalcError(`${name}(x) takes 1 arg`);
      return finiteOrZero(Math[name](toFiniteNumber(vals[0])));
    case "clamp": {
      if (vals.length !== 3) throw new CalcError("clamp(x, lo, hi) takes 3 args");
      const [x, a, b] = vals.map(toFiniteNumber);
      const lo = Math.min(a, b);
      const hi = Math.max(a, b);
      return finiteOrZero(Math.min(hi, Math.max(lo, x)));
    }
    case "fmt_usd":
      if (vals.length < 1 || vals.length > 2) {
        throw new CalcError("fmt_usd(x[, decimals]) takes 1 or 2 args");
      }
      return fmtUsd(vals[0], vals.length === 2 ? toFiniteNumber(vals[1]) : undefined);
    default:
      throw new CalcError(`Disallowed function '${name}'`);
  }
}

function scalarValue(value: CalcScalar | undefined): CalcScalar {
  if (value === undefined) return 0;
  return typeof value === "number" ? finiteOrZero(value) : value;
}

function applyUnary(op: string, value: CalcScalar): CalcScalar {
  if (op === "-") return finiteOrZero(-toFiniteNumber(value));
  if (op === "+") return toFiniteNumber(value);
  return !isTruthy(value);
}

function evalAst(node: Expr, ctx: CalcContext, depth = 0): CalcScalar {
  if (depth > MAX_EVAL_DEPTH) {
    throw new CalcError(`Expression evaluation exceeds max depth (${MAX_EVAL_DEPTH})`);
  }
  switch (node.type) {
    case "lit":
      return scalarValue(node.value);
    case "path":
      return scalarValue(resolveSafePath(node.parts, ctx));
    case "unary":
      return applyUnary(node.op, evalAst(node.arg, ctx, depth + 1));
    case "ternary": {
      const cond = evalAst(node.cond, ctx, depth + 1);
      return evalAst(isTruthy(cond) ? node.whenTrue : node.whenFalse, ctx, depth + 1);
    }
    case "binary": {
      const left = evalAst(node.left, ctx, depth + 1);
      if (node.op === "&&") return isTruthy(left) ? evalAst(node.right, ctx, depth + 1) : left;
      if (node.op === "||") return isTruthy(left) ? left : evalAst(node.right, ctx, depth + 1);
      return applyBinary(node.op, left, evalAst(node.right, ctx, depth + 1));
    }
    case "call":
      return applyCall(node.name, node.args.map((arg) => evalAst(arg, ctx, depth + 1)));
  }
}

function parseCalc(expr: string): Expr {
  if (typeof expr !== "string" || !expr.trim()) {
    throw new CalcError("calc expression must be a non-empty string");
  }
  return new Parser(new Scanner(expr).tokenize()).parse();
}

export function validateCalc(expr: string): void {
  parseCalc(expr);
}

export function evaluateCalc(expr: string, ctx: CalcContext): CalcScalar {
  return evalAst(parseCalc(expr), ctx);
}
