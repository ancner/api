import { describe, expect, it } from 'vitest';
import { stripComments } from './copy-code';
import { openExamples } from './model';
import type { DataType } from './contracts';

describe('copying an example', () => {
  it('drops whole-line comments and keeps the code', () => {
    const curl =
      '# 新增一条\ncurl -X POST \'http://x\' \\\n  -d \'{"a": "#tag"}\'';
    expect(stripComments(curl, 'curl')).toBe(
      'curl -X POST \'http://x\' \\\n  -d \'{"a": "#tag"}\'',
    );
    expect(
      stripComments('// note\nconst a = 1; // trailing', 'javascript'),
    ).toBe('const a = 1; // trailing');
    expect(stripComments('import x\n# why\nx.run()', 'python')).toBe(
      'import x\nx.run()',
    );
  });

  it('leaves the generated examples runnable without their notes', () => {
    const type = {
      code: 'leads',
      definition: { fields: [], projections: [] },
    } as unknown as DataType;
    const examples = openExamples(
      'https://x.test',
      'open',
      type,
      'claim',
      'none',
    );
    for (const language of ['curl', 'python', 'javascript'] as const) {
      const shown = examples[language];
      const copied = stripComments(shown, language);
      expect(shown).toMatch(/^(#|\/\/) /m); // the box still explains the call
      expect(copied).not.toMatch(/^(#|\/\/)/m);
      expect(copied).toContain('/api/v1/open/claim');
    }
  });
});
