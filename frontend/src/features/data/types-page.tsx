import { useDataBoundary } from './use-data-boundary';
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useOutletContext } from 'react-router';
import { useForm, useWatch } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { ApiError } from '@/lib/http';
import { MetadataPagination } from '@/features/identity/metadata-pagination';
import {
  allows,
  dataError,
  jsonObject,
  rawEnvelope,
  typePageSchema,
  typeSchema,
  type DataType,
} from './contracts';
import { JsonField } from './json-field';
import { DefinitionAssistant } from './definition-assistant';
const createForm = z.object({
  code: z
    .string()
    .regex(
      /^[a-z][a-z0-9_-]{2,63}$/,
      '代码需3至64位小写字母、数字、短横线或下划线',
    ),
  name: z
    .string()
    .refine(
      (v) => v.trim().length > 0 && Array.from(v).length <= 100,
      '请填写名称，最多100个字符',
    ),
  definition: z.string().refine(jsonObject, '请填写JSON对象定义'),
  confirmed: z.literal(true, { error: '请确认去重范围及冻结规则' }),
});
export function TypesPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<DataType>();
  const allowed = allows(profile, 'data.type.read');
  const types = useQuery({
    queryKey: ['data', authority, 'types', page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-types',
        params: { page, page_size: 20 },
        signal,
        schema: typePageSchema.refine(
          (v) => v.page === page && v.page_size === 20,
        ),
      }),
  });
  if (!allowed) return <p role="alert">当前账号没有数据类型查看权限。</p>;
  return (
    <main className="mt-8 space-y-6">
      <h1 className="text-3xl font-semibold">数据类型</h1>
      <p className="notice">
        类型定义校验、去重和可见投影。首次激活后定义冻结；请勿把密码或Token写入类型配置或低敏投影。
      </p>
      <section className="panel space-y-4" aria-busy={types.isFetching}>
        <Button
          disabled={busy || types.isFetching}
          onClick={() => {
            setSelected(undefined);
            void types.refetch();
          }}
        >
          刷新类型目录
        </Button>
        {types.isPending || types.isFetching ? (
          <p role="status">正在读取类型目录…</p>
        ) : types.isError ? (
          <p role="alert">
            {dataError(types.error) ?? publicError(types.error)}
          </p>
        ) : (
          <>
            {types.data.items.length === 0 && (
              <p>
                {types.data.total === 0
                  ? '还没有数据类型。'
                  : '当前页没有数据类型，请翻页或刷新目录核对。'}
              </p>
            )}
            <ul className="space-y-3">
              {types.data.items.map((v) => (
                <li key={v.id} className="rounded-md border p-3">
                  <Button
                    variant="outline"
                    disabled={busy}
                    onClick={() => setSelected(v)}
                  >
                    {v.name} · {v.status} · 版本{v.revision}
                  </Button>
                  <p className="break-all text-xs">
                    {v.id} · {v.code} · 去重范围：
                    {v.definition.scope === 'owner'
                      ? '同提交者'
                      : '同类型全部提交者'}
                  </p>
                </li>
              ))}
            </ul>
            <MetadataPagination
              label="类型分页"
              page={page}
              pageSize={20}
              total={types.data.total}
              disabled={busy || types.isFetching}
              onPage={(v) => {
                setSelected(undefined);
                setPage(v);
              }}
            />
          </>
        )}
      </section>
      {selected && !types.isFetching && !types.isError && (
        <TypeDetail
          key={`${selected.id}:${selected.revision}`}
          value={selected}
          profile={profile}
          refresh={() => {
            setSelected(undefined);
            void types.refetch();
          }}
        />
      )}
      {allows(profile, 'data.type.manage') && (
        <CreateType
          refresh={() => {
            setSelected(undefined);
            void types.refetch();
          }}
        />
      )}
    </main>
  );
}
function CreateType({ refresh }: { refresh: () => void }) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const [blocked, setBlocked] = useState(false);
  const [message, setMessage] = useState<string>();
  const [definitionEpoch, setDefinitionEpoch] = useState(0);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const form = useForm<z.infer<typeof createForm>>({
    resolver: zodResolver(createForm),
    defaultValues: { code: '', name: '', definition: '' },
  });
  const definition = useWatch({ control: form.control, name: 'definition' });
  async function submit(values: z.infer<typeof createForm>) {
    if (blocked) return;
    await operation.run(async () => {
      try {
        const result = await session.request({
          method: 'POST',
          path: '/data-types',
          body: rawEnvelope(
            { code: values.code, name: values.name },
            'definition',
            values.definition,
          ),
          schema: typeSchema.refine(
            (v) =>
              v.code === values.code &&
              v.name === values.name &&
              v.status === 'draft' &&
              v.revision === 1,
          ),
        });
        if (alive.current) {
          form.reset();
          setMessage(`草稿已创建：${result.id}`);
          refresh();
        }
      } catch (error) {
        if (alive.current) {
          const cancelled =
            error instanceof ApiError && error.code === 'REQUEST_CANCELLED';
          setBlocked(uncertainWrite(error) || cancelled);
          setMessage(
            cancelled
              ? '创建请求已中断，结果尚未确认。请按原类型代码只读核对。'
              : (dataError(error) ?? publicError(error)),
          );
        }
      }
    });
  }
  return (
    <section className="panel space-y-4">
      <h2 className="text-xl font-semibold">创建类型草稿</h2>
      <p>
        请先在个人资料验证当前密码。定义必须明确包含mode（fields/content）和scope（owner/type）；fields模式用pointers指定判重字段。未列业务字段仍完整加密保存。
      </p>
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {blocked ? (
        <p className="notice">
          创建结果尚未确认。请按代码刷新目录核对，不要直接重复创建。
        </p>
      ) : (
        <form
          className="space-y-4"
          noValidate
          onSubmit={(e) => {
            void form.handleSubmit(submit)(e);
          }}
        >
          <Field
            id="type-code"
            label="类型代码"
            disabled={busy}
            error={form.formState.errors.code?.message}
            {...form.register('code')}
          />
          <Field
            id="type-name"
            label="类型名称"
            disabled={busy}
            error={form.formState.errors.name?.message}
            {...form.register('name')}
          />
          <JsonField
            id="type-definition"
            label="类型定义（JSON对象）"
            disabled={busy}
            error={form.formState.errors.definition?.message}
            {...form.register('definition', {
              onChange: () => setDefinitionEpoch((v) => v + 1),
            })}
          />
          <DefinitionAssistant
            key={definitionEpoch}
            id="create-definition-assistant"
            value={definition}
            disabled={busy}
            onApply={(text) => {
              form.setValue('definition', text, {
                shouldDirty: true,
                shouldValidate: true,
              });
              form.resetField('confirmed');
              setMessage(undefined);
            }}
          />
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              disabled={busy}
              {...form.register('confirmed')}
            />
            已确认去重范围及激活后冻结；type范围跨提交者拒重可能透露数据已存在
          </label>
          {form.formState.errors.confirmed && (
            <p role="alert">{form.formState.errors.confirmed.message}</p>
          )}
          <Button type="submit" disabled={busy}>
            创建草稿
          </Button>
        </form>
      )}
    </section>
  );
}
function TypeDetail({
  value,
  profile,
  refresh,
}: {
  value: DataType;
  profile: Profile;
  refresh: () => void;
}) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const [definition, setDefinition] = useState(
    JSON.stringify(value.definition, null, 2),
  );
  const [definitionEpoch, setDefinitionEpoch] = useState(0);
  const [confirmed, setConfirmed] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [message, setMessage] = useState<string>();
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  async function change(target: 'definition' | 'status') {
    if (blocked || !confirmed) return;
    await operation.run(async () => {
      try {
        const status = value.status === 'active' ? 'paused' : 'active';
        const body =
          target === 'definition'
            ? rawEnvelope(
                { expected_revision: value.revision },
                'definition',
                definition,
              )
            : { expected_revision: value.revision, status };
        await session.request({
          method: 'PUT',
          path: `/data-types/${value.id}/${target}`,
          body,
          schema: typeSchema.refine(
            (v) =>
              v.id === value.id &&
              v.revision === value.revision + 1 &&
              (target !== 'status' || v.status === status),
          ),
        });
        if (alive.current) refresh();
      } catch (error) {
        if (alive.current) {
          const cancelled =
            error instanceof ApiError && error.code === 'REQUEST_CANCELLED';
          setBlocked(uncertainWrite(error) || cancelled);
          setMessage(
            cancelled
              ? '修改请求已中断，结果尚未确认。请刷新目录核对当前版本。'
              : (dataError(error) ?? publicError(error)),
          );
        }
      }
    });
  }
  return (
    <section className="panel space-y-4">
      <h2 className="text-xl font-semibold">类型定义：{value.name}</h2>
      <pre className="overflow-auto whitespace-pre-wrap break-all">
        {JSON.stringify(value.definition, null, 2)}
      </pre>
      {allows(profile, 'data.type.manage') && (
        <>
          <p>
            首次激活会永久冻结定义；暂停只停止接收，已授权历史读取仍可用。type范围跨提交者拒重可能透露数据已存在，请确认共享用途。
          </p>
          {(message ?? operation.message) && (
            <p role="alert">{message ?? operation.message}</p>
          )}
          {blocked ? (
            <p>结果未知，请刷新目录核对，禁止直接重复写入。</p>
          ) : (
            <>
              {value.status === 'draft' && (
                <>
                  <JsonField
                    id="edit-definition"
                    label="修订草稿定义"
                    value={definition}
                    disabled={busy}
                    onChange={(e) => {
                      setDefinition(e.target.value);
                      setDefinitionEpoch((v) => v + 1);
                    }}
                  />
                  <DefinitionAssistant
                    key={definitionEpoch}
                    id={`edit-definition-assistant-${value.id}`}
                    value={definition}
                    disabled={busy}
                    onApply={(text) => {
                      setDefinition(text);
                      setConfirmed(false);
                      setMessage(undefined);
                    }}
                  />
                </>
              )}
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={confirmed}
                  disabled={busy}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />
                确认当前版本、去重范围和本次状态变更影响
              </label>
              {value.status === 'draft' && (
                <Button
                  disabled={busy || !confirmed || !jsonObject(definition)}
                  onClick={() => void change('definition')}
                >
                  保存草稿定义
                </Button>
              )}
              <Button
                disabled={busy || !confirmed}
                onClick={() => void change('status')}
              >
                {value.status === 'active'
                  ? '暂停接收'
                  : value.status === 'paused'
                    ? '恢复接收'
                    : '激活并冻结类型'}
              </Button>
            </>
          )}
        </>
      )}
    </section>
  );
}
