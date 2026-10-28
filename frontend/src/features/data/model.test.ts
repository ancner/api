import { describe, expect, it } from 'vitest';
import { definitionSchema, typeSchema, type DataType } from './contracts';
import {
  buildPayload,
  csvEscape,
  fromType,
  newField,
  parseDelimited,
  parseFieldKeys,
  parseImport,
  samplePayload,
  openExamples,
  supportsForm,
  toDefinition,
  typeColumns,
  validateDraft,
  type ModelDraft,
} from './model';

const draft = (): ModelDraft => ({
  dedup: 'fields',
  scope: 'type',
  fields: [
    { ...newField('name'), required: true },
    { ...newField('phone'), required: true, unique: true },
    { ...newField('age'), kind: 'number' },
    { ...newField('vip'), kind: 'boolean', show: false },
  ],
});

function asType(value: ModelDraft): DataType {
  return typeSchema.parse({
    id: '0b0a7a62-1b0f-4b51-9d6b-0c3cb3c4a1f1',
    code: 'customer_leads',
    name: '客户线索',
    status: 'draft',
    revision: 1,
    route_id: null,
    seq_start: 1,
    next_seq: 1,
    definition: toDefinition(value),
    created_at: '2026-10-24T00:00:00+00:00',
    updated_at: '2026-10-24T00:00:00+00:00',
    frozen_at: null,
  });
}

describe('model designer', () => {
  it('generates a definition the backend contract accepts', () => {
    const definition = toDefinition(draft());
    expect(definitionSchema.safeParse(definition).success).toBe(true);
    expect(definition.mode).toBe('fields');
    expect(definition.pointers).toEqual(['/phone']);
    expect(definition.fields.map((f) => f.kinds[0])).toEqual([
      'string',
      'string',
      'number',
      'boolean',
    ]);
    expect(definition.projections.map((p) => p.code)).toEqual([
      'name',
      'phone',
      'age',
    ]);
    expect(definition.projections.every((p) => p.low_sensitivity)).toBe(true);
  });

  it('uses no dedup pointers for whole-content dedup', () => {
    const definition = toDefinition({ ...draft(), dedup: 'content' });
    expect(definition.mode).toBe('content');
    expect(definition.pointers).toEqual([]);
  });

  it('validates fields, dedup choice and display limits', () => {
    expect(validateDraft(draft())).toBeUndefined();
    expect(validateDraft({ ...draft(), fields: [] })).toMatch(/至少添加/);
    expect(
      validateDraft({ ...draft(), fields: [newField('Bad-Key')] }),
    ).toMatch(/标识无效/);
    expect(
      validateDraft({ ...draft(), fields: [newField('a'), newField('a')] }),
    ).toMatch(/重复/);
    const noUnique = draft();
    noUnique.fields = noUnique.fields.map((f) => ({ ...f, unique: false }));
    expect(validateDraft(noUnique)).toMatch(/至少勾选一个/);
    const optionalUnique = draft();
    optionalUnique.fields[1] = {
      ...optionalUnique.fields[1]!,
      required: false,
    };
    expect(validateDraft(optionalUnique)).toMatch(/必须设为必填/);
    const nine = Array.from({ length: 9 }, (_, i) => newField(`f${i}`));
    expect(
      validateDraft({ ...draft(), dedup: 'content', fields: nine }),
    ).toMatch(/最多显示8个/);
  });

  it('parses quick-add field keys', () => {
    expect(parseFieldKeys('Name, phone  phone；Email')).toEqual({
      keys: ['name', 'phone', 'email'],
      invalid: [],
    });
    expect(parseFieldKeys('ok 1bad').invalid).toEqual(['1bad']);
  });

  it('round-trips designer-made types and rejects advanced ones', () => {
    const type = asType(draft());
    expect(supportsForm(type)).toBe(true);
    const back = fromType(type);
    expect(back?.dedup).toBe('fields');
    expect(back?.fields.map((f) => [f.key, f.kind, f.unique, f.show])).toEqual([
      ['name', 'text', false, true],
      ['phone', 'text', true, true],
      ['age', 'number', false, true],
      ['vip', 'boolean', false, false],
    ]);
    const nested = typeSchema.parse({
      ...type,
      definition: {
        ...type.definition,
        fields: [
          {
            pointer: '/a/b',
            kinds: ['string'],
            required: true,
            min_length: 0,
            max_length: 10,
          },
        ],
      },
    });
    expect(supportsForm(nested)).toBe(false);
    expect(fromType(nested)).toBeUndefined();
  });
});

