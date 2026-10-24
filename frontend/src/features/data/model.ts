/**
 * Friendly data-model layer on top of the strict backend `definition` contract.
 *
 * Users think in "fields" (name, type, required, unique, shown in list); the backend
 * wants JSON-pointer rules, dedup pointers and projections. This module converts both
 * ways and builds/validates record payloads, without changing the backend contract.
 */
import type { DataType } from './contracts';

export type FieldKind = 'text' | 'number' | 'boolean';
export type ModelField = {
  key: string;
  kind: FieldKind;
  required: boolean;
  /** participates in duplicate detection (mode "fields") */
  unique: boolean;
  /** shown as a column in the data list (backend "projection") */
  show: boolean;
  maxLength: number;
};
export type DedupChoice = 'fields' | 'content';
export type DedupScope = 'owner' | 'type';
export type ModelDraft = {
  fields: ModelField[];
  dedup: DedupChoice;
  scope: DedupScope;
};

export const MAX_FIELDS = 32;
export const MAX_SHOWN = 8;
export const MAX_UNIQUE = 8;
export const fieldKeyPattern = /^[a-z][a-z0-9_]{0,63}$/;
export const kindLabels: Record<FieldKind, string> = {
  text: '文本',
  number: '数字',
  boolean: '是/否',
};

export function newField(key = ''): ModelField {
  return {
    key,
    kind: 'text',
    required: false,
    unique: false,
    show: true,
    maxLength: 255,
  };
}

/** "name, phone  email" -> keys (duplicates dropped, invalid ones reported). */
export function parseFieldKeys(text: string): {
  keys: string[];
  invalid: string[];
} {
  const keys: string[] = [];
  const invalid: string[] = [];
  for (const raw of text.split(/[\s,，;；、]+/)) {
    const key = raw.trim().toLowerCase();
    if (!key) continue;
    if (!fieldKeyPattern.test(key)) invalid.push(raw);
    else if (!keys.includes(key)) keys.push(key);
  }
  return { keys, invalid };
}

export function validateDraft(draft: ModelDraft): string | undefined {
  if (draft.fields.length === 0) return '请至少添加一个字段。';
  if (draft.fields.length > MAX_FIELDS) return `字段最多${MAX_FIELDS}个。`;
  const seen = new Set<string>();
  for (const [index, field] of draft.fields.entries()) {
    if (!fieldKeyPattern.test(field.key))
      return `第${index + 1}个字段标识无效：需以小写字母开头，只含小写字母、数字、下划线（最长64位）。`;
    if (seen.has(field.key)) return `字段标识“${field.key}”重复。`;
    seen.add(field.key);
    if (
      field.kind === 'text' &&
      !(field.maxLength >= 1 && field.maxLength <= 65536)
    )
      return `字段“${field.key}”的最大长度须为1至65536。`;
  }
  if (draft.fields.filter((f) => f.show).length > MAX_SHOWN)
    return `列表中最多显示${MAX_SHOWN}个字段。`;
  if (draft.dedup === 'fields') {
    const unique = draft.fields.filter((f) => f.unique);
    if (unique.length === 0) return '按字段去重时，请至少勾选一个“去重”字段。';
    if (unique.length > MAX_UNIQUE) return `去重字段最多${MAX_UNIQUE}个。`;
    const optional = unique.find((f) => !f.required);
    if (optional) return `去重字段“${optional.key}”必须设为必填。`;
  }
  return undefined;
}

export function toDefinition(draft: ModelDraft) {
  const pointer = (key: string) => `/${key}`;
  return {
    mode: draft.dedup,
    scope: draft.scope,
    canonical_version: 'jcs-1' as const,
    pointers:
      draft.dedup === 'fields'
        ? draft.fields.filter((f) => f.unique).map((f) => pointer(f.key))
        : [],
    fields: draft.fields.map((f) => ({
      pointer: pointer(f.key),
      kinds: [f.kind === 'text' ? 'string' : f.kind],
      required: f.required,
      min_length: 0,
      max_length: f.kind === 'text' ? f.maxLength : 65536,
    })),
    projections: draft.fields
      .filter((f) => f.show)
      .map((f) => ({
        code: f.key,
        pointer: pointer(f.key),
        low_sensitivity: true as const,
      })),
  };
}

