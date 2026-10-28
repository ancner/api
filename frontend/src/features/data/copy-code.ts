const markers = { curl: '#', python: '#', javascript: '//' } as const;

/**
 * The example as it should be pasted: whole-line comments are dropped so the copy runs as
 * is, while the box on screen keeps the notes that explain each call.
 */
export function stripComments(
  code: string,
  language: keyof typeof markers,
): string {
  const marker = markers[language];
  return code
    .split('\n')
    .filter((line) => !line.trimStart().startsWith(marker))
    .join('\n')
    .replace(/^\n+/, '');
}
