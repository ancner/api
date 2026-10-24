import { secureUuid } from '@/lib/uuid';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { ApiError } from '@/lib/http';
import { TypePicker } from '@/features/data/type-picker';
import {
  claimError,
  claimPageSchema,
  claimSchema,
  identifier,
  permitsClaim,
  unknownWrite,
  type Claim,
} from './contracts';

export function ClaimForm({
  profile,
  onSaved,
}: {
  profile: Profile;
  onSaved: () => void;
}) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const alive = useRef(true);
  const [requestId, setRequestId] = useState(() => secureUuid());
  const [typeId, setTypeId] = useState('');
  const [unknown, setUnknown] = useState(false);
  const [result, setResult] = useState<Claim>();
  const [message, setMessage] = useState<string>();
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  if (!permitsClaim(profile, 'data.claim')) return null;
  function saved(value: Claim) {
    if (!alive.current) return;
    setResult(value);
    setUnknown(false);
    setMessage(undefined);
    onSaved();
  }
  async function submit() {
    if (unknown || result) return;
    if (!identifier.safeParse(typeId).success) {
      setMessage('请输入有效的类型编号（UUIDv4）。');
      return;
    }
    setMessage(undefined);
    await operation.run(async () => {
      try {
        saved(
          await session.request({
            method: 'POST',
            path: '/data-claims',
            body: { type_id: typeId, request_id: requestId },
            schema: claimSchema.refine(
              (v) => v.type_id === typeId && v.request_id === requestId,
            ),
          }),
        );
      } catch (error) {
        if (alive.current) {
          setUnknown(unknownWrite(error));
          setMessage(
            error instanceof ApiError && error.code === 'REQUEST_CANCELLED'
              ? '领取请求已中断，结果尚未确认。请保留原编号，只读核对。'
              : claimError(error),
          );
        }
      }
    });
  }
  async function recover() {
    await operation.run(async () => {
      try {
        const value = await session.request({
          method: 'GET',
          path: '/data-claims',
          params: { request_id: requestId, page: 1, page_size: 20 },
          schema: claimPageSchema.refine(
            (v) =>
              v.page === 1 &&
              v.page_size === 20 &&
              v.total <= 1 &&
              v.items.length === v.total &&
              v.items.every(
                (row) => row.request_id === requestId && row.type_id === typeId,
              ),
          ),
        });
        if (!alive.current) return;
        if (value.items[0]) saved(value.items[0]);
        else
          setMessage(
            '暂未查到终态；原请求仍可能提交。请稍后再次核对，不能据此重新领取。',
          );
      } catch (error) {
        if (alive.current) setMessage(claimError(error));
      }
    });
  }
  return (
    <section className="panel space-y-4">
      <h2 className="text-xl font-semibold">领取一条数据</h2>
      <p>分配永久归当前账号，不自动回收或转交。响应丢失时使用原编号核对。</p>
      <Field
        id="claim-request"
        label="领取编号（请保留用于核对）"
        readOnly
        value={requestId}
      />
      <Field
        id="claim-type"
        label="领取类型编号"
        value={typeId}
        disabled={busy || unknown || Boolean(result)}
        onChange={(e) => setTypeId(e.target.value.trim())}
      />
      {!unknown && !result && (
        <TypePicker profile={profile} disabled={busy} onSelect={setTypeId} />
      )}
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {unknown ? (
        <div className="space-y-3">
          <p className="notice">
            领取结果尚未确认。仅查询原编号，不自动重发或生成新编号。
          </p>
          {permitsClaim(profile, 'data.claim.read') ? (
            <Button disabled={busy} onClick={() => void recover()}>
              核对领取结果
            </Button>
          ) : (
            <p>请保留编号；需要本账号的领取记录查询权限才能核对。</p>
          )}
        </div>
      ) : result ? (
        <div className="space-y-3">
          <p role="status">
            {result.outcome === 'allocated'
              ? '已永久分配一条数据。'
              : '本次未分配，结果已固定；不代表全局没有数据。'}
          </p>
          <p className="break-all">领取记录编号：{result.id}</p>
          {(permitsClaim(profile, 'data.claim.read') ||
            permitsClaim(profile, 'data.claim.payload.read')) && (
            <Link className="nav-item" to={`/claims/${result.id}`}>
              查看本次领取
            </Link>
          )}
          <Button
            disabled={busy}
            onClick={() => {
              setRequestId(secureUuid());
              setResult(undefined);
              setMessage(undefined);
            }}
          >
            开始新的领取请求
          </Button>
        </div>
      ) : (
        <Button disabled={busy} onClick={() => void submit()}>
          确认领取一条
        </Button>
      )}
    </section>
  );
}
