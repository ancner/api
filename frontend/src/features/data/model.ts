/**
 * Friendly data-model layer on top of the strict backend `definition` contract.
 *
 * Users think in "fields" (name, type, required, unique, shown in list); the backend
 * wants JSON-pointer rules, dedup pointers and projections. This module converts both
 * ways and builds/validates record payloads, without changing the backend contract.
 */
import type { StateNames } from './routes';
import type { DataType } from './contracts';

export type FieldKind = 'text' | 'longtext' | 'number' | 'boolean' | 'json';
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
  longtext: '长文本',
  number: '数字',
  boolean: '是/否',
  json: 'JSON',
};
/** Short text is capped here; anything longer is a long-text field. */
export const TEXT_MAX = 1000;
export const LONGTEXT_DEFAULT = 10000;
/** JSON/long text cannot be shown in the list (projections must be short scalars). */
export const listable = (kind: FieldKind) =>
  kind !== 'json' && kind !== 'longtext';
/** Backend value kinds for each field kind. */
const kindsOf = (kind: FieldKind): string[] =>
  kind === 'text' || kind === 'longtext'
    ? ['string']
    : kind === 'json'
      ? ['object', 'array']
      : [kind];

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

/** Names the platform fills itself (ADR-047); a model's own fields may not reuse them. */
export const reservedFields = [
  'id',
  'status',
  'created_at',
  'updated_at',
  'claim_count',
  'version',
] as const;

export function validateDraft(draft: ModelDraft): string | undefined {
  if (draft.fields.length === 0) return '请至少添加一个字段。';
  if (draft.fields.length > MAX_FIELDS) return `字段最多${MAX_FIELDS}个。`;
  const seen = new Set<string>();
  for (const [index, field] of draft.fields.entries()) {
    if (!fieldKeyPattern.test(field.key))
      return `第${index + 1}个字段标识无效：需以小写字母开头，只含小写字母、数字、下划线（最长64位）。`;
    if (seen.has(field.key)) return `字段标识“${field.key}”重复。`;
    if ((reservedFields as readonly string[]).includes(field.key))
      return `“${field.key}”是平台保留字段（${reservedFields.join('、')}），请换一个字段标识。`;
    seen.add(field.key);
    if (
      field.kind === 'text' &&
      !(field.maxLength >= 1 && field.maxLength <= TEXT_MAX)
    )
      return `字段“${field.key}”的最大长度须为1至${TEXT_MAX}；更长的内容请选“长文本”。`;
    if (
      field.kind === 'longtext' &&
      !(field.maxLength > TEXT_MAX && field.maxLength <= 65536)
    )
      return `长文本字段“${field.key}”的最大长度须为${TEXT_MAX + 1}至65536。`;
    if (field.kind === 'json' && (field.show || field.unique))
      return `JSON 字段“${field.key}”不能在列表显示或用于去重（只能在详情里查看）。`;
    if (field.kind === 'longtext' && field.show)
      return `长文本字段“${field.key}”不能在列表显示（列表只显示短内容）。`;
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
      kinds: kindsOf(f.kind),
      required: f.required,
      min_length: 0,
      max_length:
        f.kind === 'text' || f.kind === 'longtext' ? f.maxLength : 65536,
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
  kind: FieldKind | 'mixed';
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
    const structured =
      kinds.length === 2 && kinds.includes('object') && kinds.includes('array');
    const kind: FieldKind | 'mixed' =
      only === 'string'
        ? rule.max_length > TEXT_MAX
          ? 'longtext'
          : 'text'
        : only === 'number'
          ? 'number'
          : only === 'boolean'
            ? 'boolean'
            : structured
              ? 'json'
              : 'mixed';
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
    columns.every((c) => c.kind !== 'mixed' && /^\/[^/~]+$/.test(c.pointer))
  );
}

/** Back-convert a type into designer state (clone / draft edit); undefined if not expressible. */
export function fromType(type: DataType): ModelDraft | undefined {
  if (!supportsForm(type)) return undefined;
  const fields: ModelField[] = [];
  for (const c of typeColumns(type)) {
    const key = c.pointer.slice(1);
    if (!fieldKeyPattern.test(key) || c.kind === 'mixed') return undefined;
    fields.push({
      key,
      kind: c.kind,
      required: c.required,
      unique: c.unique,
      show: c.shown,
      maxLength: c.kind === 'text' || c.kind === 'longtext' ? c.maxLength : 255,
    });
  }
  return { fields, dedup: type.definition.mode, scope: type.definition.scope };
}

