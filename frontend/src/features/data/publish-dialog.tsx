import { useState } from 'react';
import { useApplication } from '@/app/context';
import { useReauth } from '@/features/auth/reauth';
import { fetchPublication, setPublication } from '@/features/claims/api';
import { claimError } from '@/features/claims/contracts';
import { Button } from '@/components/ui/button';
import { Modal } from '@/components/ui/dialog';
import { ApiError } from '@/lib/http';
import type { DataRecord } from './contracts';

type State = 'waiting' | 'working' | 'done' | 'already' | 'failed';
type Item = { record: DataRecord; state: State; message?: string };

const label: Record<State, string> = {
  waiting: '待处理',
  working: '处理中…',
  done: '已发布',
  already: '此前已发布',
  failed: '失败',
};

export function PublishDialog({
  records,
  onClose,
  onDone,
}: {
  records: DataRecord[];
  onClose: () => void;
  onDone: () => void;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [items, setItems] = useState<Item[]>(
    records.map((record) => ({ record, state: 'waiting' })),
  );
  const [running, setRunning] = useState(false);
  const [finished, setFinished] = useState(false);

  async function run() {
    setRunning(true);
    const set = (index: number, change: Partial<Item>) =>
      setItems((current) =>
        current.map((item, i) => (i === index ? { ...item, ...change } : item)),
      );
    for (const [index, item] of items.entries()) {
      if (item.state === 'done' || item.state === 'already') continue;
      set(index, { state: 'working' });
      try {
        const current = await withReauth(() =>
          fetchPublication(session, item.record.id),
        );
        if (current?.status === 'published') {
          set(index, { state: 'already' });
          continue;
        }
        await withReauth(() =>
          setPublication(
            session,
            item.record.id,
            'published',
            current?.revision ?? 0,
          ),
        );
        set(index, { state: 'done' });
      } catch (error) {
        const cancelled =
          error instanceof ApiError && error.code === 'REAUTH_CANCELLED';
        set(index, {
          state: 'failed',
          message: cancelled ? '未验证密码' : claimError(error),
        });
        if (cancelled) break;
      }
    }
    setRunning(false);
    setFinished(true);
    onDone();
  }
  const count = (state: State) => items.filter((i) => i.state === state).length;
  return (
    <>
      <Modal
        title="发布选中的数据"
        onClose={running ? () => undefined : onClose}
        wide
      >
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            发布后，其他账号即可永久领取这些数据。同一业务内容只会固定一条代表记录，重复内容无法再次发布。
          </p>
          <div className="table-wrap max-h-72 overflow-y-auto">
            <table className="data-table">
              <tbody>
                {items.map(({ record, state, message }) => (
                  <tr key={record.id}>
                    <td className="max-w-md truncate">
                      {Object.entries(record.projection)
                        .map(([k, v]) => `${k}：${String(v)}`)
                        .join('  ') || record.id}
                    </td>
                    <td className="whitespace-nowrap text-right">
                      <span
                        className={
                          state === 'done' || state === 'already'
                            ? 'badge badge-success'
                            : state === 'failed'
                              ? 'badge text-destructive'
                              : 'badge'
                        }
                      >
                        {label[state]}
                      </span>
                      {message && (
                        <span className="ml-2 text-xs text-muted-foreground">
                          {message}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {finished && (
            <p role="status" className="text-sm">
              新发布 {count('done')} 条，此前已发布 {count('already')} 条，失败{' '}
              {count('failed')} 条。
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="outline" disabled={running} onClick={onClose}>
              {finished ? '关闭' : '取消'}
            </Button>
            {!finished && (
              <Button disabled={running} onClick={() => void run()}>
                {running ? '正在发布…' : `确认发布 ${items.length} 条`}
              </Button>
            )}
          </div>
        </div>
      </Modal>
      {dialog}
    </>
  );
}
