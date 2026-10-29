import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useApplication } from '@/app/context';
import { publicError } from '@/features/auth/feedback';
import { Button } from '@/components/ui/button';
import {
  accessModes,
  methodModes,
  claimOrders,
  dataError,
  settingsSchema,
  type DataType,
  type TypeSettings,
} from './contracts';
import { accessLabels, orderLabels } from './hooks';
import { fieldsProblem, parseFields, rulesProblem } from './rate-rule-checks';
import { RateRules } from './rate-rules';
import { useRouteCatalog, useRoutes, type RouteCatalog } from './routes';
import { useDataBoundary } from './use-data-boundary';
import type { Profile } from '@/features/auth/profile';

type Mode = (typeof accessModes)[number];
type Choice = (typeof methodModes)[number] | 'inherit';
type Method = RouteCatalog['methods'][number];

/** Claim rules and, method by method, who may call this model's interfaces. */
export function TypeRules({
  type,
  profile,
  manage,
}: {
  type: DataType;
  profile: Profile;
  manage: boolean;
}) {
  const authority = useDataBoundary(profile);
  const { session, queries } = useApplication();
  const routes = useRoutes(profile);
  const catalog = useRouteCatalog(profile);
  const key = ['data', authority, 'settings', type.id];
  const settings = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/data-types/${type.id}/settings`,
        signal,
        schema: settingsSchema.refine((v) => v.type_id === type.id),
      }),
  });
  const route = routes.data?.find((r) => r.id === type.route_id);
  if (settings.isPending || !route || !catalog.data)
    return <p className="text-sm text-muted-foreground">正在读取规则…</p>;
  if (settings.isError)
    return (
      <p role="alert" className="text-sm text-destructive">
        {dataError(settings.error) ?? publicError(settings.error)}
      </p>
    );
  const bound = route.methods
    .map((name) => catalog.data.methods.find((m) => m.name === name))
    .filter((m): m is Method => m !== undefined);
  return (
    <RulesForm
      key={settings.data.updated_at ?? 'default'}
      typeId={type.id}
      value={settings.data}
      manage={manage}
      methods={bound}
      routeAccess={route.access}
      onSaved={(next) => queries.setQueryData(key, next)}
    />
  );
}

/** What a method resolves to when the model makes no choice of its own. */
function defaultMode(
  method: Method,
  value: TypeSettings,
  routeAccess: Record<string, Mode>,
): Mode {
  if (method.group === 'submit') return value.effective_submit_access;
  if (method.group === 'claim') return value.effective_claim_access;
  return routeAccess[method.group] ?? 'members';
}

function RulesForm({
  typeId,
  value,
  manage,
  methods,
  routeAccess,
  onSaved,
}: {
  typeId: string;
  value: TypeSettings;
  manage: boolean;
  methods: Method[];
  routeAccess: Record<string, Mode>;
  onSaved: (next: TypeSettings) => void;
}) {
  const { session } = useApplication();
  const settable = methods.filter((m) => m.group !== 'manage');
  const managerOnly = methods.filter((m) => m.group === 'manage');
  // Older models chose "submit" / "claim" for a whole group; show that as each method's own
  // choice so the first save moves it onto the per-method setting.
  const initial = (): Record<string, Choice> =>
    Object.fromEntries(
      [...settable, ...managerOnly].map((m) => {
        const own = value.method_access[m.name];
        const legacy =
          m.group === 'submit'
            ? value.submit_access
            : m.group === 'claim'
              ? value.claim_access
              : null;
        return [m.name, own ?? legacy ?? 'inherit'];
      }),
    );
  const [draft, setDraft] = useState(value);
  const [choices, setChoices] = useState<Record<string, Choice>>(initial);
  const [limit, setLimit] = useState(
    value.public_rate_limit === null ? '' : String(value.public_rate_limit),
  );
  const [fieldsText, setFieldsText] = useState(value.open_fields.join(', '));
  const [rules, setRules] = useState(value.rate_rules);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const openFields = parseFields(fieldsText);
  const limitsBad =
    fieldsProblem(openFields) !== undefined ||
    rulesProblem(rules, openFields) !== undefined;
  const parsedLimit = limit.trim() === '' ? null : Number(limit);
  const limitBad =
    parsedLimit !== null &&
    (!Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 100000);
  const explicit = Object.fromEntries(
    Object.entries(choices).filter(([, mode]) => mode !== 'inherit'),
  ) as Record<string, (typeof methodModes)[number]>;
  const dirty =
    draft.allow_repeat_claim !== value.allow_repeat_claim ||
    draft.default_order !== value.default_order ||
    parsedLimit !== value.public_rate_limit ||
    JSON.stringify(openFields) !== JSON.stringify(value.open_fields) ||
    JSON.stringify(rules) !== JSON.stringify(value.rate_rules) ||
    value.submit_access !== null ||
    value.claim_access !== null ||
    JSON.stringify(Object.entries(explicit).sort()) !==
      JSON.stringify(Object.entries(value.method_access).sort());
  const publicOn = settable.some(
    (m) =>
      (choices[m.name] === 'inherit'
        ? defaultMode(m, value, routeAccess)
        : choices[m.name]) === 'public',
  );

  function setAll(mode: Choice) {
    setChoices(Object.fromEntries(settable.map((m) => [m.name, mode])));
  }

  async function save() {
    if (limitBad || limitsBad) return;
    setPending(true);
    setMessage(undefined);
    try {
      const next = await session.request({
        method: 'PUT',
        path: `/data-types/${typeId}/settings`,
        body: {
          allow_repeat_claim: draft.allow_repeat_claim,
          default_order: draft.default_order,
          // The per-method choices replace the older whole-group ones.
          submit_access: null,
          claim_access: null,
          method_access: explicit,
          open_fields: openFields,
          rate_rules: rules,
          public_rate_limit: parsedLimit,
        },
        schema: settingsSchema.refine((v) => v.type_id === typeId),
      });
      onSaved(next);
      setMessage('已保存。');
    } catch (error) {
      setMessage(dataError(error) ?? publicError(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="space-y-4" aria-label="领取规则与接口权限">
      <h3 className="text-sm font-semibold">领取规则</h3>
      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          className="mt-1"
          checked={draft.allow_repeat_claim}
          disabled={!manage || pending}
          onChange={(e) =>
            setDraft({ ...draft, allow_repeat_claim: e.target.checked })
          }
        />
        <span>
          <span className="font-medium">允许重复领取</span>
          <span className="block text-xs text-muted-foreground">
            关闭（默认）：每条数据只会被领走一次，领取后变为“已使用”。开启：领取不改变状态，数据会按顺序轮流发放（领得最少的优先），不会连续取到同一条。
          </span>
        </span>
      </label>
      <label className="block space-y-1.5 text-sm font-medium">
        默认领取顺序
        <select
          className="select mt-1.5 block w-full"
          value={draft.default_order}
          disabled={!manage || pending}
          onChange={(e) =>
            setDraft({
              ...draft,
              default_order: e.target.value as TypeSettings['default_order'],
            })
          }
        >
          {claimOrders.map((order) => (
            <option key={order} value={order}>
              {orderLabels[order]}
            </option>
          ))}
        </select>
        <span className="block text-xs font-normal text-muted-foreground">
          领取时也可以临时指定其他顺序。
        </span>
      </label>

      <h3 className="pt-2 text-sm font-semibold">谁可以调用（按接口）</h3>
      <p className="text-xs leading-5 text-muted-foreground">
        每个接口单独设置。仅成员：只有登录账号或 API
        Token；访问密钥：成员，加上持本模型专属密钥的游客（在下方签发）；公开：任何人无需认证即可调用，请务必设置限流；关闭：任何人（包括管理员）都不能调用，调用会得到
        404。删除、清空等管理接口默认只有管理员，只能选择保持默认或关闭。“默认”表示没有单独设置，按仅成员处理（旧设置过的会保留其结果）。
      </p>
      {manage && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">全部接口：</span>
          {(
            [
              ['全部公开', 'public'],
              ['全部需要密钥', 'key'],
              ['全部仅成员', 'members'],
              ['全部关闭', 'closed'],
              ['恢复默认', 'inherit'],
            ] as const
          ).map(([label, mode]) => (
            <Button
              key={mode}
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() => setAll(mode)}
            >
              {label}
            </Button>
          ))}
        </div>
      )}
      <div className="table-wrap">
        <table className="data-table" aria-label="接口权限">
          <thead>
            <tr>
              <th>接口</th>
              <th>谁可以调用</th>
            </tr>
          </thead>
          <tbody>
            {settable.map((method) => (
              <tr key={method.name}>
                <td>
                  <span className="font-mono text-xs">{method.name}</span>
                  <span className="ml-1.5">{method.label}</span>
                </td>
                <td>
                  <select
                    className="select w-full"
                    aria-label={`${method.name} 权限`}
                    value={choices[method.name] ?? 'inherit'}
                    disabled={!manage || pending}
                    onChange={(e) =>
                      setChoices({
                        ...choices,
                        [method.name]: e.target.value as Choice,
                      })
                    }
                  >
                    <option value="inherit">
                      默认（当前：
                      {accessLabels[defaultMode(method, value, routeAccess)]}）
                    </option>
                    {methodModes.map((mode) => (
                      <option key={mode} value={mode}>
                        {accessLabels[mode]}
                      </option>
                    ))}
                  </select>
                </td>
              </tr>
            ))}
            {managerOnly.map((method) => (
              <tr key={method.name}>
                <td>
                  <span className="font-mono text-xs">{method.name}</span>
                  <span className="ml-1.5">{method.label}</span>
                </td>
                <td>
                  <select
                    className="select w-full"
                    aria-label={`${method.name} 权限`}
                    value={choices[method.name] ?? 'inherit'}
                    disabled={!manage || pending}
                    onChange={(e) =>
                      setChoices({
                        ...choices,
                        [method.name]: e.target.value as Choice,
                      })
                    }
                  >
                    <option value="inherit">仅管理员（默认，不可开放）</option>
                    <option value="closed">{accessLabels.closed}</option>
                  </select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {publicOn && (
        <label className="block space-y-1.5 text-sm font-medium">
          公开访问限流（每个来源地址每分钟最多请求数，留空为不限制）
          <input
            className="select mt-1.5 block w-48"
            inputMode="numeric"
            placeholder="不限制"
            value={limit}
            disabled={!manage || pending}
            aria-invalid={limitBad}
            onChange={(e) => setLimit(e.target.value)}
          />
          {limitBad && (
            <span className="block text-xs text-destructive">
              请输入 1 到 100000 的整数，或留空。
            </span>
          )}
        </label>
      )}
      {publicOn && parsedLimit === null && (
        <p role="note" className="notice text-warning">
          有接口设为公开且未设置限流：任何人都可以不限次数地调用，可能被恶意刷取。
        </p>
      )}
      <RateRules
        fieldsText={fieldsText}
        onFieldsText={setFieldsText}
        rules={rules}
        onRules={setRules}
        methods={[...settable, ...managerOnly].map((m) => ({
          name: m.name,
          label: m.label,
        }))}
        disabled={!manage || pending}
      />
      {message && (
        <p role="status" className="text-sm">
          {message}
        </p>
      )}
      {manage && (
        <Button
          disabled={pending || !dirty || limitBad || limitsBad}
          onClick={() => void save()}
        >
          {pending ? '正在保存…' : '保存规则'}
        </Button>
      )}
    </section>
  );
}
