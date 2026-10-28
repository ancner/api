import { useState } from 'react';
import { useApplication } from '@/app/context';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { Button } from '@/components/ui/button';
import { Modal } from '@/components/ui/dialog';
import { dataError, type DataType } from './contracts';
import { batchTypes, summarizeBatch, type BatchItem } from './type-api';

const CONFIRM_WORD = '删除';

/**
 * Delete one or several models. First try without touching data: empty models go away; models
 * that still hold records are listed and only deleted after the manager types a confirmation.
 */
export function DeleteTypesDialog({
  targets,
  onClose,
  onDone,
}: {
  targets: DataType[];
  onClose: () => void;
  onDone: (message: string) => void;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const [removed, setRemoved] = useState(0);
  const [blocked, setBlocked] = useState<BatchItem[]>([]);
  const [typed, setTyped] = useState('');
  const names = new Map(targets.map((t) => [t.id, t.name]));

  async function run(items: DataType[] | BatchItem[], deleteData: boolean) {
    setPending(true);
    setMessage(undefined);
    try {
      const ids = items.map((i) => i.id);
      const results = await withReauth(() =>
        batchTypes(session, 'delete', ids, deleteData),
      );
      const summary = summarizeBatch(results);
      const total = removed + summary.done;
      setRemoved(total);
      setBlocked(summary.notEmpty);
      setTyped('');
      if (summary.notEmpty.length === 0) {
        onDone(
          `已删除 ${total} 个数据模型${summary.failed ? `，${summary.failed} 个失败` : ''}。`,
        );
      }
    } catch (error) {
      setMessage(dataError(error) ?? publicError(error));
    } finally {
      setPending(false);
    }
  }

  const records = blocked.reduce((sum, i) => sum + (i.records ?? 0), 0);
  return (
    <>
      <Modal
        title={blocked.length ? '这些模型仍有数据' : '删除数据模型'}
        onClose={onClose}
      >
        <div className="space-y-4">
          {message && (
            <p role="alert" className="notice text-destructive">
              {message}
            </p>
          )}
          {blocked.length === 0 ? (
            <>
              <p className="text-sm">
                确认删除以下 {targets.length} 个数据模型？
              </p>
              <ul className="list-disc pl-5 text-sm">
                {targets.map((t) => (
                  <li key={t.id}>
                    {t.name}
                    <span className="ml-1 font-mono text-xs text-muted-foreground">
                      {t.code}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="text-xs leading-5 text-muted-foreground">
                没有数据的模型会直接删除；仍有数据的会先列出来，需要你再次确认。
              </p>
              <div className="flex justify-end gap-2">
                <Button variant="outline" onClick={onClose} disabled={pending}>
                  取消
                </Button>
                <Button
                  variant="destructive"
                  disabled={pending}
                  onClick={() => void run(targets, false)}
                >
                  {pending ? '正在删除…' : '删除'}
                </Button>
              </div>
            </>
          ) : (
            <>
              {removed > 0 && (
                <p className="notice">已删除 {removed} 个没有数据的模型。</p>
              )}
              <p className="text-sm">
                以下模型还有共 <strong>{records}</strong> 条数据。继续删除会
                <strong>永久删除这些数据</strong>
                、领取记录和访问密钥，无法恢复。
              </p>
              <ul className="list-disc pl-5 text-sm">
                {blocked.map((i) => (
                  <li key={i.id}>
                    {names.get(i.id) ?? i.id}：{i.records ?? 0} 条
                  </li>
                ))}
              </ul>
              <label className="block space-y-1.5 text-sm font-medium">
                请输入“{CONFIRM_WORD}”确认
                <input
                  className="select mt-1.5 block w-full"
                  value={typed}
                  disabled={pending}
                  onChange={(e) => setTyped(e.target.value)}
                />
              </label>
              <div className="flex justify-end gap-2">
                <Button
                  variant="outline"
                  disabled={pending}
                  onClick={() =>
                    onDone(
                      removed > 0
                        ? `已删除 ${removed} 个没有数据的模型，其余保留。`
                        : '已取消，未删除有数据的模型。',
                    )
                  }
                >
                  保留这些模型
                </Button>
                <Button
                  variant="destructive"
                  disabled={pending || typed.trim() !== CONFIRM_WORD}
                  onClick={() => void run(blocked, true)}
                >
                  {pending ? '正在删除…' : '连同数据永久删除'}
                </Button>
              </div>
            </>
          )}
        </div>
      </Modal>
      {dialog}
    </>
  );
}
