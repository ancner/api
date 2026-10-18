import { z } from 'zod';
import type { Profile } from '@/features/auth/profile';
import { permitsDevice } from './contracts';

const instant = z.iso.datetime({ offset: true }).min(20).max(40);
const observation = z
  .strictObject({
    device_id: z.uuidv4(),
    state: z.enum(['unreported', 'online', 'offline', 'unknown']),
    last_heartbeat_at: instant.nullable(),
    reason: z.enum(['device_disabled', 'clock_anomaly']).nullable(),
  })
  .refine((v) => {
    if (v.state === 'unreported')
      return v.last_heartbeat_at === null && v.reason === null;
    if (v.state === 'online' || v.state === 'offline')
      return v.last_heartbeat_at !== null && v.reason === null;
    return (
      v.reason === 'device_disabled' ||
      (v.reason === 'clock_anomaly' && v.last_heartbeat_at !== null)
    );
  });
export function presenceSchemaFor(ids: readonly string[]) {
  return z
    .strictObject({
      items: z.array(observation).min(1).max(20),
      checked_at: instant,
      heartbeat_interval_seconds: z.number().int().min(10).max(600),
      offline_after_seconds: z.number().int().min(30).max(3600),
    })
    .refine(
      (v) =>
        ids.length >= 1 &&
        ids.length <= 20 &&
        new Set(ids).size === ids.length &&
        v.items.length === ids.length &&
        v.items.every((row, index) => row.device_id === ids[index]) &&
        v.offline_after_seconds >= v.heartbeat_interval_seconds * 3,
    );
}
export function permitsPresence(profile: Profile) {
  return (
    permitsDevice(profile) &&
    profile.actions.includes('device.presence.read') &&
    profile.ranges['device.presence.read']?.includes('all') === true
  );
}
