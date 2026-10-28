import { useState } from 'react';
import { z } from 'zod';
import { useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { Modal } from '@/components/ui/dialog';
import { ApiError } from '@/lib/http';
import { accessModes, allows, dataError } from './contracts';
import { accessLabels, formatTime } from './hooks';
import {
  accessGroups,
  baseStateNames,
  baseStates,
  defaultStates,
  groupLabels,
  methodReason,
  routeSchema,
  useRouteCatalog,
  useRoutes,
  type DataRoute,
  type RouteCatalog,
  type StateNames,
} from './routes';
import { useDataBoundary } from './use-data-boundary';

type Draft = {
  id?: string;
  revision?: number;
  code: string;
  name: string;
  preset: string;
  status: boolean;
  claimable: boolean;
  editable: boolean;
  methods: string[];
  access: DataRoute['access'];
  rateLimit: string;
  states: StateNames;
  lease: string;
};

const members = {
  submit: 'members',
  claim: 'members',
  read: 'members',
  edit: 'members',
} as const;

function fromPreset(catalog: RouteCatalog, code: string): Draft {
  const preset = catalog.presets.find((p) => p.code === code);
  return {
    code: '',
    name: '',
    preset: code,
    status: preset?.status ?? false,
    claimable: preset?.claimable ?? false,
    editable: preset?.editable ?? false,
    methods: [...(preset?.methods ?? ['create', 'get', 'list'])],
    access: { ...members },
    rateLimit: '',
    states: preset?.states ?? defaultStates,
    lease: preset?.lease_seconds == null ? '' : String(preset.lease_seconds),
  };
}

function failure(error: unknown) {
  if (error instanceof ApiError && error.code === 'REAUTH_CANCELLED')
    return '已取消密码验证，操作未执行。';
  if (error instanceof ApiError && error.code === 'DATA_ROUTE_CONFLICT')
    return '路由代码已存在，或配置已被修改，请刷新后重试。';
  if (error instanceof ApiError && error.code === 'DATA_ROUTE_NOT_EMPTY')
    return '该路由下还有数据模型，请先删除或迁移它们。';
  if (error instanceof ApiError && error.status === 422)
    return '配置不合法：请检查路由代码、方法与能力是否匹配。';
  return dataError(error) ?? publicError(error);
}

export function RoutesPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { queries } = useApplication();
  const routes = useRoutes(profile);
  const catalog = useRouteCatalog(profile);
  const [editing, setEditing] = useState<Draft>();
  const [notice, setNotice] = useState<string>();
  const manage = allows(profile, 'data.type.manage');
  const refresh = () =>
    queries.invalidateQueries({ queryKey: ['data', authority, 'routes'] });
  if (!allows(profile, 'data.type.read'))
    return <p role="alert">当前账号没有查看权限。</p>;
  return (
    <main className="space-y-5">
      <div className="page-head">
        <div>
          <h1 className="page-title">接口路由</h1>
          <p className="page-desc">
            路由是最外层的接口地址（如
            /api/v1/open）。在路由上绑定方法（新增、查询、领取、改状态……），路由下面才是真正存数据的数据模型，调用时用{' '}
            <code>model</code> 参数指定模型。
          </p>
        </div>
        {manage && catalog.data && (
          <Button onClick={() => setEditing(fromPreset(catalog.data, 'pool'))}>
            <Icon name="plus" />
            新建路由
          </Button>
        )}
      </div>
      {notice && (
        <p role="status" className="notice">
          {notice}
        </p>
      )}
      <section className="panel !p-0 overflow-hidden">
        {routes.isPending ? (
          <p role="status" className="p-6 text-sm text-muted-foreground">
            正在读取路由…
          </p>
        ) : routes.isError ? (
          <div className="space-y-3 p-6">
            <p role="alert">
              {dataError(routes.error) ?? publicError(routes.error)}
            </p>
            <Button variant="outline" onClick={() => void routes.refetch()}>
              重新读取
            </Button>
          </div>
        ) : (
          <div className="table-wrap !rounded-none !border-0">
            <table className="data-table">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>接口地址</th>
                  <th>能力</th>
                  <th>方法</th>
                  <th>模型数</th>
                  <th>更新时间</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {routes.data.map((route) => (
                  <tr key={route.id}>
                    <td className="font-medium">{route.name}</td>
                    <td className="font-mono text-xs">
                      /api/v1/{route.code}/&lt;方法&gt;
                    </td>
                    <td className="text-muted-foreground">
                      {[
                        '自增编号',
                        route.status && '状态',
                        route.claimable && '可领取',
                        route.editable && '可修改',
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </td>
                    <td className="max-w-xs text-xs text-muted-foreground">
                      {route.methods.join('、')}
                    </td>
                    <td>{route.models}</td>
                    <td className="whitespace-nowrap text-muted-foreground">
                      {formatTime(route.updated_at)}
                    </td>
                    <td className="whitespace-nowrap text-right">
                      {manage && (
                        <button
                          className="text-primary hover:underline"
                          onClick={() =>
                            setEditing({
                              id: route.id,
                              revision: route.revision,
                              code: route.code,
                              name: route.name,
                              preset: route.preset,
                              status: route.status,
                              claimable: route.claimable,
                              editable: route.editable,
                              methods: route.methods,
                              access: route.access,
                              states: route.states,
                              lease:
                                route.lease_seconds === null
                                  ? ''
                                  : String(route.lease_seconds),
                              rateLimit:
                                route.public_rate_limit === null
                                  ? ''
                                  : String(route.public_rate_limit),
                            })
                          }
                        >
                          编辑
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      {editing && catalog.data && (
        <RouteEditor
          initial={editing}
          catalog={catalog.data}
          models={routes.data?.find((r) => r.id === editing.id)?.models ?? 0}
          onClose={() => setEditing(undefined)}
          onDone={(message) => {
            setEditing(undefined);
            setNotice(message);
            void refresh();
          }}
        />
      )}
    </main>
  );
}

function RouteEditor({
  initial,
  catalog,
  models,
  onClose,
  onDone,
}: {
  initial: Draft;
  catalog: RouteCatalog;
  models: number;
  onClose: () => void;
  onDone: (message: string) => void;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [draft, setDraft] = useState(initial);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const creating = initial.id === undefined;
  const limit = draft.rateLimit.trim() === '' ? null : Number(draft.rateLimit);
  const limitBad =
    limit !== null && (!Number.isInteger(limit) || limit < 1 || limit > 100000);
  const codeBad = creating && !/^[a-z][a-z0-9_-]{2,31}$/.test(draft.code);
  const methodBad = catalog.methods.some(
    (m) => draft.methods.includes(m.name) && methodReason(catalog, m, draft),
  );
  const leaseNumber = draft.lease.trim() === '' ? null : Number(draft.lease);
  const leaseBad =
    leaseNumber !== null &&
    (!draft.claimable ||
      !Number.isInteger(leaseNumber) ||
      leaseNumber < 10 ||
      leaseNumber > 604800);
  const stateCodes = baseStates.map((b) => draft.states[b].code);
  const statesBad =
    draft.status &&
    (new Set(stateCodes).size !== 4 ||
      baseStates.some(
        (b) =>
          !/^[a-z][a-z0-9_]{0,23}$/.test(draft.states[b].code) ||
          draft.states[b].label.trim() === '' ||
          draft.states[b].label.length > 20,
      ));
  const invalid =
    leaseBad ||
    statesBad ||
    codeBad ||
    limitBad ||
    methodBad ||
    draft.name.trim() === '' ||
    draft.methods.length === 0;

  function change(next: Partial<Draft>) {
    const merged = { ...draft, ...next };
    if (!merged.status) merged.claimable = false;
    // Capabilities changed: methods that no longer fit are unbound automatically.
    merged.methods = merged.methods.filter((name) => {
      const method = catalog.methods.find((m) => m.name === name);
      return method && !methodReason(catalog, method, merged);
    });
    setDraft(merged);
  }

  function choosePreset(code: string) {
    const next = fromPreset(catalog, code);
    setDraft({ ...next, code: draft.code, name: draft.name });
  }

  async function save() {
    setPending(true);
    setMessage(undefined);
    try {
      const body = {
        code: draft.code,
        name: draft.name.trim(),
        preset: draft.preset,
        status: draft.status,
        claimable: draft.claimable,
        editable: draft.editable,
        methods: draft.methods,
        access: draft.access,
        public_rate_limit: limit,
        states: draft.states,
        lease_seconds: draft.claimable ? leaseNumber : null,
        ...(creating ? {} : { expected_revision: draft.revision }),
      };
      await withReauth(() =>
        session.request({
          method: creating ? 'POST' : 'PUT',
          path: creating ? '/data-routes' : `/data-routes/${draft.id}`,
          body,
          schema: routeSchema,
        }),
      );
      onDone(creating ? `路由“${draft.name}”已创建。` : '路由已保存。');
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }

  async function remove() {
    if (!window.confirm(`确定删除路由“${draft.name}”？`)) return;
    setPending(true);
    setMessage(undefined);
    try {
      await withReauth(() =>
        session.request({
          method: 'DELETE',
          path: `/data-routes/${draft.id}`,
          schema: z.object({}),
        }),
      );
      onDone(`路由“${draft.name}”已删除。`);
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <>
      <Modal
        title={creating ? '新建路由' : `编辑路由：${initial.name}`}
        onClose={onClose}
        wide
      >
        <div className="space-y-5">
          {message && (
            <p role="alert" className="notice text-destructive">
              {message}
            </p>
          )}
          {creating && (
            <section className="space-y-2">
              <h3 className="text-sm font-semibold">先选一个预设</h3>
              <div className="grid gap-2 sm:grid-cols-2">
                {catalog.presets.map((preset) => (
                  <button
                    key={preset.code}
                    disabled={!preset.available || pending}
                    onClick={() => choosePreset(preset.code)}
                    className={`rounded-lg border p-3 text-left text-sm ${
                      draft.preset === preset.code
                        ? 'border-primary bg-primary-soft'
                        : 'border-border hover:bg-muted'
                    } disabled:opacity-50`}
                  >
                    <span className="block font-medium">{preset.label}</span>
                    <span className="block text-xs text-muted-foreground">
                      {preset.summary}
                    </span>
                  </button>
                ))}
              </div>
            </section>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block space-y-1.5 text-sm font-medium">
              名称
              <input
                className="select mt-1.5 block w-full"
                value={draft.name}
                maxLength={100}
                disabled={pending}
                onChange={(e) => change({ name: e.target.value })}
              />
            </label>
            <label className="block space-y-1.5 text-sm font-medium">
              路由代码（接口地址的一部分，创建后不可改）
              <input
                className="select mt-1.5 block w-full font-mono"
                value={draft.code}
                maxLength={32}
                disabled={pending || !creating}
                aria-invalid={codeBad}
                placeholder="如 cards、logs"
                onChange={(e) => change({ code: e.target.value })}
              />
              {creating && draft.code !== '' && codeBad && (
                <span className="block text-xs font-normal text-destructive">
                  小写字母开头，只能含小写字母、数字、下划线和短横线，3–32 位。
                </span>
              )}
            </label>
          </div>

          <section className="space-y-2">
            <h3 className="text-sm font-semibold">
              能力（决定有哪些保留字段）
            </h3>
            <p className="text-xs text-muted-foreground">
              保留字段由平台填写，数据模型的字段不能与之同名：
              {catalog.reserved_fields.join('、')}。
            </p>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={draft.status}
                disabled={pending}
                onChange={(e) => change({ status: e.target.checked })}
              />
              <span>
                <span className="font-medium">状态</span>
                <span className="block text-xs text-muted-foreground">
                  数据有状态（未使用/已使用/已禁用/已成功），提供保留字段
                  status。关闭后不能绑定“更新状态”“状态统计”等方法。
                </span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={draft.claimable}
                disabled={pending || !draft.status}
                onChange={(e) => change({ claimable: e.target.checked })}
              />
              <span>
                <span className="font-medium">可领取</span>
                <span className="block text-xs text-muted-foreground">
                  需要先开启“状态”。开启后可绑定“领取”“放回”。
                </span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={draft.editable}
                disabled={pending}
                onChange={(e) => change({ editable: e.target.checked })}
              />
              <span>
                <span className="font-medium">可修改</span>
                <span className="block text-xs text-muted-foreground">
                  数据可以修改、删除（每次修改都会重新加密，并带版本号防止互相覆盖）。开启后可绑定“修改”“新增或修改”“原子加减”“删除”“批量删除”“清空”，并多出保留字段
                  updated_at、version。
                </span>
              </span>
            </label>
          </section>

          {draft.status && (
            <section className="space-y-2">
              <h3 className="text-sm font-semibold">状态的叫法</h3>
              <p className="text-xs text-muted-foreground">
                数据有四种固定的状态，这里给每种起这个路由自己的名字（接口里用“代码”，界面里显示“名称”）。例如任务队列：未使用=待处理、已使用=处理中、已成功=已完成、已禁用=失败。代码只能是小写字母开头的字母、数字、下划线，四个不能重复。
              </p>
              <div className="space-y-2">
                {baseStates.map((base) => (
                  <div
                    key={base}
                    className="grid items-center gap-2 text-sm sm:grid-cols-[1fr_9rem_9rem]"
                  >
                    <span className="text-muted-foreground">
                      {baseStateNames[base]}
                    </span>
                    <input
                      className="select font-mono"
                      aria-label={`${base}的代码`}
                      value={draft.states[base].code}
                      disabled={pending}
                      onChange={(e) =>
                        change({
                          states: {
                            ...draft.states,
                            [base]: {
                              ...draft.states[base],
                              code: e.target.value,
                            },
                          },
                        })
                      }
                    />
                    <input
                      className="select"
                      aria-label={`${base}的名称`}
                      value={draft.states[base].label}
                      maxLength={20}
                      disabled={pending}
                      onChange={(e) =>
                        change({
                          states: {
                            ...draft.states,
                            [base]: {
                              ...draft.states[base],
                              label: e.target.value,
                            },
                          },
                        })
                      }
                    />
                  </div>
                ))}
              </div>
              {statesBad && (
                <p className="text-xs text-destructive">
                  状态代码需唯一、以小写字母开头（字母/数字/下划线，最长 24
                  位），名称 1–20 个字。
                </p>
              )}
              {draft.claimable && (
                <label className="block space-y-1.5 text-sm font-medium">
                  领取超时自动放回（秒，留空为不限制）
                  <input
                    className="select mt-1.5 block w-48"
                    inputMode="numeric"
                    placeholder="不限制"
                    aria-label="领取超时秒数"
                    value={draft.lease}
                    disabled={pending}
                    aria-invalid={leaseBad}
                    onChange={(e) => change({ lease: e.target.value })}
                  />
                  <span className="block text-xs font-normal text-muted-foreground">
                    领走的数据超过这个时间还没回报结果，就自动回到“
                    {draft.states.unused.label}”，可被别人领取（10–604800 秒）。
                  </span>
                </label>
              )}
            </section>
          )}

          <section className="space-y-2">
            <h3 className="text-sm font-semibold">绑定的方法</h3>
            <p className="text-xs text-muted-foreground">
              每个方法对应接口地址 /api/v1/{draft.code || '路由代码'}
              /方法名。灰色的方法当前不满足条件，原因写在后面。
            </p>
            <div className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
              {catalog.methods.map((method) => {
                const reason = methodReason(catalog, method, draft);
                return (
                  <label
                    key={method.name}
                    className={`flex items-start gap-2 text-sm ${reason ? 'opacity-55' : ''}`}
                  >
                    <input
                      type="checkbox"
                      className="mt-1"
                      checked={draft.methods.includes(method.name)}
                      disabled={pending || reason !== null}
                      onChange={(e) =>
                        change({
                          methods: e.target.checked
                            ? [...draft.methods, method.name]
                            : draft.methods.filter((m) => m !== method.name),
                        })
                      }
                    />
                    <span>
                      <span className="font-mono">{method.name}</span>
                      <span className="ml-1.5">{method.label}</span>
                      <span className="block text-xs text-muted-foreground">
                        {reason ?? method.summary}
                      </span>
                    </span>
                  </label>
                );
              })}
            </div>
          </section>

          <section className="space-y-2">
            <h3 className="text-sm font-semibold">谁可以调用</h3>
            <p className="text-xs text-muted-foreground">
              仅成员：登录账号或 API
              Token。访问密钥：成员，加上持模型专属密钥的游客。公开：任何人，无需认证。单个模型可以覆盖“写入”和“领取与改状态”。“修改”里：成员只能改自己提交的数据，管理员和路由放开的游客可改任意一条；删除、批量删除、清空永远只有管理员能调用，不受这里的设置影响。
            </p>
            <div className="grid gap-3 sm:grid-cols-2">
              {accessGroups.map((group) => (
                <label
                  key={group}
                  className="block space-y-1.5 text-sm font-medium"
                >
                  {groupLabels[group]}
                  <select
                    className="select mt-1.5 block w-full"
                    aria-label={`${groupLabels[group]}权限`}
                    value={draft.access[group]}
                    disabled={pending}
                    onChange={(e) =>
                      change({
                        access: {
                          ...draft.access,
                          [group]: e.target
                            .value as DataRoute['access']['submit'],
                        },
                      })
                    }
                  >
                    {accessModes.map((mode) => (
                      <option key={mode} value={mode}>
                        {accessLabels[mode]}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            <label className="block space-y-1.5 text-sm font-medium">
              公开访问限流（每个来源地址每分钟最多请求数，留空为不限制）
              <input
                className="select mt-1.5 block w-48"
                inputMode="numeric"
                placeholder="不限制"
                value={draft.rateLimit}
                disabled={pending}
                aria-invalid={limitBad}
                onChange={(e) => change({ rateLimit: e.target.value })}
              />
            </label>
          </section>

          <div className="flex flex-wrap justify-between gap-2 border-t border-border pt-4">
            <div>
              {!creating && initial.code !== 'open' && models === 0 && (
                <Button
                  variant="outline"
                  className="text-destructive"
                  disabled={pending}
                  onClick={() => void remove()}
                >
                  <Icon name="trash" />
                  删除路由
                </Button>
              )}
            </div>
            <div className="flex gap-2">
              <Button variant="outline" onClick={onClose} disabled={pending}>
                取消
              </Button>
              <Button disabled={pending || invalid} onClick={() => void save()}>
                {pending ? '正在保存…' : creating ? '创建路由' : '保存'}
              </Button>
            </div>
          </div>
        </div>
      </Modal>
      {dialog}
    </>
  );
}
