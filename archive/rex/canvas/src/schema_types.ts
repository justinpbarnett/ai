export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";
export type ThemeName = "pattern26" | "slate";
export type Scalar = string | number | boolean;

export type BusState = "working" | "done" | "blocked" | "error" | "info" | "steer";
export type BusPolicy = "steer" | "enqueue";

export type RexAction =
  | {
      type: "rex_bus";
      to: string;
      state: BusState;
      summary: string;
      body?: string;
      task_id?: string;
      needs_decision?: string;
      artifacts?: string[];
      reply_to?: number;
      policy?: BusPolicy;
    }
  | {
      type: "open_url";
      url: string;
    }
  | {
      type: "set_form";
      values: Record<string, Scalar>;
    }
  | {
      type: "reload";
    };

export interface TableColumnSpec {
  key: string;
  label: string;
  width?: number;
  align?: "left" | "right";
  hide_narrow?: boolean;
}

export interface SelectOptionSpec {
  label: string;
  value: string;
}

export interface DiffFileSpec {
  path: string;
  diff: string;
  status?: string;
  added?: number;
  removed?: number;
  filetype?: string;
}

export type RexNode =
  | { type: "row"; gap?: number; children: RexNode[] }
  | { type: "column"; gap?: number; flex?: number; children: RexNode[] }
  | {
      type: "card";
      title?: string;
      subtitle?: string;
      tone?: Tone;
      gap?: number;
      interpolate?: boolean;
      children: RexNode[];
    }
  | {
      type: "kpi";
      label: string;
      value?: string | number;
      delta?: string;
      tone?: Tone;
      calc?: string;
      format?: "usd" | "number" | "pct" | "text";
      interpolate?: boolean;
    }
  | { type: "text"; content: string; tone?: Tone; bold?: boolean; dim?: boolean; interpolate?: boolean }
  | { type: "markdown"; content: string; conceal?: boolean; interpolate?: boolean }
  | {
      type: "diff";
      diff: string;
      title?: string;
      filetype?: string;
      view?: "unified" | "split";
      show_line_numbers?: boolean;
      filter_file?: string;
    }
  | {
      type: "diff_files";
      id?: string;
      title?: string;
      diff?: string;
      files?: DiffFileSpec[];
      show_line_numbers?: boolean;
      bind_form?: string;
      max_rows?: number;
    }
  | {
      type: "table";
      id: string;
      title?: string;
      columns: TableColumnSpec[];
      rows: Record<string, Scalar>[];
      max_rows?: number;
      selectable?: boolean;
    }
  | { type: "input"; name: string; label?: string; placeholder?: string; value?: string }
  | { type: "toggle"; name: string; label: string; default_value?: boolean }
  | { type: "select"; name: string; label?: string; options: SelectOptionSpec[] }
  | { type: "button"; label: string; tone?: Tone; action: RexAction };

export interface RexTabSpec {
  id: string;
  label: string;
  badge?: string;
  body: RexNode[];
}

export interface BadgeSpec {
  text: string;
  tone: Tone;
}

export interface RexCanvasSpec {
  title: string;
  canvas_id?: string;
  view?: string;
  comments_to?: string;
  subtitle?: string;
  badge?: BadgeSpec;
  theme?: ThemeName;
  footer?: string;
  initial_form: Record<string, Scalar>;
  tabs?: RexTabSpec[];
  body?: RexNode[];
}

export type SchemaValidationResult =
  | { ok: true; spec: RexCanvasSpec }
  | { ok: false; errors: string[] };
