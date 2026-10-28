import { useSearchParams } from 'react-router';
import type { DataType } from './contracts';

export type TimeRange = 'all' | 'today' | '7d' | '30d' | 'custom';
export const timeLabels: Record<TimeRange, string> = {
  all: '全部时间',
  today: '今天',
  '7d': '近7天',
  '30d': '近30天',
  custom: '自定义…',
};
export const pageSizes = [20, 50, 100] as const;
const FIELD_PREFIX = 'f.';

/** Everything the data list can be narrowed or ordered by; it lives in the address bar. */
export type RecordQuery = {
  route: string;
  type: string;
  status: string;
  range: TimeRange;
  from: string;
  to: string;
  q: string;
  order: 'asc' | 'desc';
  size: number;
  owner: string;
  page: number;
  fields: Record<string, string>;
};

function readQuery(params: URLSearchParams): RecordQuery {
  const range = params.get('range') as TimeRange | null;
  const size = Number(params.get('size'));
  const page = Number(params.get('page'));
  const fields: Record<string, string> = {};
  for (const [key, value] of params)
    if (key.startsWith(FIELD_PREFIX) && value)
      fields[key.slice(FIELD_PREFIX.length)] = value;
  return {
    route: params.get('route') ?? '',
    type: params.get('type') ?? '',
    status: params.get('status') ?? '',
    range: range && range in timeLabels ? range : 'all',
    from: params.get('from') ?? '',
    to: params.get('to') ?? '',
    q: params.get('q') ?? '',
    order: params.get('order') === 'desc' ? 'desc' : 'asc',
    size: (pageSizes as readonly number[]).includes(size) ? size : 20,
    owner: params.get('owner') ?? '',
    page: Number.isInteger(page) && page >= 1 ? page : 1,
    fields,
  };
}

function writeQuery(query: RecordQuery): URLSearchParams {
  const out = new URLSearchParams();
  const put = (
    key: string,
    value: string | number,
    fallback: string | number,
  ) => {
    if (value !== fallback && value !== '') out.set(key, String(value));
  };
  put('route', query.route, '');
  put('type', query.type, '');
  put('status', query.status, '');
  put('range', query.range, 'all');
  if (query.range === 'custom') {
    put('from', query.from, '');
    put('to', query.to, '');
  }
  put('q', query.q, '');
  put('order', query.order, 'asc');
  put('size', query.size, 20);
  put('owner', query.owner, '');
  put('page', query.page, 1);
  for (const [key, value] of Object.entries(query.fields))
    if (value) out.set(FIELD_PREFIX + key, value);
  return out;
}

/**
 * The list's filter state. Changing any filter returns to page 1; switching the model drops
 * the field filters (they belong to the old model's columns).
 */
export function useRecordQuery(
  types: DataType[] | undefined,
): [RecordQuery, (patch: Partial<RecordQuery>) => void, () => void] {
  const [params, setParams] = useSearchParams();
  const query = readQuery(params);
  const set = (patch: Partial<RecordQuery>) => {
    const next = { ...query, ...patch };
    if (!('page' in patch)) next.page = 1;
    if ('type' in patch && patch.type !== query.type && !('fields' in patch))
      next.fields = {};
    if ('route' in patch && patch.route !== query.route) {
      const current = (types ?? []).find((t) => t.id === next.type);
      if (current && next.route && current.route_id !== next.route) {
        next.type = '';
        next.fields = {};
      }
    }
    setParams(writeQuery(next), { replace: false });
  };
  return [query, set, () => setParams(new URLSearchParams())];
}

function coerce(type: DataType | undefined, code: string, text: string) {
  const projection = type?.definition.projections.find((p) => p.code === code);
  const kinds =
    type?.definition.fields.find((f) => f.pointer === projection?.pointer)
      ?.kinds ?? [];
  if (kinds.includes('number') && !kinds.includes('string')) {
    const value = Number(text);
    return Number.isFinite(value) ? value : text;
  }
  if (kinds.includes('boolean') && !kinds.includes('string'))
    return ['true', '是', '1'].includes(text.trim().toLowerCase());
  return text;
}

/** The time window as ISO bounds; invalid custom values are ignored rather than sent. */
export function timeBounds(query: RecordQuery): Record<string, string> {
  const day = 86400000;
  const now = new Date();
  if (query.range === 'today')
    return {
      created_from: new Date(
        now.getFullYear(),
        now.getMonth(),
        now.getDate(),
      ).toISOString(),
    };
  if (query.range === '7d' || query.range === '30d')
    return {
      created_from: new Date(
        now.getTime() - (query.range === '7d' ? 7 : 30) * day,
      ).toISOString(),
    };
  const out: Record<string, string> = {};
  if (query.range === 'custom') {
    const from = query.from ? new Date(query.from) : undefined;
    const to = query.to ? new Date(query.to) : undefined;
    if (from && !Number.isNaN(from.getTime()))
      out.created_from = from.toISOString();
    if (to && !Number.isNaN(to.getTime())) out.created_to = to.toISOString();
    if (
      out.created_from &&
      out.created_to &&
      out.created_from >= out.created_to
    )
      delete out.created_to;
  }
  return out;
}

/** Query-string parameters of GET /data-records for the current filters (status excluded). */
export function recordParams(
  query: RecordQuery,
  selected: DataType | undefined,
): Record<string, string> {
  const where = Object.fromEntries(
    Object.entries(query.fields)
      .filter(([, value]) => value !== '')
      .map(([code, value]) => [code, coerce(selected, code, value)]),
  );
  return {
    ...(query.type ? { type_id: query.type } : {}),
    ...(!query.type && query.route ? { route_id: query.route } : {}),
    ...(query.owner ? { owner_id: query.owner } : {}),
    ...(query.q.trim() ? { q: query.q.trim() } : {}),
    ...(Object.keys(where).length && selected
      ? { where: JSON.stringify(where) }
      : {}),
    ...timeBounds(query),
    ...(query.order === 'desc' ? { order: 'desc' } : {}),
  };
}
