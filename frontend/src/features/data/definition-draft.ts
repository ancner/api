import { z } from 'zod';
import { validText } from './contracts';

export const jsonKinds = [
  'null',
  'boolean',
  'number',
  'string',
  'array',
  'object',
] as const;
export type JsonKind = (typeof jsonKinds)[number];
export type DefinitionDraft = {
  mode: '' | 'fields' | 'content';
  scope: '' | 'owner' | 'type';
  pointers: { pointer: string }[];
  fields: {
    pointer: string;
    kinds: JsonKind[];
    required: boolean;
    min_length: string;
    max_length: string;
  }[];
  projections: { code: string; pointer: string; low_sensitivity: boolean }[];
};

const pointer = z
  .string()
  .refine(
    (value) =>
      value.startsWith('/') &&
      Array.from(value).length <= 1024 &&
      value.slice(1).split('/').length <= 20 &&
      !/~(?![01])/.test(value) &&
      validText(value),
    '字段路径须以/开头，最多1024字符/20层，~仅允许~0或~1转义，且不能含非法字符',
  );
const length = z
  .string()
  // Absolute end: JavaScript's $ also matches before a final newline.
  .regex(/^[0-9]+(?![\s\S])/, '长度须为0至65536的整数')
  .refine((value) => Number(value) <= 65536, '长度须为0至65536的整数')
  .transform(Number);
const unique = (values: string[]) => new Set(values).size === values.length;
const draftSchema = z
  .strictObject({
    mode: z.enum(['fields', 'content'], { error: '请选择去重方式' }),
    scope: z.enum(['owner', 'type'], { error: '请选择去重范围' }),
    pointers: z
      .array(z.strictObject({ pointer }))
      .max(8, '判重字段最多8项')
      .refine(
        (v) => unique(v.map((item) => item.pointer)),
        '判重字段路径不能重复',
      ),
    fields: z
      .array(
        z
          .strictObject({
            pointer,
            kinds: z
              .array(z.enum(jsonKinds, { error: '请选择允许的JSON类型' }))
              .min(1, '至少选择一种JSON类型')
              .max(6)
              .refine(unique, '允许类型不能重复'),
            required: z.boolean(),
            min_length: length,
            max_length: length,
          })
          .refine(
            (v) => v.min_length <= v.max_length,
            '最小长度不能大于最大长度',
          ),
      )
      .max(32, '字段校验最多32项')
      .refine(
        (v) => unique(v.map((item) => item.pointer)),
        '校验字段路径不能重复',
      ),
    projections: z
      .array(
        z.strictObject({
          code: z
            .string()
            .regex(
              /^[a-z][a-z0-9_]{0,63}(?![\s\S])/,
              '投影代码须为1至64位小写字母、数字或下划线，首位为字母',
            ),
          pointer,
          low_sensitivity: z.literal(true, {
            error: '每项投影都须明确确认低敏',
          }),
        }),
      )
      .max(8, '查询投影最多8项')
      .refine((v) => unique(v.map((item) => item.code)), '投影代码不能重复'),
  })
  .refine(
    (v) =>
      v.mode === 'fields' ? v.pointers.length >= 1 : v.pointers.length === 0,
    '字段去重需1至8项路径，内容去重不使用判重字段',
  );

export function generateDefinition(
  input: unknown,
): { text: string; error?: never } | { error: string; text?: never } {
  const checked = draftSchema.safeParse(input);
  if (!checked.success) {
    const issue = checked.error.issues[0];
    const group = issue?.path[0];
    const row = issue?.path[1];
    const name =
      group === 'fields'
        ? '字段校验'
        : group === 'projections'
          ? '查询投影'
          : group === 'pointers'
            ? '判重字段'
            : '';
    return {
      error: `${name}${typeof row === 'number' ? `第${row + 1}项：` : name ? '：' : ''}${issue?.message ?? '请检查配置'}`,
    };
  }
  const value = checked.data;
  const text = JSON.stringify(
    {
      mode: value.mode,
      scope: value.scope,
      canonical_version: 'jcs-1',
      pointers: value.pointers.map((v) => v.pointer),
      fields: value.fields,
      projections: value.projections,
    },
    null,
    2,
  );
  if (new TextEncoder().encode(text).length > 65536)
    return {
      error: '定义预览超过64 KiB，请减少配置；最终完整请求仍须通过原大小检查',
    };
  return { text };
}
