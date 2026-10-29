import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { settingsSchema, type DataType } from './contracts';
import { stripComments } from './copy-code';
import { accessLabels } from './hooks';
import { openExamples, type ApiAuth, type ApiExamples } from './model';
import { useRouteCatalog, useRoutes } from './routes';
import { useDataBoundary } from './use-data-boundary';

const languages: { key: keyof ApiExamples; label: string }[] = [
  { key: 'curl', label: 'curl' },
  { key: 'python', label: 'Python' },
  { key: 'javascript', label: 'JavaScript' },
];

const commonErrors: [string, string][] = [
  [
    '401 / 403 / 404',
    '凭据无效、没有对应权限；或该路由/模型的权限设置不允许这种调用；方法没有绑定到路由或模型不属于该路由时按 404 返回',
  ],
  ['422 / 413', '参数不符合要求，或整个请求超过 64 KiB'],
  ['429', '公开访问超过每分钟请求上限'],
];
const methodResponses: Record<string, [string, string][]> = {
  create: [
    ['201', '已接收，返回 {"code":201,"message":"success","id":编号}'],
    [
      '409 DATA_DUPLICATE',
      '按模型的去重规则判定为重复数据，已拒绝（不要重发）',
    ],
    ['409 DATA_TYPE_NOT_ACTIVE', '模型未启用或已暂停'],
  ],
  claim: [
    ['200 message=success', '领取成功：data 里是 id 与各字段键值'],
    ['200 message=no_data', '当前没有“未使用”的数据，data 为 null'],
  ],
  updateState: [
    ['200', '已更新'],
    ['404', '该编号不存在，或不是你领取过的数据'],
    ['409 DATA_STATE_CONFLICT', '数据当前的状态不允许这个操作'],
  ],
};

/** How external programs talk to one data model; follows the route and its live access settings. */
export function ApiExample({
  type,
  profile,
}: {
  type: DataType;
  profile: Profile;
}) {
  const authority = useDataBoundary(profile);
  const { session } = useApplication();
  const routes = useRoutes(profile);
  const catalog = useRouteCatalog(profile);
  // Same query key as the rules form: saving a new access mode refreshes these examples at once.
  const settings = useQuery({
    queryKey: ['data', authority, 'settings', type.id],
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/data-types/${type.id}/settings`,
        signal,
        schema: settingsSchema.refine((v) => v.type_id === type.id),
      }),
  });
  const [language, setLanguage] = useState<keyof ApiExamples>('curl');
  const [chosen, setChosen] = useState<string>();
  const [copied, setCopied] = useState(false);
  const route = routes.data?.find((r) => r.id === type.route_id);
  if (!route || !catalog.data || !settings.data)
    return <p className="text-sm text-muted-foreground">正在读取接口信息…</p>;
  const methods = route.methods;
  const method = chosen && methods.includes(chosen) ? chosen : methods[0];
  if (!method)
    return (
      <p className="text-sm text-muted-foreground">
        所属路由“{route.name}”还没有绑定任何方法。
      </p>
    );
  const info = catalog.data.methods.find((m) => m.name === method);
  // Managers-only methods are not in the map and need a signed-in administrator.
  const mode =
    settings.data.method_access[method] === 'closed'
      ? 'closed'
      : (settings.data.effective_access[method] ?? 'members');
  const auth: ApiAuth =
    mode === 'public' ? 'none' : mode === 'key' ? 'key' : 'member'; // closed: shown as members
  const origin = window.location.origin;
  const code = openExamples(
    origin,
    route.code,
    type,
    method,
    auth,
    route.status,
    route.states,
    settings.data.open_fields,
  )[language];
  const authText: Record<ApiAuth, string> = {
    none: '公开：不需要任何认证，请求里不要带 Authorization 头。',
    key: '访问密钥：在上方“访问密钥”里签发，放在 Authorization: Bearer 头里。',
    member:
      info?.group === 'manage'
        ? '仅管理员：用管理员账号登录后的凭据，放在 Authorization: Bearer 头里。'
        : '仅成员：用「API 用户」账号在 API Token 页签发令牌，放在 Authorization: Bearer 头里。',
  };
  return (
    <section className="space-y-3" aria-label="接口调用示例">
      <h3 className="text-sm font-semibold">接口调用示例</h3>
      {type.status !== 'active' && (
        <p className="notice text-warning">
          该模型当前{type.status === 'draft' ? '是草稿' : '已暂停'}
          ，启用后才能接收数据。
        </p>
      )}
      <p className="text-xs text-muted-foreground" role="status">
        所属路由 <strong>{route.name}</strong>（
        <code>/api/v1/{route.code}</code>
        ）。这个接口当前的权限：<strong>{accessLabels[mode]}</strong>
        。在上方“谁可以调用”里修改并保存后，示例会自动更新。
      </p>
      {mode === 'closed' && (
        <p className="notice text-warning" role="note">
          这个接口已关闭：任何人（包括管理员）调用都会得到
          404。下面的示例仅供对照，需要时在上方“谁可以调用”里改回。
        </p>
      )}
      <div
        role="tablist"
        aria-label="接口方法"
        className="flex flex-wrap gap-1"
      >
        {methods.map((name) => (
          <button
            key={name}
            role="tab"
            aria-selected={method === name}
            title={
              catalog.data.methods.find((m) => m.name === name)?.summary ??
              undefined
            }
            className={`rounded-full border px-3 py-1 text-sm ${
              method === name
                ? 'border-primary bg-primary-soft font-medium text-primary'
                : 'border-border hover:bg-muted'
            }`}
            onClick={() => setChosen(name)}
          >
            {catalog.data.methods.find((m) => m.name === name)?.label ?? name}
            <span className="ml-1 font-mono text-xs opacity-70">{name}</span>
          </button>
        ))}
      </div>
      <p className="text-sm text-muted-foreground">
        {authText[auth]}
        {auth === 'member' && info?.group !== 'manage' && (
          <Link to="/tokens" className="ml-1 text-primary hover:underline">
            去签发 →
          </Link>
        )}
        {auth === 'none' && <span className="ml-1">建议同时设置限流。</span>}
      </p>
      <p className="text-xs text-muted-foreground">
        地址{' '}
        <code>
          /api/v1/{route.code}/{method}
        </code>
        ；模型代码 <code>{type.code}</code> 放在请求的 <code>model</code>{' '}
        参数里。
      </p>
      <div className="flex items-center justify-between gap-2">
        <div role="tablist" aria-label="语言" className="flex gap-1">
          {languages.map((t) => (
            <button
              key={t.key}
              role="tab"
              aria-selected={language === t.key}
              className={`rounded-md px-3 py-1 text-sm ${
                language === t.key
                  ? 'bg-primary-soft font-medium text-primary'
                  : 'text-muted-foreground hover:bg-muted'
              }`}
              onClick={() => setLanguage(t.key)}
            >
              {t.label}
            </button>
          ))}
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            void navigator.clipboard
              ?.writeText(stripComments(code, language))
              .then(() => {
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              });
          }}
        >
          <Icon name="copy" />
          {copied ? '已复制' : '复制'}
        </Button>
      </div>
      <pre
        aria-label={`${language} 示例`}
        className="max-h-80 overflow-auto rounded-md bg-muted p-3 text-xs leading-5"
      >
        {code}
      </pre>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>响应</th>
              <th>含义</th>
            </tr>
          </thead>
          <tbody>
            {[
              ...(methodResponses[method] ?? [['200', '成功']]),
              ...commonErrors,
            ].map(([status, meaning]) => (
              <tr key={status}>
                <td className="whitespace-nowrap">{status}</td>
                <td>{meaning}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
