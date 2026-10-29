import type { RateRule } from './contracts';

export const fieldPattern = /^[A-Za-z][A-Za-z0-9_]{0,31}$/;
// Names the interfaces themselves read; an open field may not take them.
export const reservedFields = new Set([
  'model',
  'data',
  'id',
  'ids',
  'items',
  'order',
  'state',
  'status',
  'result',
  'version',
  'where',
  'field',
  'q',
  'after',
  'confirm',
  'created_from',
  'created_to',
  'page',
  'page_size',
  'limit',
  'offset',
  'created_at',
  'updated_at',
  'claim_count',
]);
/** "openid, uid" -> ["openid", "uid"]; blanks and repeats are dropped. */
export function parseFields(text: string): string[] {
  return [
    ...new Set(
      text
        .split(/[\s,，、]+/)
        .map((name) => name.trim())
        .filter(Boolean),
    ),
  ];
}

export function fieldsProblem(names: string[]): string | undefined {
  if (names.length > 4) return '最多 4 个开放字段。';
  const bad = names.find(
    (name) => !fieldPattern.test(name) || reservedFields.has(name),
  );
  return bad
    ? `“${bad}”不能作为开放字段：需以字母开头，只含字母数字下划线（最长 32），且不能与 model、data、id 等接口自带参数重名。`
    : undefined;
}

export function rulesProblem(
  rules: RateRule[],
  fields: string[],
): string | undefined {
  if (rules.length > 8) return '最多 8 条规则。';
  for (const [index, rule] of rules.entries()) {
    const label = `规则 ${index + 1}`;
    if (rule.by.length === 0) return `${label}：至少选一个依据。`;
    if (rule.by.some((name) => name !== 'ip' && !fields.includes(name)))
      return `${label}：依据里有未声明的开放字段。`;
    if (
      !Number.isInteger(rule.window) ||
      rule.window < 1 ||
      rule.window > 86400
    )
      return `${label}：时间窗口须为 1 秒到 1 天。`;
    if (!Number.isInteger(rule.limit) || rule.limit < 1 || rule.limit > 100000)
      return `${label}：次数须为 1 到 100000 的整数。`;
  }
  return undefined;
}
