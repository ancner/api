import { useEffect, useRef, useState } from 'react';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { permitsClaim } from '@/features/claims/permissions';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { Modal } from '@/components/ui/dialog';
import { ApiError } from '@/lib/http';
import {
  allows,
  dataError,
  payloadSchema,
  recordStatuses,
  type RecordStatus,
  type DataRecord,
  type DataType,
} from './contracts';
import { formatTime, recordStatusClass } from './hooks';
import { setRecordStatus } from './status';
import { PayloadView } from './payload-view';
import { RecordEditor } from './record-edit';
import { stateLabel, useRoutes } from './routes';

function display(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  if (typeof value === 'boolean') return value ? '是' : '否';
  return String(value);
}

export function RecordDrawer({
  profile,
  record,
  type,
  ownerName,
  onChanged,
  onClose,
}: {
  profile: Profile;
  record: DataRecord;
  type: DataType | undefined;
  ownerName: string;
  onChanged: () => void;
  onClose: () => void;
}) {
  const { session } = useApplication();
  const routes = useRoutes(profile);
  const route = routes.data?.find((r) => r.id === type?.route_id);
  const { withReauth, dialog } = useReauth();
  const [original, setOriginal] = useState<Record<string, unknown>>();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const [copied, setCopied] = useState(false);
  const [status, setStatus] = useState(record.status);
  const [changing, setChanging] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  async function change(target: RecordStatus) {
    setChanging(true);
    setMessage(undefined);
    try {
      await setRecordStatus(session, record.id, target);
      if (alive.current) setStatus(target);
      onChanged();
    } catch (error) {
      if (alive.current) setMessage(dataError(error) ?? publicError(error));
    } finally {
      if (alive.current) setChanging(false);
    }
  }

  async function reveal() {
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
      if (alive.current) setOriginal(value as Record<string, unknown>);
    } catch (error) {
      if (alive.current)
        setMessage(
          error instanceof ApiError && error.code === 'REAUTH_CANCELLED'
            ? '已取消验证，未读取原文。'
            : (dataError(error) ?? publicError(error)),
        );
    } finally {
      if (alive.current) setPending(false);
    }
  }
  const json = original ? JSON.stringify(original, null, 2) : '';
  return (
    <>
      <Modal
        variant="drawer"
        title="数据详情"
        description={type ? `${type.name} · ${type.code}` : record.type_id}
        onClose={onClose}
      >
        <div className="space-y-6">
          <dl className="grid grid-cols-[6rem_1fr] gap-x-4 gap-y-3 text-sm">
            <dt className="text-muted-foreground">状态</dt>
            <dd>
              <span className={recordStatusClass[status]}>
                {stateLabel(route, status)}
              </span>
            </dd>
            <dt className="text-muted-foreground">提交时间</dt>
            <dd>{formatTime(record.created_at)}</dd>
            <dt className="text-muted-foreground">提交者</dt>
            <dd>{ownerName}</dd>
            <dt className="text-muted-foreground">编号</dt>
            <dd className="font-mono">{record.seq}</dd>
          </dl>

          <section>
            <h3 className="mb-2 text-sm font-semibold">列表字段</h3>
            {Object.keys(record.projection).length === 0 ? (
              <p className="text-sm text-muted-foreground">
                该模型没有设置列表显示字段。
              </p>
            ) : (
              <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2 rounded-lg border border-border p-4 text-sm">
                {Object.entries(record.projection).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt className="font-mono text-xs text-muted-foreground">
                      {k}
                    </dt>
                    <dd className="break-all">{display(v)}</dd>
                  </div>
                ))}
              </dl>
            )}
          </section>

          {allows(profile, 'data.payload.read', record.owner_id) && (
            <section>
              <h3 className="mb-2 text-sm font-semibold">完整原文</h3>
              {message && (
                <p role="alert" className="notice mb-3 text-destructive">
                  {message}
                </p>
              )}
              {original === undefined ? (
                <>
                  <p className="mb-3 text-sm text-muted-foreground">
                    原文加密保存，读取需要验证密码，并会留下审计记录。
                  </p>
                  <Button
                    variant="outline"
                    disabled={pending}
                    onClick={() => void reveal()}
                  >
                    <Icon name="eye" />
                    {pending ? '正在读取…' : '查看完整原文'}
                  </Button>
                </>
              ) : (
                <>
                  <PayloadView value={original} />
                  <div className="mt-3 flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        void navigator.clipboard?.writeText(json).then(() => {
                          setCopied(true);
                          setTimeout(() => setCopied(false), 1500);
                        });
                      }}
                    >
                      <Icon name="copy" />
                      {copied ? '已复制' : '复制 JSON'}
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setOriginal(undefined)}
                    >
                      隐藏原文
                    </Button>
                  </div>
                </>
              )}
            </section>
          )}

          {route?.editable && type && allows(profile, 'data.type.manage') && (
            <RecordEditor
              record={record}
              type={type}
              route={route}
              onChanged={onChanged}
              onClose={onClose}
            />
          )}

          {permitsClaim(profile, 'data.publish.manage') && (
            <section className="space-y-2 border-t border-border pt-4">
              <h3 className="text-sm font-semibold">状态管理</h3>
              <div className="flex flex-wrap gap-2">
                {recordStatuses.map((value) => (
                  <Button
                    key={value}
                    size="sm"
                    variant={status === value ? 'default' : 'outline'}
                    disabled={changing || status === value}
                    onClick={() => void change(value)}
                  >
                    {stateLabel(route, value)}
                  </Button>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">
                “已禁用”的数据不会被领取；放回“未使用”后可再次领取。
              </p>
            </section>
          )}
        </div>
      </Modal>
      {dialog}
    </>
  );
}
