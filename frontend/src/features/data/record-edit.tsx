import { useState } from 'react';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { ApiError } from '@/lib/http';
import {
  dataError,
  payloadSchema,
  type DataRecord,
  type DataType,
} from './contracts';
import type { DataRoute } from './routes';

function failure(error: unknown) {
  if (error instanceof ApiError && error.code === 'REAUTH_CANCELLED')
    return '已取消密码验证，操作未执行。';
  if (error instanceof ApiError && error.code === 'DATA_DUPLICATE')
    return '修改后的内容与另一条数据重复（按本模型的去重字段判断），未保存。';
  if (error instanceof ApiError && error.code === 'DATA_VERSION_CONFLICT')
    return '这条数据刚被别人修改过，请关闭后重新打开再改。';
  if (error instanceof ApiError && error.status === 422)
    return '内容不符合模型的字段定义，请检查后再保存。';
  return dataError(error) ?? publicError(error);
}

/**
 * Edit or delete one record of an editable route, through the route's own methods
 * (`update` and `delete`), so the admin UI exercises exactly what API clients call.
 */
export function RecordEditor({
  record,
  type,
  route,
  onChanged,
  onClose,
}: {
  record: DataRecord;
  type: DataType;
  route: DataRoute;
  onChanged: () => void;
  onClose: () => void;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [text, setText] = useState<string>();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const canUpdate = route.methods.includes('update');
  const canDelete = route.methods.includes('delete');
  if (!canUpdate && !canDelete) return null;

  async function load() {
    setPending(true);
    setMessage(undefined);
    try {
      const value = await withReauth(() =>
        session.request({
          method: 'GET',
          path: `/data-records/${record.id}/payload`,
          schema: payloadSchema,
        }),
      );
      setText(JSON.stringify(value, null, 2));
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }

  async function save() {
    let parsed: unknown;
    try {
      parsed = JSON.parse(text ?? '');
    } catch {
      return setMessage('不是合法的 JSON。');
    }
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed))
      return setMessage('内容必须是一个 JSON 对象。');
    setPending(true);
    setMessage(undefined);
    try {
      await withReauth(() =>
        session.request({
          method: 'POST',
          path: `/${route.code}/update`,
          body: { model: type.code, id: record.seq, data: parsed },
          schema: z.unknown(),
        }),
      );
      onChanged();
      onClose();
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }

  async function remove() {
    if (
      !window.confirm(`确定删除编号 ${record.seq} 这条数据？删除后无法恢复。`)
    )
      return;
    setPending(true);
    setMessage(undefined);
    try {
      await withReauth(() =>
        session.request({
          method: 'POST',
          path: `/${route.code}/delete`,
          body: { model: type.code, id: record.seq },
          schema: z.unknown(),
        }),
      );
      onChanged();
      onClose();
    } catch (error) {
      setMessage(failure(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="space-y-3 border-t border-border pt-4">
      <h3 className="text-sm font-semibold">编辑与删除</h3>
      {message && (
        <p role="alert" className="notice text-destructive">
          {message}
        </p>
      )}
      {text === undefined ? (
        <div className="flex flex-wrap gap-2">
          {canUpdate && (
            <Button
              variant="outline"
              disabled={pending}
              onClick={() => void load()}
            >
              编辑内容
            </Button>
          )}
          {canDelete && (
            <Button
              variant="outline"
              className="text-destructive"
              disabled={pending}
              onClick={() => void remove()}
            >
              <Icon name="trash" />
              删除这条数据
            </Button>
          )}
        </div>
      ) : (
        <>
          <p className="text-xs leading-5 text-muted-foreground">
            直接改下面的 JSON。只会更新你写出来的字段；把某个字段设为 null
            可以删除它。保存时会重新加密，并按去重规则检查是否与其他数据重复。
          </p>
          <textarea
            className="select h-56 w-full font-mono text-xs"
            aria-label="数据内容"
            value={text}
            disabled={pending}
            onChange={(e) => setText(e.target.value)}
          />
          <div className="flex gap-2">
            <Button disabled={pending} onClick={() => void save()}>
              {pending ? '正在保存…' : '保存修改'}
            </Button>
            <Button
              variant="outline"
              disabled={pending}
              onClick={() => setText(undefined)}
            >
              放弃
            </Button>
          </div>
        </>
      )}
      {dialog}
    </section>
  );
}
