import { useRef, useState } from 'react';
import { useFieldArray, useForm, useWatch } from 'react-hook-form';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import {
  generateDefinition,
  jsonKinds,
  type DefinitionDraft,
} from './definition-draft';

const selectClass = 'rounded-md border border-input bg-background p-2';
const kindNames = {
  null: '空值',
  boolean: '布尔',
  number: '数值',
  string: '字符串',
  array: '数组',
  object: '对象',
};
type Props = {
  id: string;
  value: string;
  disabled: boolean;
  onApply: (text: string) => void;
};

export function DefinitionAssistant(props: Props) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return (
    <div className="space-y-3">
      <Button
        ref={trigger}
        type="button"
        variant="outline"
        disabled={props.disabled}
        aria-expanded={open && !props.disabled}
        onClick={() => setOpen(!open)}
      >
        {open ? '关闭并清空配置助手' : '打开配置助手'}
      </Button>
      {open && !props.disabled && (
        <DraftBuilder
          {...props}
          onApply={(text) => {
            props.onApply(text);
            setOpen(false);
            trigger.current?.focus();
          }}
        />
      )}
    </div>
  );
}

function DraftBuilder({ id, value, onApply }: Props) {
  const form = useForm<DefinitionDraft>({
    defaultValues: {
      mode: '',
      scope: '',
      pointers: [],
      fields: [],
      projections: [],
    },
  });
  const pointers = useFieldArray({ control: form.control, name: 'pointers' });
  const fields = useFieldArray({ control: form.control, name: 'fields' });
  const projections = useFieldArray({
    control: form.control,
    name: 'projections',
  });
  const mode = useWatch({ control: form.control, name: 'mode' });
  const [preview, setPreview] = useState<{ text: string; base: string }>();
  const [confirmed, setConfirmed] = useState(false);
  const [message, setMessage] = useState<string>();
  function invalidate() {
    setPreview(undefined);
    setConfirmed(false);
    setMessage(undefined);
  }
  const visible = preview?.base === value ? preview : undefined;
  return (
    <section
      aria-label="类型配置助手"
      className="space-y-4 rounded-md border p-4"
      onKeyDownCapture={(event) => {
        if (event.key === 'Enter' && event.target instanceof HTMLInputElement)
          event.preventDefault();
      }}
      onPasteCapture={(event) => {
        if (
          event.target instanceof HTMLInputElement &&
          /[\r\n]/.test(event.clipboardData.getData('text/plain'))
        ) {
          event.preventDefault();
          invalidate();
          setMessage(
            '单行输入不能原样保存换行，已拒绝粘贴；此类字段路径请使用原JSON编辑方式。',
          );
        }
      }}
      onDropCapture={(event) => {
        if (
          event.target instanceof HTMLInputElement &&
          /[\r\n]/.test(event.dataTransfer.getData('text/plain'))
        ) {
          event.preventDefault();
          invalidate();
          setMessage(
            '单行输入不能原样保存换行，已拒绝拖入；此类字段路径请使用原JSON编辑方式。',
          );
        }
      }}
    >
      <p className="notice">
        助手从空配置开始，不读取或转换已有JSON。预览是完整替换定义，须核对后明确填入；生成和填入均不保存或激活。修改原JSON会关闭并清空助手。配置中不要输入实际密码、Token或业务原文。
      </p>
      <div className="space-y-4" onChangeCapture={invalidate}>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid gap-2">
            <label htmlFor={`${id}-mode`}>去重方式</label>
            <select
              id={`${id}-mode`}
              className={selectClass}
              {...form.register('mode', {
                onChange: () => pointers.replace([]),
              })}
            >
              <option value="">请选择</option>
              <option value="content">完整内容去重</option>
              <option value="fields">指定字段去重</option>
            </select>
          </div>
          <div className="grid gap-2">
            <label htmlFor={`${id}-scope`}>去重范围</label>
            <select
              id={`${id}-scope`}
              className={selectClass}
              {...form.register('scope')}
            >
              <option value="">请选择</option>
              <option value="owner">同类型、同提交者（owner）</option>
              <option value="type">同类型、跨提交者（type）</option>
            </select>
          </div>
        </div>
        <p className="text-sm">
          内容去重仅比较业务内容；字段去重要求字段存在、非null且为非空字符串、布尔或数值，不做trim或大小写折叠。type范围的重复拒绝可能透露数据已存在，但不会增加他人读取权。首次激活后定义永久冻结。
        </p>
        <p className="text-sm">
          字段路径使用绝对JSON
          Pointer：以/开头，~1表示字段名中的/，~0表示~；保留空格，最多1024字符和20层，不是JSONPath。
        </p>
        {mode === 'fields' && (
          <fieldset className="space-y-3">
            <legend>判重字段（1至8项）</legend>
            {pointers.fields.map((row, i) => (
              <div key={row.id} className="space-y-2">
                <Field
                  id={`${id}-pointer-${row.id}`}
                  label={`判重字段路径 ${i + 1}`}
                  {...form.register(`pointers.${i}.pointer`)}
                />
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => {
                    invalidate();
                    pointers.remove(i);
                  }}
                >
                  移除判重字段 {i + 1}
                </Button>
              </div>
            ))}
            <Button
              type="button"
              variant="outline"
              disabled={pointers.fields.length >= 8}
              onClick={() => {
                invalidate();
                pointers.append({ pointer: '' });
              }}
            >
              添加判重字段
            </Button>
          </fieldset>
        )}
        <fieldset className="space-y-3">
          <legend>字段校验（可选，最多32项）</legend>
          <p className="text-sm">
            未列字段仍保留并加密。长度上下限只约束字符串，必需表示路径必须存在，是否允许null由允许类型决定。
          </p>
          {fields.fields.map((row, i) => (
            <fieldset key={row.id} className="space-y-3 rounded-md border p-3">
              <legend>字段校验 {i + 1}</legend>
              <Field
                id={`${id}-field-${row.id}`}
                label={`校验字段路径 ${i + 1}`}
                {...form.register(`fields.${i}.pointer`)}
              />
              <fieldset className="flex flex-wrap gap-3">
                <legend>允许类型 {i + 1}</legend>
                {jsonKinds.map((kind) => (
                  <label key={kind} className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      value={kind}
                      {...form.register(`fields.${i}.kinds`)}
                    />
                    {kindNames[kind]}
                  </label>
                ))}
              </fieldset>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  {...form.register(`fields.${i}.required`)}
                />
                字段 {i + 1} 必需
              </label>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field
                  id={`${id}-min-${row.id}`}
                  label={`最小字符串长度 ${i + 1}`}
                  type="number"
                  min={0}
                  max={65536}
                  step={1}
                  {...form.register(`fields.${i}.min_length`)}
                />
                <Field
                  id={`${id}-max-${row.id}`}
                  label={`最大字符串长度 ${i + 1}`}
                  type="number"
                  min={0}
                  max={65536}
                  step={1}
                  {...form.register(`fields.${i}.max_length`)}
                />
              </div>
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  invalidate();
                  fields.remove(i);
                }}
              >
                移除字段校验 {i + 1}
              </Button>
            </fieldset>
          ))}
          <Button
            type="button"
            variant="outline"
            disabled={fields.fields.length >= 32}
            onClick={() => {
              invalidate();
              fields.append({
                pointer: '',
                kinds: [],
                required: true,
                min_length: '0',
                max_length: '65536',
              });
            }}
          >
            添加字段校验
          </Button>
        </fieldset>
        <fieldset className="space-y-3">
          <legend>查询投影（可选，最多8项）</legend>
          <p className="text-sm">
            默认无投影，判重字段不会自动公开。仅显式低敏标量进入可查询元数据；密码、Token、API
            Key及其他秘密不得投影。助手不能自动判断敏感性。
          </p>
          {projections.fields.map((row, i) => (
            <fieldset key={row.id} className="space-y-3 rounded-md border p-3">
              <legend>查询投影 {i + 1}</legend>
              <Field
                id={`${id}-projection-code-${row.id}`}
                label={`投影代码 ${i + 1}`}
                {...form.register(`projections.${i}.code`)}
              />
              <Field
                id={`${id}-projection-pointer-${row.id}`}
                label={`投影字段路径 ${i + 1}`}
                {...form.register(`projections.${i}.pointer`)}
              />
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  {...form.register(`projections.${i}.low_sensitivity`)}
                />
                投影 {i + 1} 已确认低敏，不含密码、Token或API Key
              </label>
              <Button
                type="button"
                variant="outline"
                onClick={() => {
                  invalidate();
                  projections.remove(i);
                }}
              >
                移除查询投影 {i + 1}
              </Button>
            </fieldset>
          ))}
          <Button
            type="button"
            variant="outline"
            disabled={projections.fields.length >= 8}
            onClick={() => {
              invalidate();
              projections.append({
                code: '',
                pointer: '',
                low_sensitivity: false,
              });
            }}
          >
            添加查询投影
          </Button>
        </fieldset>
      </div>
      <Button
        type="button"
        onClick={() => {
          const result = generateDefinition(form.getValues());
          setConfirmed(false);
          if (result.error !== undefined) {
            setPreview(undefined);
            setMessage(result.error);
          } else {
            setMessage(undefined);
            setPreview({ text: result.text, base: value });
          }
        }}
      >
        生成JSON预览
      </Button>
      {message && <p role="alert">{message}</p>}
      {visible && (
        <div className="space-y-3">
          <pre
            aria-label="定义预览"
            className="max-h-96 overflow-auto whitespace-pre-wrap break-all"
          >
            {visible.text}
          </pre>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            已核对预览，确认替换当前JSON草稿
          </label>
          <Button
            type="button"
            disabled={!confirmed}
            onClick={() => {
              if (confirmed && preview?.base === value) onApply(preview.text);
            }}
          >
            填入JSON草稿
          </Button>
        </div>
      )}
    </section>
  );
}
