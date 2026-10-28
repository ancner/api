import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useApplication } from '@/app/context';
import { publicError } from '@/features/auth/feedback';
import { Button } from '@/components/ui/button';
import {
  accessModes,
  claimOrders,
  dataError,
  settingsSchema,
  type DataType,
  type TypeSettings,
} from './contracts';
import { accessLabels, orderLabels } from './hooks';
import { useDataBoundary } from './use-data-boundary';
import type { Profile } from '@/features/auth/profile';

/** Per-model claim rules and who may submit / claim (managers edit, others read). */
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
  if (settings.isPending)
    return <p className="text-sm text-muted-foreground">正在读取领取规则…</p>;
  if (settings.isError)
    return (
      <p role="alert" className="text-sm text-destructive">
        {dataError(settings.error) ?? publicError(settings.error)}
      </p>
    );
  return (
    <RulesForm
      key={settings.data.updated_at ?? 'default'}
      typeId={type.id}
      value={settings.data}
      manage={manage}
      onSaved={(next) => queries.setQueryData(key, next)}
    />
  );
}

function RulesForm({
  typeId,
  value,
  manage,
  onSaved,
}: {
  typeId: string;
  value: TypeSettings;
  manage: boolean;
  onSaved: (next: TypeSettings) => void;
}) {
  const { session } = useApplication();
  const [draft, setDraft] = useState(value);
  const [limit, setLimit] = useState(
    value.public_rate_limit === null ? '' : String(value.public_rate_limit),
  );
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const parsedLimit = limit.trim() === '' ? null : Number(limit);
  const limitBad =
    parsedLimit !== null &&
    (!Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 100000);
  const dirty =
    draft.allow_repeat_claim !== value.allow_repeat_claim ||
    draft.default_order !== value.default_order ||
    draft.submit_access !== value.submit_access ||
    draft.claim_access !== value.claim_access ||
    parsedLimit !== value.public_rate_limit;
  const inherited = {
    submit_access: value.effective_submit_access,
    claim_access: value.effective_claim_access,
  };
  // Without an override a model follows its route; its own value only differs when set.
  const publicOn =
    (draft.submit_access ?? inherited.submit_access) === 'public' ||
    (draft.claim_access ?? inherited.claim_access) === 'public';

  async function save() {
    if (limitBad) return;
    setPending(true);
    setMessage(undefined);
    try {
      const next = await session.request({
        method: 'PUT',
        path: `/data-types/${typeId}/settings`,
        body: {
          allow_repeat_claim: draft.allow_repeat_claim,
          default_order: draft.default_order,
          submit_access: draft.submit_access,
          claim_access: draft.claim_access,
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
    <section className="space-y-4" aria-label="领取规则与访问权限">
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

      <h3 className="pt-2 text-sm font-semibold">谁可以存取</h3>
      {manage && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">快速设置：</span>
          {(
            [
              ['完全公开（无需任何认证）', 'public'],
              ['需要访问密钥', 'key'],
              ['仅成员', 'members'],
              ['跟随路由', null],
            ] as const
          ).map(([label, mode]) => (
            <Button
              key={mode ?? 'inherit'}
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() =>
                setDraft({ ...draft, submit_access: mode, claim_access: mode })
              }
            >
              {label}
            </Button>
          ))}
        </div>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        {(
          [
            ['submit_access', '提交数据'],
            ['claim_access', '领取数据'],
          ] as const
        ).map(([field, label]) => (
          <label key={field} className="block space-y-1.5 text-sm font-medium">
            {label}
            <select
              className="select mt-1.5 block w-full"
              aria-label={`${label}权限`}
              value={draft[field] ?? 'inherit'}
              disabled={!manage || pending}
              onChange={(e) =>
                setDraft({
                  ...draft,
                  [field]:
                    e.target.value === 'inherit'
                      ? null
                      : (e.target.value as TypeSettings['submit_access']),
                })
              }
            >
              <option value="inherit">
                跟随路由（当前：{accessLabels[inherited[field]]}）
              </option>
              {accessModes.map((mode) => (
                <option key={mode} value={mode}>
                  {accessLabels[mode]}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      <p className="text-xs leading-5 text-muted-foreground">
        默认跟随所属路由的权限，这里可以只为本模型单独覆盖。仅成员：只有登录账号或
        API Token
        能调用。访问密钥：成员，加上持本模型专属密钥的游客（在下方签发）。公开：任何人无需任何认证即可调用，请务必设置限流。
      </p>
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
          公开访问且未设置限流：任何人都可以不限次数地提交或领取，可能被恶意刷取。
        </p>
      )}
      {message && (
        <p role="status" className="text-sm">
          {message}
        </p>
      )}
      {manage && (
        <Button
          disabled={pending || !dirty || limitBad}
          onClick={() => void save()}
        >
          {pending ? '正在保存…' : '保存规则'}
        </Button>
      )}
    </section>
  );
}
