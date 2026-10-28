import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import {
  MAX_FIELDS,
  MAX_SHOWN,
  kindLabels,
  LONGTEXT_DEFAULT,
  listable,
  TEXT_MAX,
  newField,
  parseFieldKeys,
  toDefinition,
  type DedupChoice,
  type DedupScope,
  type FieldKind,
  type DesignerValue,
  type ModelField,
  validateDesign,
} from './model';

export function ModelDesigner({
  value,
  onChange,
  codeLocked = false,
  disabled = false,
}: {
  value: DesignerValue;
  onChange: (next: DesignerValue) => void;
  codeLocked?: boolean;
  disabled?: boolean;
}) {
  const [quick, setQuick] = useState('');
  const [quickError, setQuickError] = useState<string>();
  const [showJson, setShowJson] = useState(false);
  const shown = value.fields.filter((f) => f.show).length;
  const problem = validateDesign(value, codeLocked);

  const patch = (index: number, change: Partial<ModelField>) =>
    onChange({
      ...value,
      fields: value.fields.map((f, i) =>
        i === index ? { ...f, ...change } : f,
      ),
    });
  const remove = (index: number) =>
    onChange({ ...value, fields: value.fields.filter((_, i) => i !== index) });
  const move = (index: number, by: -1 | 1) => {
    const target = index + by;
    if (target < 0 || target >= value.fields.length) return;
    const fields = [...value.fields];
    const [item] = fields.splice(index, 1);
    if (item) fields.splice(target, 0, item);
    onChange({ ...value, fields });
  };
  function addQuick() {
    const { keys, invalid } = parseFieldKeys(quick);
    const existing = new Set(value.fields.map((f) => f.key));
    const fresh = keys.filter((k) => !existing.has(k));
    if (invalid.length)
      setQuickError(
        `这些标识不合法：${invalid.join('、')}。需以小写字母开头，只含小写字母、数字、下划线。`,
      );
    else setQuickError(undefined);
    if (!fresh.length) return;
    const room = MAX_FIELDS - value.fields.length;
    const take = fresh.slice(0, room);
    let showable = MAX_SHOWN - shown;
    const added = take.map((key) => {
      const field = newField(key);
      field.show = showable > 0;
      showable -= 1;
      return field;
    });
    onChange({ ...value, fields: [...value.fields, ...added] });
    if (take.length < fresh.length)
      setQuickError(`字段最多${MAX_FIELDS}个，已添加前${take.length}个。`);
    else if (!invalid.length) setQuick('');
  }
  const unique = value.fields.filter((f) => f.unique).length;

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="space-y-1.5 text-sm font-medium">
          模型名称
          <input
            className="mt-1.5 h-10 w-full rounded-md border border-border bg-background px-3 text-sm font-normal outline-none focus-visible:ring-2 focus-visible:ring-ring"
            placeholder="例如：客户线索"
            value={value.name}
            maxLength={100}
            disabled={disabled}
            onChange={(e) => onChange({ ...value, name: e.target.value })}
          />
        </label>
        <label className="space-y-1.5 text-sm font-medium">
          模型代码
          <input
            className="mt-1.5 h-10 w-full rounded-md border border-border bg-background px-3 font-mono text-sm font-normal outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:bg-muted"
            placeholder="例如：customer_leads"
            value={value.code}
            maxLength={64}
            disabled={disabled || codeLocked}
            onChange={(e) =>
              onChange({ ...value, code: e.target.value.toLowerCase() })
            }
          />
          <span className="block text-xs font-normal text-muted-foreground">
            创建后不可修改，用于接口调用。
          </span>
        </label>
      </div>

      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold">
            字段{' '}
            <span className="font-normal text-muted-foreground">
              （{value.fields.length}/{MAX_FIELDS}）
            </span>
          </h3>
        </div>
        <div className="flex flex-wrap gap-2">
          <input
            aria-label="快速添加字段"
            className="h-10 min-w-0 flex-1 rounded-md border border-border bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
            placeholder="快速添加：用逗号或空格分隔字段标识，如 name, phone, email"
            value={quick}
            disabled={disabled}
            onChange={(e) => setQuick(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                addQuick();
              }
            }}
          />
          <Button
            type="button"
            variant="outline"
            disabled={disabled || !quick.trim()}
            onClick={addQuick}
          >
            <Icon name="plus" />
            添加
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={disabled || value.fields.length >= MAX_FIELDS}
            onClick={() =>
              onChange({
                ...value,
                fields: [
                  ...value.fields,
                  { ...newField(''), show: shown < MAX_SHOWN },
                ],
              })
            }
          >
            空白字段
          </Button>
        </div>
        {quickError && (
          <p role="alert" className="text-sm text-destructive">
            {quickError}
          </p>
        )}

        {value.fields.length === 0 ? (
          <p className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
            还没有字段。在上方输入字段标识（英文小写，如
            name、phone）后点“添加”。
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>字段标识</th>
                  <th>类型</th>
                  <th>最大长度</th>
                  <th title="提交时必须填写">必填</th>
                  <th title="用于判断重复数据">去重</th>
                  <th title="作为列表中的一列显示">列表显示</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {value.fields.map((field, index) => (
                  <tr key={index}>
                    <td>
                      <input
                        aria-label={`第${index + 1}个字段标识`}
                        className="h-9 w-40 rounded-md border border-border bg-background px-2 font-mono text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        value={field.key}
                        disabled={disabled}
                        onChange={(e) =>
                          patch(index, { key: e.target.value.toLowerCase() })
                        }
                      />
                    </td>
                    <td>
                      <select
                        aria-label={`${field.key || '字段'}类型`}
                        className="select h-9"
                        value={field.kind}
                        disabled={disabled}
                        onChange={(e) => {
                          const kind = e.target.value as FieldKind;
                          patch(index, {
                            kind,
                            maxLength:
                              kind === 'longtext'
                                ? LONGTEXT_DEFAULT
                                : kind === 'text'
                                  ? 255
                                  : field.maxLength,
                            show: listable(kind) ? field.show : false,
                            unique: kind === 'json' ? false : field.unique,
                          });
                        }}
                      >
                        {(Object.keys(kindLabels) as FieldKind[]).map(
                          (kind) => (
                            <option key={kind} value={kind}>
                              {kindLabels[kind]}
                            </option>
                          ),
                        )}
                      </select>
                    </td>
                    <td>
                      {field.kind === 'text' || field.kind === 'longtext' ? (
                        <input
                          type="number"
                          aria-label={`${field.key || '字段'}最大长度`}
                          min={field.kind === 'longtext' ? TEXT_MAX + 1 : 1}
                          max={field.kind === 'longtext' ? 65536 : TEXT_MAX}
                          className="h-9 w-24 rounded-md border border-border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                          value={field.maxLength}
                          disabled={disabled}
                          onChange={(e) =>
                            patch(index, { maxLength: Number(e.target.value) })
                          }
                        />
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </td>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${field.key || '字段'}必填`}
                        checked={field.required}
                        disabled={disabled}
                        onChange={(e) =>
                          patch(index, { required: e.target.checked })
                        }
                      />
                    </td>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${field.key || '字段'}参与去重`}
                        checked={field.unique}
                        disabled={disabled || field.kind === 'json'}
                        onChange={(e) =>
                          patch(index, {
                            unique: e.target.checked,
                            required: e.target.checked ? true : field.required,
                          })
                        }
                      />
                    </td>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${field.key || '字段'}在列表显示`}
                        checked={field.show}
                        disabled={
                          disabled ||
                          !listable(field.kind) ||
                          (!field.show && shown >= MAX_SHOWN)
                        }
                        onChange={(e) =>
                          patch(index, { show: e.target.checked })
                        }
                      />
                    </td>
                    <td className="whitespace-nowrap text-right">
                      <button
                        type="button"
                        aria-label="上移"
                        className="rounded p-1 hover:bg-muted disabled:opacity-30"
                        disabled={disabled || index === 0}
                        onClick={() => move(index, -1)}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        aria-label="下移"
                        className="rounded p-1 hover:bg-muted disabled:opacity-30"
                        disabled={disabled || index === value.fields.length - 1}
                        onClick={() => move(index, 1)}
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        aria-label={`删除字段${field.key}`}
                        className="rounded p-1 text-destructive hover:bg-muted"
                        disabled={disabled}
                        onClick={() => remove(index)}
                      >
                        <Icon name="trash" />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="text-xs leading-5 text-muted-foreground">
          未声明的内容同样会被加密保存。“列表显示”的字段以<strong>明文</strong>
          保存，便于在列表中直接查看和搜索，最多{MAX_SHOWN}个（已选{shown}
          个）——请勿选择密码、令牌等敏感字段。
        </p>
      </section>

      <section className="space-y-3">
        <h3 className="text-sm font-semibold">重复数据怎么判断</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          {(
            [
              [
                'fields',
                '按指定字段',
                `勾选上表“去重”列的字段（已选${unique}个），这些字段都相同才算重复，例如手机号相同。`,
              ],
              ['content', '整条内容', '所有内容完全一致才算重复。'],
            ] as [DedupChoice, string, string][]
          ).map(([choice, title, text]) => (
            <label
              key={choice}
              className={`cursor-pointer rounded-lg border p-3 text-sm ${value.dedup === choice ? 'border-primary bg-primary-soft' : 'border-border'}`}
            >
              <input
                type="radio"
                name="dedup"
                className="mr-2"
                checked={value.dedup === choice}
                disabled={disabled}
                onChange={() => onChange({ ...value, dedup: choice })}
              />
              <span className="font-medium">{title}</span>
              <span className="mt-1 block text-xs text-muted-foreground">
                {text}
              </span>
            </label>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="font-medium">去重范围</span>
          <select
            aria-label="去重范围"
            className="select"
            value={value.scope}
            disabled={disabled}
            onChange={(e) =>
              onChange({ ...value, scope: e.target.value as DedupScope })
            }
          >
            <option value="type">所有提交者之间（推荐）</option>
            <option value="owner">仅同一提交者自己的数据</option>
          </select>
        </div>
        {value.scope === 'type' && (
          <p className="text-xs text-muted-foreground">
            跨提交者去重时，被拒绝的提交者能由此得知“这条数据已存在”，但看不到是谁提交的、也看不到内容。
          </p>
        )}
      </section>

      <div>
        <button
          type="button"
          className="text-sm text-primary hover:underline"
          onClick={() => setShowJson(!showJson)}
        >
          {showJson ? '隐藏' : '查看'}将提交的配置（高级）
        </button>
        {showJson && (
          <pre className="mt-2 max-h-64 overflow-auto rounded-md bg-muted p-3 text-xs">
            {JSON.stringify(toDefinition(value), null, 2)}
          </pre>
        )}
      </div>
      {problem && value.fields.length > 0 && (
        <p role="status" className="text-sm text-warning">
          {problem}
        </p>
      )}
    </div>
  );
}
