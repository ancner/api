import { useState } from 'react';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { publicError } from '@/features/auth/feedback';
import { dataError } from '@/features/data/contracts';
import { reportResult } from './api';

/** Tell the platform how a claimed record went: done, or give it back for reuse. */
export function ResultButtons({ claimId }: { claimId: string }) {
  const { session } = useApplication();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const [finished, setFinished] = useState(false);

  async function report(result: 'succeeded' | 'released') {
    setPending(true);
    setMessage(undefined);
    try {
      await reportResult(session, claimId, result);
      setFinished(true);
      setMessage(
        result === 'succeeded'
          ? '已标记为“已成功”。'
          : '已放回“未使用”，可以被再次领取。',
      );
    } catch (error) {
      setMessage(dataError(error) ?? publicError(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      {!finished && (
        <>
          <Button
            variant="outline"
            size="sm"
            disabled={pending}
            onClick={() => void report('succeeded')}
          >
            标记已成功
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={pending}
            onClick={() => void report('released')}
          >
            放回未使用
          </Button>
        </>
      )}
      {message && (
        <span role="status" className="text-xs text-muted-foreground">
          {message}
        </span>
      )}
    </div>
  );
}