export type FormValues = Record<string, string | boolean>;
export type PayloadValue =
  | string
  | number
  | boolean
  | null
  | PayloadValue[]
  | { [key: string]: PayloadValue };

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
    if (column.kind === 'json') {
      try {
        const parsed = JSON.parse(text) as PayloadValue;
        if (parsed === null || typeof parsed !== 'object')
          errors[column.key] = '请输入 JSON 对象或数组';
        else payload[name] = parsed;
      } catch {
        errors[column.key] = 'JSON 格式不正确';
      }
    } else if (column.kind === 'number') {
      const number = Number(text.trim());
      if (!Number.isFinite(number)) errors[column.key] = '请输入数字';
      else if (Number.isInteger(number) && !Number.isSafeInteger(number))
        errors[column.key] = '数字过大，请改用文本类型';
      else payload[name] = number;
    } else if (column.kind === 'longtext' && text.length > column.maxLength)
      errors[column.key] = `不能超过${column.maxLength}个字符`;
    else payload[name] = text;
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
            : typeof value === 'object'
              ? JSON.stringify(value)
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

// ---------------------------------------------------------------- API usage examples

/** Illustrative payload for a type, built from its declared fields. */
export function samplePayload(type: DataType): Record<string, PayloadValue> {
  const sample: Record<string, PayloadValue> = {};
  for (const c of typeColumns(type)) {
    if (!/^\/[^/~]+$/.test(c.pointer)) continue;
    const name = c.pointer.slice(1);
    sample[name] =
      c.kind === 'number'
        ? 1
        : c.kind === 'boolean'
          ? true
          : c.kind === 'json'
            ? { key: 'value' }
            : c.kind === 'longtext'
              ? `示例${name}（较长内容）`
              : `示例${name}`;
  }
  return sample;
}

export type ApiExamples = { curl: string; python: string; javascript: string };
/** A bound route method, e.g. "create" or "updateState". */
export type ApiOperation = string;
/** How the caller proves who it is: nothing (public), a model access key, or an API token. */
export type ApiAuth = 'none' | 'key' | 'member';

const credentialName = { key: '你的访问密钥', member: '你的API令牌' } as const;

function call(
  url: string,
  body: Record<string, unknown>,
  auth: ApiAuth,
  note: string,
): ApiExamples {
  const json = JSON.stringify(body, null, 2);
  const credential = auth === 'none' ? undefined : credentialName[auth];
  const indent = (text: string, spaces: number) =>
    text
      .split('\n')
      .map((line, i) => (i === 0 ? line : ' '.repeat(spaces) + line))
      .join('\n');
  return {
    curl: `# ${note}
curl -X POST '${url}' \\
${credential ? `  -H 'Authorization: Bearer ${credential}' \\\n` : ''}  -H 'Content-Type: application/json' \\
  -d '${json}'`,
    python: `import requests

# ${note}
resp = requests.post(
    "${url}",
${credential ? `    headers={"Authorization": "Bearer ${credential}"},\n` : ''}    json=${indent(json, 4)},
    timeout=10,
)
print(resp.status_code, resp.json())`,
    javascript: `// ${note}
const resp = await fetch("${url}", {
  method: "POST",
  headers: {
${credential ? `    Authorization: "Bearer ${credential}",\n` : ''}    "Content-Type": "application/json",
  },
  body: JSON.stringify(${indent(json, 2)}),
});
console.log(resp.status, await resp.json());`,
  };
}

