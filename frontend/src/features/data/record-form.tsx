import { useMemo, useState } from 'react';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { Button } from '@/components/ui/button';
import { Modal } from '@/components/ui/dialog';
import { allows, jsonObject, type DataType } from './contracts';
import {
  buildPayload,
  kindLabels,
  supportsForm,
  typeColumns,
  type FormValues,
} from './model';
import { submitRecord, type SubmitOutcome } from './submit';

const inputClass =
  'h-10 w-full rounded-md border border-border bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 aria-invalid:border-destructive';

export function RecordFormDialog({
  profile,
  types,
  initialTypeId,
  onClose,
  onSaved,
}: {
  profile: Profile;
  types: DataType[];
  initialTypeId?: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { session } = useApplication();
  const [typeId, setTypeId] = useState(initialTypeId ?? types[0]?.id ?? '');
  const type = types.find((t) => t.id === typeId);
  const columns = useMemo(() => (type ? typeColumns(type) : []), [type]);
  const formAble = type ? supportsForm(type) : false;
  const [values, setValues] = useState<FormValues>({});
  const [json, setJson] = useState('');
  const [rawMode, setRawMode] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [pending, setPending] = useState(false);
  const [outcome, setOutcome] = useState<SubmitOutcome>();
  const [count, setCount] = useState(0);
  const useRaw = rawMode || !formAble;

  function reset() {
    setValues({});
    setJson('');
    setErrors({});
    setOutcome(undefined);
  }
  async function submit() {
    if (!type) return;
    setOutcome(undefined);
    let payload: Record<string, unknown>;
    if (useRaw) {
      if (!jsonObject(json))
        return setOutcome({
          status: 'invalid',
          message: '请输入有效的 JSON 对象，例如 {"name":"张三"}。',
        });
      payload = JSON.parse(json) as Record<string, unknown>;
    } else {
      const built = buildPayload(columns, values);
      if ('errors' in built) return setErrors(built.errors);
      setErrors({});
      payload = built.payload;
    }
    setPending(true);
    const result = await submitRecord(
      session,
      profile.id,
      type.id,
      payload,
      allows(profile, 'data.read'),
    );
    setPending(false);
    setOutcome(result);
    if (result.status === 'ok') {
      setCount((c) => c + 1);
      setValues({});
      setJson('');
      onSaved();
    }
  }
  return (
    <Modal title="新增数据" onClose={onClose}>
      <form
        className="space-y-4"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label className="block space-y-1.5 text-sm font-medium">
          数据模型
          <select
            className="select mt-1.5 w-full"
            value={typeId}
            disabled={pending}
            onChange={(e) => {
              setTypeId(e.target.value);
              reset();
            }}
          >
            {types.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}（{t.code}）
              </option>
            ))}
          </select>
        </label>
        {!useRaw ? (
          columns.map((c) => (
            <div key={c.key} className="space-y-1.5">
              <label
                htmlFor={`f-${c.key}`}
                className="block text-sm font-medium"
              >
                <span className="font-mono">{c.pointer.slice(1)}</span>
                {c.required && <span className="ml-1 text-destructive">*</span>}
                <span className="ml-2 text-xs font-normal text-muted-foreground">
                  {kindLabels[c.kind as keyof typeof kindLabels]}
                  {c.unique && ' · 用于去重'}
                </span>
              </label>
              {c.kind === 'boolean' ? (
                <select
                  id={`f-${c.key}`}
                  className="select w-full"
                  value={String(values[c.key] ?? '')}
                  disabled={pending}
                  aria-invalid={Boolean(errors[c.key])}
                  onChange={(e) =>
                    setValues({ ...values, [c.key]: e.target.value })
                  }
                >
                  <option value="">未填写</option>
                  <option value="true">是</option>
                  <option value="false">否</option>
                </select>
              ) : c.kind === 'json' || c.kind === 'longtext' ? (
                <textarea
                  id={`f-${c.key}`}
                  className={`textarea ${c.kind === 'json' ? 'min-h-32' : 'min-h-24 font-sans'}`}
                  spellCheck={false}
                  placeholder={
                    c.kind === 'json'
                      ? '{"key": "value"} 或 [1, 2, 3]'
                      : undefined
                  }
                  value={String(values[c.key] ?? '')}
                  disabled={pending}
                  aria-invalid={Boolean(errors[c.key])}
                  onChange={(e) =>
                    setValues({ ...values, [c.key]: e.target.value })
                  }
                />
              ) : (
                <input
                  id={`f-${c.key}`}
                  className={inputClass}
                  type="text"
                  inputMode={c.kind === 'number' ? 'decimal' : undefined}
                  value={String(values[c.key] ?? '')}
                  disabled={pending}
                  aria-invalid={Boolean(errors[c.key])}
                  onChange={(e) =>
                    setValues({ ...values, [c.key]: e.target.value })
                  }
                />
              )}
              {errors[c.key] && (
                <p className="text-xs text-destructive">{errors[c.key]}</p>
              )}
            </div>
          ))
        ) : (
          <label className="block space-y-1.5 text-sm font-medium">
            数据内容（JSON 对象）
            <textarea
              className="textarea mt-1.5 min-h-40"
              spellCheck={false}
              value={json}
              disabled={pending}
              placeholder='{"name": "张三", "phone": "13800000000"}'
              onChange={(e) => setJson(e.target.value)}
            />
          </label>
        )}
        {formAble && (
          <button
            type="button"
            className="text-sm text-primary hover:underline"
            onClick={() => {
              setRawMode(!rawMode);
              setOutcome(undefined);
            }}
          >
            {rawMode ? '改用表单填写' : '改用 JSON 粘贴'}
          </button>
        )}
        {!formAble && type && (
          <p className="text-xs text-muted-foreground">
            该模型包含表单无法表达的字段，请直接粘贴 JSON。
          </p>
        )}
        {outcome && (
          <p
            role={outcome.status === 'ok' ? 'status' : 'alert'}
            className={`notice ${outcome.status === 'ok' ? 'text-success' : 'text-destructive'}`}
          >
            {outcome.status === 'ok'
              ? `已保存。本次共添加 ${count} 条，可以继续填写下一条。`
              : outcome.message}
          </p>
        )}
        <div className="flex justify-end gap-2 border-t border-border pt-4">
          <Button type="button" variant="outline" onClick={onClose}>
            完成
          </Button>
          <Button type="submit" disabled={pending || !type}>
            {pending ? '正在提交…' : '提交'}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