/** Field list for a type, derived from its definition so older types work too. */
export type TypeColumn = {
  key: string;
  pointer: string;
  kind: FieldKind | 'json';
  required: boolean;
  shown: boolean;
  unique: boolean;
  maxLength: number;
};

export function typeColumns(type: DataType): TypeColumn[] {
  const def = type.definition;
  const shown = new Map(def.projections.map((p) => [p.pointer, p.code]));
  return def.fields.map((rule) => {
    const kinds = rule.kinds.filter((k) => k !== 'null');
    const only = kinds.length === 1 ? kinds[0] : undefined;
    const kind: FieldKind | 'json' =
      only === 'string'
        ? 'text'
        : only === 'number'
          ? 'number'
          : only === 'boolean'
            ? 'boolean'
            : 'json';
    return {
      key: shown.get(rule.pointer) ?? rule.pointer.slice(1),
      pointer: rule.pointer,
      kind,
      required: rule.required,
      shown: shown.has(rule.pointer),
      unique: def.pointers.includes(rule.pointer),
      maxLength: rule.max_length,
    };
  });
}

/** True when a generated form can express every declared field (top-level scalars only). */
export function supportsForm(type: DataType): boolean {
  const columns = typeColumns(type);
  return (
    columns.length > 0 &&
    columns.every((c) => c.kind !== 'json' && /^\/[^/~]+$/.test(c.pointer))
  );
}

/** Back-convert a type into designer state (clone / draft edit); undefined if not expressible. */
export function fromType(type: DataType): ModelDraft | undefined {
  if (!supportsForm(type)) return undefined;
  const fields: ModelField[] = [];
  for (const c of typeColumns(type)) {
    const key = c.pointer.slice(1);
    if (!fieldKeyPattern.test(key) || c.kind === 'json') return undefined;
    fields.push({
      key,
      kind: c.kind,
      required: c.required,
      unique: c.unique,
      show: c.shown,
      maxLength: c.kind === 'text' ? c.maxLength : 255,
    });
  }
  return { fields, dedup: type.definition.mode, scope: type.definition.scope };
}

export type FormValues = Record<string, string | boolean>;
export type PayloadValue = string | number | boolean;

/** Build the JSON payload from form values, or return a per-field error message. */
export function buildPayload(
  columns: TypeColumn[],
  values: FormValues,
):
  | { payload: Record<string, PayloadValue> }
  | { errors: Record<string, string> } {
  const payload: Record<string, PayloadValue> = {};
  const errors: Record<string, string> = {};
  for (const column of columns) {
    const raw = values[column.key];
    const name = column.pointer.slice(1);
    if (column.kind === 'boolean') {
      if (raw === true || raw === 'true') payload[name] = true;
      else if (raw === false || raw === 'false') payload[name] = false;
      else if (column.required) errors[column.key] = '请选择';
      continue;
    }
    const text = typeof raw === 'string' ? raw : '';
    if (text.trim() === '') {
      if (column.required) errors[column.key] = '必填';
      continue;
    }
    if (column.kind === 'number') {
      const number = Number(text.trim());
      if (!Number.isFinite(number)) errors[column.key] = '请输入数字';
      else if (Number.isInteger(number) && !Number.isSafeInteger(number))
        errors[column.key] = '数字过大，请改用文本类型';
      else payload[name] = number;
    } else payload[name] = text;
  }
  return Object.keys(errors).length ? { errors } : { payload };
}

export type DesignerValue = ModelDraft & { name: string; code: string };

export const emptyDesign: DesignerValue = {
  name: '',
  code: '',
  fields: [],
  dedup: 'content',
  scope: 'type',
};

const codePattern = /^[a-z][a-z0-9_-]{2,63}$/;