describe('payload building', () => {
  const columns = typeColumns(asType(draft()));

  it('coerces numbers and booleans and omits empty optional fields', () => {
    expect(
      buildPayload(columns, {
        name: '张三',
        phone: '138',
        age: '28',
        vip: 'true',
      }),
    ).toEqual({ payload: { name: '张三', phone: '138', age: 28, vip: true } });
    expect(buildPayload(columns, { name: 'a', phone: 'b' })).toEqual({
      payload: { name: 'a', phone: 'b' },
    });
  });

  it('reports required, numeric and unsafe-integer problems per field', () => {
    const result = buildPayload(columns, {
      name: ' ',
      age: 'abc',
    });
    expect('errors' in result && result.errors).toEqual({
      name: '必填',
      phone: '必填',
      age: '请输入数字',
    });
    const unsafe = buildPayload(columns, {
      name: 'a',
      phone: 'b',
      age: '12345678901234567890',
    });
    expect('errors' in unsafe && unsafe.errors.age).toMatch(/过大/);
  });
});

describe('import parsing', () => {
  const columns = typeColumns(asType(draft()));

  it('parses CSV with quotes, embedded commas/newlines and CRLF', () => {
    expect(parseDelimited('a,b\r\n"x,1","line1\nline2"\r\n')).toEqual([
      ['a', 'b'],
      ['x,1', 'line1\nline2'],
    ]);
    expect(parseDelimited('﻿a\tb\n1\t2')).toEqual([
      ['a', 'b'],
      ['1', '2'],
    ]);
    expect(parseDelimited('a,b\n"he said ""hi""",2')[1]).toEqual([
      'he said "hi"',
      '2',
    ]);
  });

  it('maps CSV rows to fields, ignoring unknown columns', () => {
    const parsed = parseImport(
      'name,phone,extra\n张三,138,x\n李四,139,y',
      columns,
    );
    expect(parsed.error).toBeUndefined();
    expect(parsed.ignored).toEqual(['extra']);
    expect(parsed.rows).toEqual([
      { line: 2, values: { name: '张三', phone: '138' } },
      { line: 3, values: { name: '李四', phone: '139' } },
    ]);
  });

  it('accepts JSON arrays and JSON lines, and explains bad input', () => {
    expect(
      parseImport('[{"name":"a","phone":"1","age":3,"vip":true}]', columns)
        .rows[0]?.values,
    ).toEqual({ name: 'a', phone: '1', age: '3', vip: true });
    expect(
      parseImport('{"name":"a"}\n{"name":"b"}', columns).rows,
    ).toHaveLength(2);
    expect(parseImport('[1,2]', columns).error).toMatch(/对象/);
    expect(parseImport('[oops', columns).error).toMatch(/JSON/);
    expect(parseImport('foo,bar\n1,2', columns).error).toMatch(/第一行/);
    expect(parseImport('  ', columns).error).toBeDefined();
  });

  it('escapes CSV cells', () => {
    expect(csvEscape('a,b')).toBe('"a,b"');
    expect(csvEscape('say "x"')).toBe('"say ""x"""');
    expect(csvEscape(undefined)).toBe('');
    expect(csvEscape(3)).toBe('3');
  });
});

describe('API examples', () => {
  const type = asType(draft());
  it('builds a sample payload that satisfies the model', () => {
    const sample = samplePayload(type);
    expect(sample).toEqual({
      name: '示例name',
      phone: '示例phone',
      age: 1,
      vip: true,
    });
    const built = buildPayload(typeColumns(type), {
      name: 'x',
      phone: 'y',
      age: '1',
      vip: 'true',
    });
    expect('payload' in built).toBe(true);
  });

  it('addresses the route, puts the model code in the body and follows the access mode', () => {
    const member = openExamples(
      'https://data.example.com',
      'cards',
      type,
      'create',
      'member',
    );
    for (const text of Object.values(member)) {
      expect(text).toContain('https://data.example.com/api/v1/cards/create');
      expect(text).toContain(type.code);
      expect(text).toContain('Authorization');
      expect(text).not.toContain('submission_id');
    }
    const body = JSON.parse(/-d '(.*)'$/s.exec(member.curl)?.[1] ?? 'null') as {
      model: string;
      data: object;
    };
    expect(body).toEqual({ model: type.code, data: samplePayload(type) });
    // Public models need no credential at all; keys are named as keys.
    for (const text of Object.values(
      openExamples('https://x.test', 'cards', type, 'claim', 'none'),
    ))
      expect(text).not.toContain('Authorization');
    expect(
      openExamples('https://x.test', 'cards', type, 'updateState', 'key').curl,
    ).toContain('访问密钥');
    // Status filters appear only for routes that have a status.
    expect(
      openExamples('https://x.test', 'cards', type, 'list', 'none', true).curl,
    ).toContain('"status"');
    expect(
      openExamples('https://x.test', 'cards', type, 'list', 'none', false).curl,
    ).not.toContain('"status"');
  });

  it("writes the route's own state names into the examples", () => {
    const states = {
      unused: { code: 'pending', label: '待处理' },
      used: { code: 'processing', label: '处理中' },
      disabled: { code: 'failed', label: '失败' },
      succeeded: { code: 'done', label: '已完成' },
    };
    const update = openExamples(
      'https://x.test',
      'jobs',
      type,
      'updateState',
      'key',
      true,
      states,
    );
    expect(update.curl).toContain('"state": "done"');
    expect(update.curl).toContain('/api/v1/jobs/updateState');
    const list = openExamples(
      'https://x.test',
      'jobs',
      type,
      'list',
      'none',
      true,
      states,
    );
    expect(list.curl).toContain('"status": "pending"');
    expect(
      openExamples('https://x.test', 'jobs', type, 'export', 'member').curl,
    ).toContain('"after": 0');
  });

  it('refuses reserved field names in a model', () => {
    const draftWith = (key: string): ModelDraft => ({
      dedup: 'content',
      scope: 'type',
      fields: [{ ...newField(key), required: true }],
    });
    expect(validateDraft(draftWith('status'))).toContain('保留字段');
    expect(validateDraft(draftWith('id'))).toContain('保留字段');
    expect(validateDraft(draftWith('title'))).toBeUndefined();
  });
});

