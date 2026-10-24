import { z } from 'zod';
import { ApiError } from '@/lib/http';
import { secureUuid } from '@/lib/uuid';

const common = {
  version: z.literal(1),
  installation_id: z.uuid(),
  origin: z.string().max(512),
  generation: z.uuid(),
  revision: z.number().int().nonnegative().max(Number.MAX_SAFE_INTEGER),
};
export const sharedSecrets = z.object({
  refresh_token: z.string().regex(/^rfr1\.[a-f0-9-]{36}\.[A-Za-z0-9_-]{43}$/),
  csrf_token: z.string().regex(/^[A-Za-z0-9_-]{43}$/),
  refresh_expires_at: z.iso.datetime({ offset: true }),
});
export type SharedSecrets = z.infer<typeof sharedSecrets>;
const ready = z.strictObject({
  ...common,
  phase: z.literal('ready'),
  ...sharedSecrets.shape,
});
const signedOut = z.strictObject({ ...common, phase: z.literal('signed_out') });
const working = z.strictObject({
  ...common,
  phase: z.literal('working'),
  owner_id: z.uuid(),
  operation_id: z.uuid(),
  operation_kind: z.enum([
    'restore',
    'refresh',
    'context',
    'reauth',
    'password',
    'revoke_self',
  ]),
  ...sharedSecrets.shape,
});
const loggingIn = z.strictObject({
  ...common,
  phase: z.literal('working'),
  owner_id: z.uuid(),
  operation_id: z.uuid(),
  operation_kind: z.literal('login'),
});
const recordSchema = z.union([ready, signedOut, working, loggingIn]);
export type SharedRecord = z.infer<typeof recordSchema>;
export type SharedLease = Extract<SharedRecord, { phase: 'working' }>;
export type SharedKind = SharedLease['operation_kind'];
const unavailable = () => new ApiError(0, 'AUTH_STORAGE_UNAVAILABLE');

export interface SharedStorage {
  read(): Promise<SharedRecord>;
  update(change: (value: SharedRecord) => SharedRecord): Promise<SharedRecord>;
  signedOut(value: SharedRecord): SharedRecord;
}

// No network work or asynchronous callbacks are allowed inside this transaction.
export function createSharedStorage(
  installation: string,
  origin: string,
): SharedStorage {
  let opening: Promise<IDBDatabase> | undefined;
  function open() {
    if (!opening)
      opening = new Promise<IDBDatabase>((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
          settled = true;
          reject(unavailable());
        }, 10_000);
        const fail = () => {
          settled = true;
          clearTimeout(timer);
          reject(unavailable());
        };
        try {
          const request = indexedDB.open('api-platform-http-auth-v1', 1);
          request.onupgradeneeded = () =>
            request.result.createObjectStore('auth');
          request.onblocked = fail;
          request.onerror = fail;
          request.onsuccess = () => {
            const db = request.result;
            if (settled) {
              db.close();
              return;
            }
            settled = true;
            clearTimeout(timer);
            db.onversionchange = () => {
              db.close();
              opening = undefined;
            };
            resolve(db);
          };
        } catch {
          fail();
        }
      });
    return opening;
  }
  function signedOut(): SharedRecord {
    return {
      version: 1,
      installation_id: installation,
      origin,
      generation: secureUuid(),
      revision: 0,
      phase: 'signed_out',
    };
  }
  async function update(change: (value: SharedRecord) => SharedRecord) {
    const db = await open();
    return new Promise<SharedRecord>((resolve, reject) => {
      let result: SharedRecord;
      let reason: ApiError | undefined;
      let tx: IDBTransaction;
      try {
        tx = db.transaction('auth', 'readwrite', { durability: 'strict' });
      } catch {
        try {
          tx = db.transaction('auth', 'readwrite');
        } catch {
          reject(unavailable());
          return;
        }
      }
      tx.onerror = tx.onabort = () => reject(reason ?? unavailable());
      tx.oncomplete = () => resolve(result);
      const store = tx.objectStore('auth');
      const request = store.get('current');
      request.onsuccess = () => {
        try {
          const input: unknown = request.result;
          const valid = recordSchema.safeParse(input);
          let value = valid.success ? valid.data : signedOut();
          if (
            JSON.stringify(input ?? null).length > 4096 ||
            value.origin !== origin ||
            value.installation_id !== installation ||
            ('refresh_expires_at' in value &&
              Date.parse(value.refresh_expires_at) <= Date.now())
          )
            value = signedOut();
          result = recordSchema.parse(change(value));
          if (new TextEncoder().encode(JSON.stringify(result)).length > 4096)
            throw unavailable();
          if (JSON.stringify(input) !== JSON.stringify(result))
            store.put(result, 'current');
        } catch (error) {
          if (error instanceof ApiError) reason = error;
          tx.abort();
        }
      };
    });
  }
  return { update, read: () => update((v) => v), signedOut };
}

export function owns(current: SharedRecord, lease: SharedLease): boolean {
  return (
    current.phase === 'working' &&
    current.generation === lease.generation &&
    current.revision === lease.revision &&
    current.owner_id === lease.owner_id &&
    current.operation_id === lease.operation_id
  );
}

export function createSharedCoordinator(storage: SharedStorage) {
  const owner = secureUuid();
  async function take(
    kind: SharedKind,
    signal: AbortSignal,
    expected?: string,
  ) {
    const deadline = Date.now() + 10_000;
    while (true) {
      if (signal.aborted) throw new ApiError(0, 'REQUEST_CANCELLED');
      let lease: SharedLease | undefined;
      let existing: SharedRecord | undefined;
      await storage.update((value) => {
        if (expected && value.generation !== expected) {
          throw new ApiError(0, 'REQUEST_CANCELLED');
        }
        if (
          value.phase === 'working' &&
          (Date.now() < deadline || kind !== 'login')
        )
          return value;
        if (kind === 'login' && value.phase === 'ready') {
          existing = value;
          return value;
        }
        if (kind !== 'login' && value.phase !== 'ready') {
          existing = value;
          return value;
        }
        if (value.revision === Number.MAX_SAFE_INTEGER && kind !== 'login') {
          existing = storage.signedOut(value);
          return existing;
        }
        const base = kind === 'login' ? storage.signedOut(value) : value;
        lease = {
          ...base,
          phase: 'working',
          revision: base.revision + 1,
          owner_id: owner,
          operation_id: secureUuid(),
          operation_kind: kind,
        } as SharedLease;
        return lease;
      });
      if (lease) return lease;
      if (existing) return existing;
      if (Date.now() >= deadline)
        throw new ApiError(0, 'AUTH_RECOVERY_UNKNOWN');
      await new Promise<void>((resolve) => setTimeout(resolve, 250));
    }
  }
  async function publish(lease: SharedLease, secrets?: SharedSecrets) {
    let accepted = false;
    const current = await storage.update((value) => {
      if (!owns(value, lease)) return value;
      accepted = true;
      return secrets
        ? {
            version: 1,
            installation_id: value.installation_id,
            origin: value.origin,
            generation: value.generation,
            revision: value.revision,
            phase: 'ready',
            ...secrets,
          }
        : storage.signedOut(value);
    });
    if (!accepted) throw new ApiError(0, 'REQUEST_CANCELLED');
    return current;
  }
  return { take, publish };
}
