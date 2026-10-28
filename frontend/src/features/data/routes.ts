import { useQuery } from '@tanstack/react-query';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { accessModes, allows } from './contracts';
import { useDataBoundary } from './use-data-boundary';

const uuid = z.string().uuid();
const instant = z.iso.datetime({ offset: true });
export const accessGroups = ['submit', 'claim', 'read', 'edit'] as const;
export type AccessGroup = (typeof accessGroups)[number];
export const baseStates = ['unused', 'used', 'disabled', 'succeeded'] as const;
export type BaseState = (typeof baseStates)[number];
export const baseStateNames: Record<BaseState, string> = {
  unused: '未使用（初始，可被领取）',
  used: '已使用（已被领走）',
  disabled: '已禁用',
  succeeded: '已成功（处理完成）',
};
const stateNames = z.object({
  unused: z.object({ code: z.string(), label: z.string() }),
  used: z.object({ code: z.string(), label: z.string() }),
  disabled: z.object({ code: z.string(), label: z.string() }),
  succeeded: z.object({ code: z.string(), label: z.string() }),
});
export type StateNames = z.infer<typeof stateNames>;
export const defaultStates: StateNames = {
  unused: { code: 'unused', label: '未使用' },
  used: { code: 'used', label: '已使用' },
  disabled: { code: 'disabled', label: '已禁用' },
  succeeded: { code: 'succeeded', label: '已成功' },
};

/** The label a route gives one stored state (falls back to the default name). */
export function stateLabel(
  route: { states: StateNames } | undefined,
  base: BaseState,
): string {
  return (route?.states ?? defaultStates)[base].label;
}

export const groupLabels: Record<AccessGroup, string> = {
  submit: '写入（新增）',
  claim: '领取与改状态',
  read: '读取（查询、计数、是否存在、说明）',
  edit: '修改（update、upsert、increment）',
};

export const routeSchema = z.object({
  id: uuid,
  code: z.string(),
  name: z.string(),
  preset: z.string(),
  status: z.boolean(),
  claimable: z.boolean(),
  editable: z.boolean(),
  methods: z.array(z.string()),
  access: z.object({
    submit: z.enum(accessModes),
    claim: z.enum(accessModes),
    read: z.enum(accessModes),
    edit: z.enum(accessModes),
  }),
  public_rate_limit: z.number().int().nullable(),
  states: stateNames,
  lease_seconds: z.number().int().nullable(),
  revision: z.number().int().positive(),
  models: z.number().int().nonnegative(),
  created_at: instant,
  updated_at: instant,
});
export type DataRoute = z.infer<typeof routeSchema>;
export const routePageSchema = z.object({
  items: z.array(routeSchema),
  total: z.number().int().nonnegative(),
});

export const catalogSchema = z.object({
  presets: z.array(
    z.object({
      code: z.string(),
      label: z.string(),
      summary: z.string(),
      status: z.boolean(),
      claimable: z.boolean(),
      editable: z.boolean(),
      methods: z.array(z.string()),
      available: z.boolean(),
      states: stateNames,
      lease_seconds: z.number().int().nullable(),
    }),
  ),
  methods: z.array(
    z.object({
      name: z.string(),
      label: z.string(),
      group: z.enum(['submit', 'claim', 'read', 'edit', 'manage']),
      summary: z.string(),
      needs: z.array(z.string()),
      implemented: z.boolean(),
    }),
  ),
  // Why a capability is missing, e.g. { status: '路由没有开启“状态”' }.
  need_text: z.record(z.string(), z.string()),
  reserved_fields: z.array(z.string()),
  access_groups: z.array(z.string()),
});
export type RouteCatalog = z.infer<typeof catalogSchema>;

export function useRoutes(profile: Profile) {
  const { session } = useApplication();
  const authority = useDataBoundary(profile);
  return useQuery({
    queryKey: ['data', authority, 'routes'],
    enabled: allows(profile, 'data.type.read'),
    staleTime: 10_000,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-routes',
        signal,
        schema: routePageSchema,
      }),
    select: (page) => page.items,
  });
}

export function useRouteCatalog(profile: Profile) {
  const { session } = useApplication();
  const authority = useDataBoundary(profile);
  return useQuery({
    queryKey: ['data', authority, 'routes', 'catalog'],
    enabled: allows(profile, 'data.type.read'),
    staleTime: 600_000,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-routes/catalog',
        signal,
        schema: catalogSchema,
      }),
  });
}

/** Methods bindable for a given set of capabilities, with the reason when they are not. */
export function methodReason(
  catalog: RouteCatalog,
  method: RouteCatalog['methods'][number],
  caps: { status: boolean; claimable: boolean; editable: boolean },
): string | null {
  if (!method.implemented) return '暂未提供';
  const missing = method.needs.filter(
    (need) => !caps[need as 'status' | 'claimable' | 'editable'],
  );
  return missing.length
    ? missing.map((need) => catalog.need_text[need] ?? need).join('；')
    : null;
}