export function validateDesign(
  value: DesignerValue,
  codeLocked: boolean,
): string | undefined {
  if (!value.name.trim() || Array.from(value.name).length > 100)
    return '请填写模型名称（最多100个字符）。';
  if (!codeLocked && !codePattern.test(value.code))
    return '模型代码需3至64位，以小写字母开头，只含小写字母、数字、短横线或下划线。';
  return validateDraft(value);
}

// ---------------------------------------------------------------- import parsing

const BOM = String.fromCharCode(0xfeff);

/** RFC4180-style CSV/TSV parser (quotes, doubled quotes, CRLF, embedded newlines). */
export function parseDelimited(text: string): string[][] {
  const source = text.startsWith(BOM) ? text.slice(1) : text;
  const first = source.split(/\r?\n/, 1)[0] ?? '';
  const delimiter =
    (first.match(/\t/g)?.length ?? 0) > (first.match(/,/g)?.length ?? 0)
      ? '\t'
      : ',';
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  const endRow = () => {
    row.push(cell);
    cell = '';
    if (row.some((c) => c.trim() !== '')) rows.push(row);
    row = [];
  };
  for (let i = 0; i < source.length; i++) {
    const ch = source.charAt(i);
    if (quoted) {
      if (ch === '"') {
        if (source.charAt(i + 1) === '"') {
          cell += '"';
          i++;
        } else quoted = false;
      } else cell += ch;
    } else if (ch === '"' && cell === '') quoted = true;
    else if (ch === delimiter) {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && source.charAt(i + 1) === '\n') i++;
      endRow();
    } else cell += ch;
  }
  endRow();
  return rows;
}

export type ImportRow = { line: number; values: FormValues };

/**
 * Accepts CSV/TSV with a header row (header = field keys), a JSON array of objects, or
 * JSON Lines. Unknown columns are ignored and reported.
 */
export function parseImport(
  text: string,
  columns: TypeColumn[],
): { rows: ImportRow[]; ignored: string[]; error?: string } {
  const trimmed = text.trim();
  if (!trimmed)
    return { rows: [], ignored: [], error: '请粘贴内容或选择文件。' };
  const known = new Set(columns.map((c) => c.key));
  const ignored = new Set<string>();
  const toValues = (record: Record<string, unknown>): FormValues => {
    const values: FormValues = {};
    for (const [key, value] of Object.entries(record)) {
      if (!known.has(key)) {
        ignored.add(key);
        continue;
      }
      values[key] =
        typeof value === 'boolean'
          ? value
          : value === null || value === undefined
            ? ''
            : String(value);
    }
    return values;
  };
  const isObject = (v: unknown): v is Record<string, unknown> =>
    v !== null && typeof v === 'object' && !Array.isArray(v);
  if (trimmed.startsWith('[') || trimmed.startsWith('{')) {
    try {
      const parsed: unknown = trimmed.startsWith('[')
        ? JSON.parse(trimmed)
        : trimmed
            .split(/\r?\n/)
            .filter((line) => line.trim())
            .map((line) => JSON.parse(line) as unknown);
      const list: unknown[] = Array.isArray(parsed) ? parsed : [parsed];
      if (!list.every(isObject))
        return {
          rows: [],
          ignored: [],
          error: 'JSON 内容必须是对象数组，或每行一个对象。',
        };
      return {
        rows: list.map((record, index) => ({
          line: index + 1,
          values: toValues(record as Record<string, unknown>),
        })),
        ignored: [...ignored],
      };
    } catch {
      return {
        rows: [],
        ignored: [],
        error: 'JSON 格式不正确，请检查括号和引号。',
      };
    }
  }
  const table = parseDelimited(text);
  const header = (table[0] ?? []).map((h) => h.trim().toLowerCase());
  if (!header.some((h) => known.has(h)))
    return {
      rows: [],
      ignored: [],
      error: `第一行必须是字段标识（${[...known].join('、')}）。`,
    };
  const rows = table.slice(1).map((cells, index) => ({
    line: index + 2,
    values: toValues(
      Object.fromEntries(header.map((h, i) => [h, cells[i] ?? ''])),
    ),
  }));
  return { rows, ignored: [...ignored] };
}

export function csvEscape(value: unknown): string {
  const text = value === null || value === undefined ? '' : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}
