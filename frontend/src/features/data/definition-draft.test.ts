import { describe, expect, it } from 'vitest';
import { generateDefinition, type DefinitionDraft } from './definition-draft';

const draft = (): DefinitionDraft => ({
  mode: 'content',
  scope: 'owner',
  pointers: [],
  fields: [],
  projections: [],
});
const field = (pointer = '/name') => ({
  pointer,
  kinds: ['string' as const],
  required: true,
  min_length: '0',
  max_length: '65536',
});
const projection = (code = 'label') => ({
  code,
  pointer: '/label',
  low_sensitivity: true,
});

describe('definition assistant contract', () => {
  it.each(['owner', 'type'] as const)(
    'generates explicit %s definitions in both modes without inventing projections',
    (scope) => {
      for (const mode of ['content', 'fields'] as const) {
        const result = generateDefinition({
          ...draft(),
          mode,
          scope,
          pointers: mode === 'fields' ? [{ pointer: '/ a~1b ' }] : [],
        });
        expect(result.error).toBeUndefined();
        expect(JSON.parse(result.text ?? '')).toEqual({
          mode,
          scope,
          canonical_version: 'jcs-1',
          pointers: mode === 'fields' ? ['/ a~1b '] : [],
          fields: [],
          projections: [],
        });
      }
    },
  );
  it('emits numeric string bounds, exact paths and only explicitly confirmed projections', () => {
    const result = generateDefinition({
      ...draft(),
      fields: [
        {
          ...field('/nested/~0value'),
          kinds: ['null', 'boolean', 'number', 'string', 'array', 'object'],
          required: false,
        },
      ],
      projections: [projection()],
    });
    expect(JSON.parse(result.text ?? '').fields).toEqual([
      {
        pointer: '/nested/~0value',
        kinds: ['null', 'boolean', 'number', 'string', 'array', 'object'],
        required: false,
        min_length: 0,
        max_length: 65536,
      },
    ]);
    expect(JSON.parse(result.text ?? '').projections).toEqual([projection()]);
  });
  it.each([
    '/',
    '/ a ',
    '/~01',
    '/a~1b/~0c',
    '/items/0',
    '/literal\nnewline',
    '/' + 'x'.repeat(1023),
    '/' + '😀'.repeat(1023),
    '/' + Array(20).fill('a').join('/'),
  ])('preserves an allowed pointer %#', (pointer) => {
    const result = generateDefinition({
      ...draft(),
      mode: 'fields',
      pointers: [{ pointer }],
    });
    expect(result.error).toBeUndefined();
    expect(JSON.parse(result.text ?? '').pointers).toEqual([pointer]);
  });
  it.each([
    '',
    'name',
    '/~',
    '/~2',
    '/\u0000',
    '/\ud800',
    '/' + 'x'.repeat(1024),
    '/' + Array(21).fill('a').join('/'),
  ])('rejects an invalid pointer %#', (pointer) => {
    expect(
      generateDefinition({
        ...draft(),
        mode: 'fields',
        pointers: [{ pointer }],
      }).error,
    ).toBeTruthy();
  });
  const invalid = [
    { ...draft(), mode: '' },
    { ...draft(), scope: '' },
    { ...draft(), scope: 'tenant' },
    { ...draft(), canonical_version: 'other' },
    { ...draft(), pointers: [{ pointer: '/x' }] },
    { ...draft(), mode: 'fields' },
    {
      ...draft(),
      mode: 'fields',
      pointers: [{ pointer: '/x' }, { pointer: '/x' }],
    },
    {
      ...draft(),
      mode: 'fields',
      pointers: Array.from({ length: 9 }, (_, i) => ({ pointer: `/${i}` })),
    },
    { ...draft(), fields: [field(), field()] },
    {
      ...draft(),
      fields: Array.from({ length: 33 }, (_, i) => field(`/${i}`)),
    },
    { ...draft(), fields: [{ ...field(), kinds: [] }] },
    { ...draft(), fields: [{ ...field(), kinds: ['string', 'string'] }] },
    { ...draft(), fields: [{ ...field(), kinds: ['date'] }] },
    { ...draft(), projections: [projection(), projection()] },
    {
      ...draft(),
      projections: Array.from({ length: 9 }, (_, i) => projection(`p${i}`)),
    },
    { ...draft(), projections: [{ ...projection(), low_sensitivity: false }] },
    { ...draft(), projections: [{ ...projection(), low_sensitivity: 'true' }] },
    { ...draft(), projections: [projection('Secret')] },
    { ...draft(), projections: [projection('label\n')] },
    { ...draft(), projections: [projection('label\r\n')] },
    { ...draft(), projections: [projection('x'.repeat(65))] },
    ...['', '-1', '1.5', '1e1', ' 1', '1\n', '65537'].map((min_length) => ({
      ...draft(),
      fields: [{ ...field(), min_length }],
    })),
    { ...draft(), fields: [{ ...field(), min_length: '2', max_length: '1' }] },
  ];
  it.each(invalid)(
    'rejects unsupported, duplicate or unconfirmed policy %#',
    (input) => {
      expect(generateDefinition(input).error).toBeTruthy();
      expect(generateDefinition(input).text).toBeUndefined();
    },
  );
  it('accepts exact count limits and rejects a definition whose UTF-8 preview exceeds the request ceiling', () => {
    expect(
      generateDefinition({
        ...draft(),
        mode: 'fields',
        pointers: Array.from({ length: 8 }, (_, i) => ({ pointer: `/${i}` })),
        fields: Array.from({ length: 32 }, (_, i) => field(`/${i}`)),
        projections: Array.from({ length: 8 }, (_, i) => projection(`p${i}`)),
      }).error,
    ).toBeUndefined();
    expect(
      generateDefinition({
        ...draft(),
        fields: Array.from({ length: 32 }, (_, i) =>
          field('/' + '😀'.repeat(1020) + i),
        ),
      }).error,
    ).toContain('64 KiB');
  });
});
