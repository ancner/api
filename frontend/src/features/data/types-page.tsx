import { useState } from 'react';
import { Link, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { Modal } from '@/components/ui/dialog';
import { ApiError } from '@/lib/http';
import {
  allows,
  dataError,
  rawEnvelope,
  typeSchema,
  type DataType,
} from './contracts';
import { formatTime, statusClass, statusLabels, useAllTypes } from './hooks';
import { ModelDesigner } from './model-designer';
import {
  emptyDesign,
  fromType,
  validateDesign,
  type DesignerValue,
  kindLabels,
  toDefinition,
  typeColumns,
  type FieldKind,
} from './model';
import { useDataBoundary } from './use-data-boundary';

function failure(error: unknown) {
  if (error instanceof ApiError && error.code === 'REAUTH_CANCELLED')
    return '已取消密码验证，操作未执行。';
  if (error instanceof ApiError && error.status === 409)
    return '模型代码已存在，或版本已变化，请刷新后重试。';
  return dataError(error) ?? publicError(error);
}

export function TypesPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { queries } = useApplication();
  const types = useAllTypes(profile);
  const [creating, setCreating] = useState<DesignerValue>();
  const [viewing, setViewing] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const manage = allows(profile, 'data.type.manage');
  const refresh = () =>
    queries.invalidateQueries({ queryKey: ['data', authority, 'types'] });
  if (!allows(profile, 'data.type.read'))
    return <p role="alert">当前账号没有数据模型查看权限。</p>;
  const selected = types.data?.find((t) => t.id === viewing);
  return (
    <main className="space-y-5">
      <div className="page-head">
        <div>
          <h1 className="page-title">数据模型</h1>
          <p className="page-desc">
            先定义“要收集什么数据”：有哪些字段、怎样判断重复、列表里显示哪些列。启用后即可接收数据。
          </p>
        </div>
        {manage && (
          <Button onClick={() => setCreating({ ...emptyDesign })}>
            <Icon name="plus" />
            新建数据模型
          </Button>
        )}
      </div>
      {notice && (
        <p role="status" className="notice">
          {notice}
        </p>
      )}
      <section className="panel space-y-4 !p-0 overflow-hidden">
        {types.isPending ? (
          <p role="status" className="p-6 text-sm text-muted-foreground">
            正在读取数据模型…
          </p>
        ) : types.isError ? (
          <div className="space-y-3 p-6">
            <p role="alert">
              {dataError(types.error) ?? publicError(types.error)}
            </p>
            <Button variant="outline" onClick={() => void types.refetch()}>
              重新读取
            </Button>
          </div>
        ) : types.data.length === 0 ? (
          <div className="space-y-3 p-10 text-center">
            <p className="font-medium">还没有数据模型</p>
            <p className="text-sm text-muted-foreground">
              {manage
                ? '点击右上角“新建数据模型”开始，通常几十秒即可完成。'
                : '请联系超级管理员创建数据模型。'}
            </p>
          </div>
        ) : (
          <div className="table-wrap !rounded-none !border-0">
            <table className="data-table">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>代码</th>
                  <th>状态</th>
                  <th>字段</th>
                  <th>去重</th>
                  <th>更新时间</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {types.data.map((type) => (
                  <tr
                    key={type.id}
                    data-clickable="true"
                    onClick={() => setViewing(type.id)}
                  >
                    <td className="font-medium">{type.name}</td>
                    <td className="font-mono text-xs text-muted-foreground">
                      {type.code}
                    </td>
                    <td>
                      <span className={statusClass[type.status]}>
                        {statusLabels[type.status]}
                      </span>
                    </td>
                    <td>{type.definition.fields.length}</td>
                    <td className="text-muted-foreground">
                      {type.definition.mode === 'fields'
                        ? `按 ${type.definition.pointers.map((p) => p.slice(1)).join('+')}`
                        : '整条内容'}
                    </td>
                    <td className="whitespace-nowrap text-muted-foreground">
                      {formatTime(type.updated_at)}
                    </td>
                    <td className="whitespace-nowrap text-right">
                      {type.status === 'active' && (
                        <Link
                          to={`/data?type=${type.id}`}
                          className="text-primary hover:underline"
                          onClick={(e) => e.stopPropagation()}
                        >
                          查看数据
                        </Link>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      {creating && (
        <CreateDialog
          initial={creating}
          onClose={() => setCreating(undefined)}
          onCreated={(type) => {
            setCreating(undefined);
            setNotice(
              `数据模型“${type.name}”已创建为草稿，启用后才能接收数据。`,
            );
            void refresh();
            setViewing(type.id);
          }}
        />
      )}
      {selected && (
        <TypeDrawer
          key={`${selected.id}:${selected.revision}`}
          type={selected}
          manage={manage}
          onClose={() => setViewing(undefined)}
          onChanged={(message) => {
            setNotice(message);
            void refresh();
          }}
          onClone={(draft) => {
            setViewing(undefined);
            setCreating(draft);
          }}
        />
      )}
    </main>
  );
}

function CreateDialog({
  initial,
  onClose,
  onCreated,
}: {
  initial: DesignerValue;
  onClose: () => void;
  onCreated: (type: DataType) => void;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [value, setValue] = useState(initial);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const problem = validateDesign(value, false);
  async function create() {
    if (problem) return setMessage(problem);
    setPending(true);
    setMessage(undefined);
    try {
      const body = rawEnvelope(
        { code: value.code, name: value.name.trim() },
        'definition',
        JSON.stringify(toDefinition(value)),
      );
      const type = await withReauth(() =>
        session.request({
          method: 'POST',
          path: '/data-types',
          body,
          schema: typeSchema.refine(
            (v) => v.code === value.code && v.status === 'draft',
          ),
        }),
      );
      onCreated(type);
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      <Modal title="新建数据模型" onClose={onClose} wide>
        <div className="space-y-5">
          <ModelDesigner value={value} onChange={setValue} disabled={pending} />
          {message && (
            <p role="alert" className="notice text-destructive">
              {message}
            </p>
          )}
          <div className="flex justify-end gap-2 border-t border-border pt-4">
            <Button variant="outline" onClick={onClose} disabled={pending}>
              取消
            </Button>
            <Button
              onClick={() => void create()}
              disabled={pending || Boolean(problem)}
            >
              {pending ? '正在创建…' : '创建数据模型'}
            </Button>
          </div>
        </div>
      </Modal>
      {dialog}
    </>
  );
}

function TypeDrawer({
  type,
  manage,
  onClose,
  onChanged,
  onClone,
}: {
  type: DataType;
  manage: boolean;
  onClose: () => void;
  onChanged: (message: string) => void;
  onClone: (draft: DesignerValue) => void;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const [editing, setEditing] = useState<DesignerValue>();
  const columns = typeColumns(type);
  const draft = fromType(type);

  async function setStatus(status: 'active' | 'paused') {
    setPending(true);
    setMessage(undefined);
    try {
      await withReauth(() =>
        session.request({
          method: 'PUT',
          path: `/data-types/${type.id}/status`,
          body: { expected_revision: type.revision, status },
          schema: typeSchema.refine(
            (v) => v.id === type.id && v.status === status,
          ),
        }),
      );
      onChanged(
        status === 'active'
          ? `“${type.name}”已启用，现在可以接收数据。`
          : `“${type.name}”已暂停接收，已有数据不受影响。`,
      );
      onClose();
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }
  async function saveDraft() {
    if (!editing) return;
    const problem = validateDesign(editing, true);
    if (problem) return setMessage(problem);
    setPending(true);
    setMessage(undefined);
    try {
      await withReauth(() =>
        session.request({
          method: 'PUT',
          path: `/data-types/${type.id}/definition`,
          body: rawEnvelope(
            { expected_revision: type.revision },
            'definition',
            JSON.stringify(toDefinition(editing)),
          ),
          schema: typeSchema.refine((v) => v.id === type.id),
        }),
      );
      onChanged(`“${type.name}”的草稿已保存。`);
      onClose();
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }
  const cloneName = `${type.name}（新版本）`;
  const cloneCode = `${type.code}_v2`.slice(0, 64);
  return (
    <>
      <Modal
        variant="drawer"
        title={type.name}
        description={`代码 ${type.code} · 版本 ${type.revision}`}
        onClose={onClose}
        wide={Boolean(editing)}
      >
        <div className="space-y-5">
          <div className="flex flex-wrap items-center gap-2">
            <span className={statusClass[type.status]}>
              {statusLabels[type.status]}
            </span>
            <span className="text-xs text-muted-foreground">
              创建于 {formatTime(type.created_at)}
              {type.frozen_at && ` · 启用后配置已固定`}
            </span>
          </div>
          {message && (
            <p role="alert" className="notice text-destructive">
              {message}
            </p>
          )}
          {editing ? (
            <>
              <ModelDesigner
                value={editing}
                onChange={setEditing}
                codeLocked
                disabled={pending}
              />
              <div className="flex justify-end gap-2">
                <Button
                  variant="outline"
                  disabled={pending}
                  onClick={() => setEditing(undefined)}
                >
                  放弃修改
                </Button>
                <Button disabled={pending} onClick={() => void saveDraft()}>
                  保存草稿
                </Button>
              </div>
            </>
          ) : (
            <>
              <section>
                <h3 className="mb-2 text-sm font-semibold">字段</h3>
                {columns.length === 0 ? (
                  <p className="text-sm text-muted-foreground">
                    该模型没有声明字段，数据以任意 JSON 对象提交。
                  </p>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>字段</th>
                          <th>类型</th>
                          <th>必填</th>
                          <th>去重</th>
                          <th>列表显示</th>
                        </tr>
                      </thead>
                      <tbody>
                        {columns.map((c) => (
                          <tr key={c.pointer}>
                            <td className="font-mono text-xs">
                              {c.pointer.slice(1)}
                            </td>
                            <td>
                              {c.kind === 'json'
                                ? '多类型'
                                : kindLabels[c.kind as FieldKind]}
                            </td>
                            <td>{c.required ? '是' : ''}</td>
                            <td>{c.unique ? '是' : ''}</td>
                            <td>{c.shown ? '是' : ''}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
              <p className="text-sm text-muted-foreground">
                去重：
                {type.definition.mode === 'fields'
                  ? `按字段 ${type.definition.pointers.map((p) => p.slice(1)).join('、')} 判断`
                  : '整条内容完全一致才算重复'}
                ，范围为
                {type.definition.scope === 'type'
                  ? '所有提交者之间'
                  : '同一提交者自己的数据'}
                。
              </p>
              {manage && (
                <div className="flex flex-wrap gap-2 border-t border-border pt-4">
                  {type.status === 'draft' && (
                    <>
                      <Button
                        disabled={pending}
                        onClick={() => void setStatus('active')}
                      >
                        启用并开始接收
                      </Button>
                      <Button
                        variant="outline"
                        disabled={pending || !draft}
                        title={
                          draft
                            ? undefined
                            : '该草稿使用了设计器不支持的高级配置'
                        }
                        onClick={() =>
                          draft &&
                          setEditing({
                            ...draft,
                            name: type.name,
                            code: type.code,
                          })
                        }
                      >
                        修改草稿
                      </Button>
                    </>
                  )}
                  {type.status === 'active' && (
                    <Button
                      variant="outline"
                      disabled={pending}
                      onClick={() => void setStatus('paused')}
                    >
                      暂停接收
                    </Button>
                  )}
                  {type.status === 'paused' && (
                    <Button
                      disabled={pending}
                      onClick={() => void setStatus('active')}
                    >
                      恢复接收
                    </Button>
                  )}
                  <Button
                    variant="outline"
                    disabled={pending || !draft}
                    title={
                      draft ? undefined : '该模型使用了设计器不支持的高级配置'
                    }
                    onClick={() =>
                      draft &&
                      onClone({ ...draft, name: cloneName, code: cloneCode })
                    }
                  >
                    <Icon name="copy" />
                    复制为新模型
                  </Button>
                </div>
              )}
              {type.status !== 'draft' && (
                <p className="text-xs leading-5 text-muted-foreground">
                  启用后字段与去重规则不可再改（保证历史数据判重一致）。需要调整时，请“复制为新模型”，修改后启用新模型并暂停旧模型。
                </p>
              )}
            </>
          )}
        </div>
      </Modal>
      {dialog}
    </>
  );
}
