import { secureUuid } from '@/lib/uuid';
import { useEffect, useRef, useState } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { z } from 'zod';
import { Link } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { ApiError } from '@/lib/http';
import {
  allows,
  dataError,
  jsonObject,
  rawEnvelope,
  recordPageSchema,
  recordSchema,
} from './contracts';
import { JsonField } from './json-field';
import { TypePicker } from './type-picker';
const formSchema = z.object({
  type_id: z.string().uuid('请输入有效类型编号'),
  payload: z.string().refine(jsonObject, '请输入JSON对象'),
});
export function SubmitData({
  profile,
  onSaved,
}: {
  profile: Profile;
  onSaved: () => void;
}) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const alive = useRef(true);
  const [submission, setSubmission] = useState(() => secureUuid());
  const [unknown, setUnknown] = useState(false);
  const [message, setMessage] = useState<string>();
  const [saved, setSaved] = useState<string>();
  const form = useForm<z.infer<typeof formSchema>>({
    resolver: zodResolver(formSchema),
    defaultValues: { type_id: '', payload: '' },
  });
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  if (!allows(profile, 'data.submit')) return null;
  async function submit(values: z.infer<typeof formSchema>) {
    if (unknown || saved) return;
    let body: string;
    try {
      body = rawEnvelope(
        { type_id: values.type_id, submission_id: submission },
        'payload',
        values.payload,
      );
    } catch (error) {
      setMessage(dataError(error) ?? publicError(error));
      return;
    }
    form.setValue('payload', '');
    setMessage(undefined);
    await operation.run(async () => {
      try {
        const result = await session.request({
          method: 'POST',
          path: '/data-records',
          body,
          schema: recordSchema.refine(
            (v) =>
              v.owner_id === profile.id &&
              v.type_id === values.type_id &&
              v.submission_id === submission,
          ),
        });
        if (alive.current) {
          setSaved(result.id);
          setMessage('数据已接收，未执行数据领取。');
          onSaved();
        }
      } catch (error) {
        if (!alive.current) return;
        const cancelled =
          error instanceof ApiError && error.code === 'REQUEST_CANCELLED';
        setUnknown(uncertainWrite(error) || cancelled);
        setMessage(
          cancelled
            ? '提交请求已中断，结果尚未确认。请保留原编号，只读核对。'
            : (dataError(error) ?? publicError(error)),
        );
      }
    });
  }
  async function recover() {
    await operation.run(async () => {
      try {
        const result = await session.request({
          method: 'GET',
          path: '/data-records',
          params: {
            submission_id: submission,
            owner_id: profile.id,
            page: 1,
            page_size: 20,
          },
          schema: recordPageSchema.refine(
            (v) =>
              v.page === 1 &&
              v.page_size === 20 &&
              v.total <= 1 &&
              v.items.length === v.total &&
              v.items.every(
                (item) =>
                  item.owner_id === profile.id &&
                  item.submission_id === submission &&
                  item.type_id === form.getValues('type_id'),
              ),
          ),
        });
        if (!alive.current) return;
        const match = result.items[0];
        if (match) {
          setSaved(match.id);
          setUnknown(false);
          setMessage('已找到该提交编号对应的记录。');
          onSaved();
        } else
          setMessage(
            '暂未查到记录；旧请求仍可能稍后提交，请稍后再次核对，不要自动重发。',
          );
      } catch (error) {
        if (alive.current) setMessage(dataError(error) ?? publicError(error));
      }
    });
  }
  return (
    <section className="panel space-y-4">
      <h2 className="text-xl font-semibold">接收数据</h2>
      <Field
        id="submission-id"
        label="提交编号（请保留用于核对）"
        value={submission}
        readOnly
      />
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {saved && allows(profile, 'data.read') && (
        <Link className="nav-item" to={`/data/${saved}`}>
          查看已接收记录
        </Link>
      )}
      {unknown ? (
        <div className="space-y-3">
          <p className="notice">
            提交结果尚未确认。输入已清除；只核对该编号，不重新发送数据。
          </p>
          {allows(profile, 'data.read') ? (
            <Button disabled={busy} onClick={() => void recover()}>
              核对提交结果
            </Button>
          ) : (
            <p>当前账号缺少数据查看权限，请由授权人员按本账号和编号核对。</p>
          )}
        </div>
      ) : (
        !saved && (
          <form
            noValidate
            className="space-y-4"
            onSubmit={(e) => {
              void form.handleSubmit(submit)(e);
            }}
          >
            <Field
              id="submit-type"
              label="类型编号"
              disabled={busy}
              error={form.formState.errors.type_id?.message}
              {...form.register('type_id')}
            />
            <TypePicker
              profile={profile}
              disabled={busy}
              onSelect={(id) =>
                form.setValue('type_id', id, {
                  shouldDirty: true,
                  shouldValidate: true,
                })
              }
            />
            <JsonField
              id="submit-payload"
              label="数据内容（JSON对象）"
              disabled={busy}
              error={form.formState.errors.payload?.message}
              {...form.register('payload')}
            />
            <p className="text-sm text-muted-foreground">
              提交即清除输入。仅接收已激活类型；完整请求最多64 KiB。
            </p>
            <Button type="submit" disabled={busy}>
              提交数据
            </Button>
          </form>
        )
      )}
      {!unknown && (
        <Button
          disabled={busy}
          onClick={() => {
            form.reset();
            setSubmission(secureUuid());
            setSaved(undefined);
            setMessage(undefined);
          }}
        >
          开始新的数据提交
        </Button>
      )}
    </section>
  );
}
