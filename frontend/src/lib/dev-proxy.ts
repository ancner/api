// Used only by Vite's server configuration, never by browser requests.
export function devProxyTarget(value: string | undefined): string | undefined {
  if (!value) return undefined;
  try {
    const target = new URL(value);
    if (
      !['http:', 'https:'].includes(target.protocol) ||
      !['localhost', '127.0.0.1', '[::1]'].includes(target.hostname) ||
      !target.port ||
      Number(target.port) < 1 ||
      target.username ||
      target.password ||
      target.pathname !== '/' ||
      target.search ||
      target.hash
    )
      throw new Error();
    return target.origin;
  } catch {
    // Do not echo configuration: an invalid value may include credentials.
    throw new Error(
      'API_DEV_BACKEND_URL must be a loopback HTTP(S) origin with an explicit port and no credentials or path',
    );
  }
}
