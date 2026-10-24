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