describe('JSON and long-text fields', () => {
  const rich = (): ModelDraft => ({
    dedup: 'content',
    scope: 'type',
    fields: [
      { ...newField('title'), required: true },
      { ...newField('meta'), kind: 'json', show: false },
      { ...newField('notes'), kind: 'longtext', maxLength: 10000, show: false },
    ],
  });

  it('maps JSON to object|array and long text to a long string', () => {
    const def = toDefinition(rich());
    expect(definitionSchema.safeParse(def).success).toBe(true);
    expect(def.fields[1]?.kinds).toEqual(['object', 'array']);
    expect(def.fields[2]).toMatchObject({
      kinds: ['string'],
      max_length: 10000,
    });
    expect(def.projections.map((p) => p.code)).toEqual(['title']);
  });

  it('refuses list display or dedup for JSON, list display for long text, bad lengths', () => {
    const base = rich();
    expect(validateDraft(base)).toBeUndefined();
    const shownJson = rich();
    shownJson.fields[1] = { ...shownJson.fields[1]!, show: true };
    expect(validateDraft(shownJson)).toMatch(/JSON 字段/);
    const shownLong = rich();
    shownLong.fields[2] = { ...shownLong.fields[2]!, show: true };
    expect(validateDraft(shownLong)).toMatch(/长文本字段/);
    const shortTooLong = rich();
    shortTooLong.fields[0] = { ...shortTooLong.fields[0]!, maxLength: 5000 };
    expect(validateDraft(shortTooLong)).toMatch(/长文本/);
    const longTooShort = rich();
    longTooShort.fields[2] = { ...longTooShort.fields[2]!, maxLength: 200 };
    expect(validateDraft(longTooShort)).toMatch(/1001/);
  });

  it('round-trips through a stored type', () => {
    const type = asType(rich());
    expect(supportsForm(type)).toBe(true);
    expect(fromType(type)?.fields.map((f) => f.kind)).toEqual([
      'text',
      'json',
      'longtext',
    ]);
  });

  it('parses JSON cells into objects and reports bad JSON per field', () => {
    const columns = typeColumns(asType(rich()));
    const ok = buildPayload(columns, {
      title: 't',
      meta: '{"a":[1,2],"b":{"c":true}}',
      notes: '很长\n多行',
    });
    expect(ok).toEqual({
      payload: {
        title: 't',
        meta: { a: [1, 2], b: { c: true } },
        notes: '很长\n多行',
      },
    });
    const bad = buildPayload(columns, { title: 't', meta: '{oops' });
    expect('errors' in bad && bad.errors.meta).toMatch(/JSON/);
    const scalar = buildPayload(columns, { title: 't', meta: '42' });
    expect('errors' in scalar && scalar.errors.meta).toMatch(/对象或数组/);
  });

  it('keeps nested JSON from JSON imports as JSON text', () => {
    const columns = typeColumns(asType(rich()));
    const parsed = parseImport('[{"title":"a","meta":{"x":1}}]', columns);
    expect(parsed.rows[0]?.values.meta).toBe('{"x":1}');
  });

  it('includes realistic JSON and long-text samples in the API examples', () => {
    const sample = samplePayload(asType(rich()));
    expect(sample.meta).toEqual({ key: 'value' });
    expect(typeof sample.notes).toBe('string');
  });
});