const methodNotes: Record<string, string> = {
  create: '新增一条；成功返回 {"code":201,"message":"success","id":编号}',
  batchCreate:
    '一次新增多条（最多 100 条）；返回 ids（成功的编号）和 errors（失败的序号与原因）',
  get: '按编号取一条完整数据；返回 data：保留字段与各字段键值平铺在一起',
  list: '分页查询（page、page_size ≤ 100，可选 status、created_from、created_to）；返回 items 与 total',
  count: '统计条数（可选 status、created_from、created_to）',
  schema:
    '返回该路由可用的方法、保留字段、状态列表和模型的字段；不带 model 时列出路由下所有模型',
  stateStats: '各状态的条数',
  updateState:
    '把某条数据改为指定状态。领取者只能把自己领到的改为 succeeded 或 unused，管理员可改任意状态',
  release: '把你领到的数据放回初始状态（可再被领取）',
  search:
    '在列表显示字段的内容里按关键字 q 搜索（不区分大小写）；其余参数同 list，返回 items 与 total',
  export:
    '按编号顺序分批导出完整数据：每批最多 limit（≤100）条；用上一批返回的 next_after 作为 after 取下一批，next_after 为 null 表示导完',
  import:
    '批量导入 items（最多 200 条，仅管理员）；默认跳过重复并汇总 created、duplicates、failed，skip_duplicates 设为 false 时重复算失败',
  batchUpdateState: '批量改状态（仅管理员，最多 100 条）',
  update:
    '局部修改字段（data 里只写要改的；值为 null 表示删除该字段）；可带 version 防止覆盖他人刚做的修改，返回新 version',
  upsert:
    '按模型的去重字段有则改、无则增（模型须“按指定字段”去重）；返回 id 和 created',
  increment: '对数字字段加减 by（可为小数或负数），返回新的 value',
  exists: '按去重字段判断数据是否已存在；返回 exists 和 id',
  delete: '按编号删除一条（仅管理员）',
  batchDelete: '按编号批量删除（仅管理员，最多 100 条）',
  clear:
    '清空该模型的全部数据（仅管理员；confirm 必须填模型代码；编号继续累加，不会重复使用）',
  claim:
    '领取一条；返回 data（id 与各字段键值），没有可领取的数据时 message 为 no_data、data 为 null。order 可选 fifo / lifo / random，不填用模型默认顺序',
};

function methodBody(
  type: DataType,
  method: string,
  hasStatus: boolean,
  states?: StateNames,
): Record<string, unknown> {
  const model = type.code;
  // The route's own names for the stored states (`unused` etc. unless renamed).
  const code = (base: keyof StateNames) => states?.[base].code ?? base;
  const sample = samplePayload(type);
  switch (method) {
    case 'create':
      return { model, data: sample };
    case 'batchCreate':
      return { model, data: [sample, sample] };
    case 'get':
      return { model, id: 1 };
    case 'list':
      return {
        model,
        page: 1,
        page_size: 20,
        ...(hasStatus ? { status: code('unused') } : {}),
      };
    case 'updateState':
      return { model, id: 1, state: code('succeeded') };
    case 'release':
      return { model, id: 1 };
    case 'batchUpdateState':
      return { model, ids: [1, 2], state: code('disabled') };
    case 'claim':
      return { model, order: 'fifo' };
    case 'search':
      return { model, q: '关键字', page: 1, page_size: 20 };
    case 'export':
      return { model, after: 0, limit: 100 };
    case 'import':
      return { model, items: [sample, sample], skip_duplicates: true };
    case 'update':
      return { model, id: 1, data: sample, version: 1 };
    case 'upsert':
      return { model, data: sample };
    case 'increment':
      return { model, id: 1, field: '数字字段名', by: 1 };
    case 'exists':
      return { model, data: sample };
    case 'delete':
      return { model, id: 1 };
    case 'batchDelete':
      return { model, ids: [1, 2] };
    case 'clear':
      return { model, confirm: type.code };
    default:
      return { model };
  }
}

/**
 * One call of a route method for a model. The route is the address, the model code travels
 * in the `model` parameter, so one client can serve every model under the route.
 */
export function openExamples(
  origin: string,
  routeCode: string,
  type: DataType,
  method: string,
  auth: ApiAuth,
  hasStatus = false,
  states?: StateNames,
  openFields: string[] = [],
): ApiExamples {
  return call(
    `${origin}/api/v1/${routeCode}/${method}`,
    {
      ...methodBody(type, method, hasStatus, states),
      // Open request fields only bucket the request for rate limiting; they are not stored.
      ...Object.fromEntries(openFields.map((name) => [name, `<${name}>`])),
    },
    auth,
    methodNotes[method] ?? method,
  );
}
