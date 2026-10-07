import { expect, it } from 'vitest';
import { devProxyTarget } from './dev-proxy';

it('does not enable a proxy without an explicit local target', () => {
  expect(devProxyTarget(undefined)).toBeUndefined();
  expect(devProxyTarget('http://127.0.0.1:8000')).toBe('http://127.0.0.1:8000');
  expect(devProxyTarget('http://[::1]:8000')).toBe('http://[::1]:8000');
});
it.each([
  'https://example.com:8000',
  'http://localhost',
  'http://user:private@localhost:8000',
  'http://localhost:8000/api',
  'http://localhost:8000?token=private',
  'http://localhost:8000#private',
  'not-a-url',
])('rejects unsafe local proxy configuration without echoing it', (value) => {
  expect(() => devProxyTarget(value)).toThrow(/loopback HTTP/);
  try {
    devProxyTarget(value);
  } catch (error: unknown) {
    expect(String(error)).not.toContain('private');
  }
});
