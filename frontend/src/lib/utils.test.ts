import { describe, expect, it } from 'vitest';
import { cn } from './utils';

describe('UI class composition', () => {
  it('allows consumer styles to override conflicting utility classes', () => {
    expect(cn('px-2 text-sm', false, undefined, { 'px-4': true })).toBe(
      'text-sm px-4',
    );
  });

  it('keeps responsive and state variants independent', () => {
    expect(cn('p-2 md:p-4 hover:p-6', 'p-3')).toBe('md:p-4 hover:p-6 p-3');
  });
});
