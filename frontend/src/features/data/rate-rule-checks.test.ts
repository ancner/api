import { describe, expect, it } from 'vitest';
import { fieldsProblem, parseFields, rulesProblem } from './rate-rule-checks';

const rule = (over = {}) => ({
  by: ['ip'],
  window: 60,
  limit: 10,
  methods: [],
  scope: 'guests' as const,
  ...over,
});

describe('open fields', () => {
  it('splits on commas and spaces and drops repeats', () => {
    expect(parseFields('openid, deviceid  openid，uid')).toEqual([
      'openid',
      'deviceid',
      'uid',
    ]);
    expect(parseFields('  ')).toEqual([]);
  });

  it('rejects bad, reserved and too many names', () => {
    expect(fieldsProblem(['openid', 'device_id'])).toBeUndefined();
    expect(fieldsProblem(['1abc'])).toMatch(/不能作为开放字段/);
    expect(fieldsProblem(['model'])).toMatch(/不能作为开放字段/);
    expect(fieldsProblem(['a', 'b', 'c', 'd', 'e'])).toMatch(/最多 4/);
  });
});

describe('limit rules', () => {
  it('accepts address and declared-field rules', () => {
    expect(rulesProblem([rule({ by: ['ip', 'openid'] })], ['openid'])).toBe(
      undefined,
    );
  });

  it('rejects empty, undeclared and out-of-range rules', () => {
    expect(rulesProblem([rule({ by: [] })], [])).toMatch(/依据/);
    expect(rulesProblem([rule({ by: ['openid'] })], [])).toMatch(/未声明/);
    expect(rulesProblem([rule({ window: 0 })], [])).toMatch(/窗口/);
    expect(rulesProblem([rule({ window: 86401 })], [])).toMatch(/窗口/);
    expect(rulesProblem([rule({ limit: 0 })], [])).toMatch(/次数/);
    expect(rulesProblem(Array(9).fill(rule()), [])).toMatch(/最多 8/);
  });
});
