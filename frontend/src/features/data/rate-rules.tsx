import { Button } from '@/components/ui/button';
import type { RateRule } from './contracts';
import { fieldsProblem, parseFields, rulesProblem } from './rate-rule-checks';

const units = [
  ['秒', 1],
  ['分钟', 60],
  ['小时', 3600],
  ['天', 86400],
] as const;

function split(seconds: number): [number, number] {
  const unit = [...units].reverse().find(([, size]) => seconds % size === 0);
  const size = unit ? unit[1] : 1;
  return [seconds / size, size];
}

/** Open request fields and the limit rules built on them (ADR-048). */
export function RateRules({
  fieldsText,
  onFieldsText,
  rules,
  onRules,
  methods,
  disabled,
}: {
  fieldsText: string;
  onFieldsText: (text: string) => void;
  rules: RateRule[];
  onRules: (rules: RateRule[]) => void;
  methods: { name: string; label: string }[];
  disabled: boolean;
}) {
  const fields = parseFields(fieldsText);
  const fieldError = fieldsProblem(fields);
  const ruleError = fieldError ? undefined : rulesProblem(rules, fields);
  const hasField = rules.some((rule) => rule.by.some((n) => n !== 'ip'));
  const hasAddress = rules.some((rule) => rule.by.includes('ip'));

  function change(index: number, next: Partial<RateRule>) {
    onRules(
      rules.map((rule, at) => (at === index ? { ...rule, ...next } : rule)),
    );
  }

  return (
    <section className="space-y-3" aria-label="访问限流">
      <h3 className="pt-2 text-sm font-semibold">
        访问限流（按开放字段与 IP）
      </h3>
      <p className="text-xs leading-5 text-muted-foreground">
        开放字段是请求体里与 <code>model</code> 同级的自定义字符串（例如{' '}
        <code>openid</code>
        ），只用来给请求分组限频，不会保存。每条规则按“IP、开放字段或它们的组合”各自计数，一次请求要同时通过所有适用规则。没有规则时，沿用上面的“公开访问限流”。
      </p>
      <label className="block space-y-1.5 text-sm font-medium">
        开放字段（逗号分隔，最多 4 个）
        <input
          className="select mt-1.5 block w-full max-w-md"
          placeholder="例如：openid, deviceid"
          value={fieldsText}
          disabled={disabled}
          aria-invalid={Boolean(fieldError)}
          onChange={(e) => onFieldsText(e.target.value)}
        />
      </label>
      {fieldError && (
        <p role="alert" className="text-xs text-destructive">
          {fieldError}
        </p>
      )}
      {rules.map((rule, index) => {
        const [amount, size] = split(rule.window);
        return (
          <fieldset
            key={index}
            className="space-y-2 rounded-lg border border-border p-3"
            aria-label={`限流规则 ${index + 1}`}
          >
            <legend className="px-1 text-sm font-medium">
              规则 {index + 1}
            </legend>
            <div className="flex flex-wrap items-center gap-4 text-sm">
              <span className="text-muted-foreground">按</span>
              {['ip', ...fields].map((name) => (
                <label key={name} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={rule.by.includes(name)}
                    disabled={disabled}
                    aria-label={`规则${index + 1}按${name === 'ip' ? 'IP' : name}`}
                    onChange={(e) =>
                      change(index, {
                        by: e.target.checked
                          ? [...rule.by, name]
                          : rule.by.filter((item) => item !== name),
                      })
                    }
                  />
                  {name === 'ip' ? 'IP' : name}
                </label>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-muted-foreground">每</span>
              <input
                className="select w-24"
                inputMode="numeric"
                aria-label={`规则${index + 1}窗口`}
                value={String(amount)}
                disabled={disabled}
                onChange={(e) =>
                  change(index, { window: Number(e.target.value) * size })
                }
              />
              <select
                className="select w-24"
                aria-label={`规则${index + 1}窗口单位`}
                value={size}
                disabled={disabled}
                onChange={(e) =>
                  change(index, { window: amount * Number(e.target.value) })
                }
              >
                {units.map(([label, value]) => (
                  <option key={label} value={value}>
                    {label}
                  </option>
                ))}
              </select>
              <span className="text-muted-foreground">最多</span>
              <input
                className="select w-28"
                inputMode="numeric"
                aria-label={`规则${index + 1}次数`}
                value={String(rule.limit)}
                disabled={disabled}
                onChange={(e) =>
                  change(index, { limit: Number(e.target.value) })
                }
              />
              <span className="text-muted-foreground">次</span>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="text-muted-foreground">适用对象</span>
              <select
                className="select w-48"
                aria-label={`规则${index + 1}适用对象`}
                value={rule.scope}
                disabled={disabled}
                onChange={(e) =>
                  change(index, { scope: e.target.value as RateRule['scope'] })
                }
              >
                <option value="guests">匿名公开与访问密钥</option>
                <option value="all">所有调用者（含成员）</option>
              </select>
            </div>
            <details className="text-sm">
              <summary className="cursor-pointer text-muted-foreground">
                适用接口：
                {rule.methods.length === 0 ? '全部' : rule.methods.join('、')}
              </summary>
              <div className="mt-2 flex flex-wrap gap-3">
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={rule.methods.length === 0}
                    disabled={disabled}
                    aria-label={`规则${index + 1}适用全部接口`}
                    onChange={() => change(index, { methods: [] })}
                  />
                  全部接口
                </label>
                {methods.map((method) => (
                  <label
                    key={method.name}
                    className="flex items-center gap-1.5"
                  >
                    <input
                      type="checkbox"
                      checked={rule.methods.includes(method.name)}
                      disabled={disabled}
                      aria-label={`规则${index + 1}适用${method.name}`}
                      onChange={(e) =>
                        change(index, {
                          methods: e.target.checked
                            ? [...rule.methods, method.name]
                            : rule.methods.filter((n) => n !== method.name),
                        })
                      }
                    />
                    <span className="font-mono text-xs">{method.name}</span>
                  </label>
                ))}
              </div>
            </details>
            {!disabled && (
              <Button
                size="sm"
                variant="outline"
                onClick={() => onRules(rules.filter((_, at) => at !== index))}
              >
                删除规则 {index + 1}
              </Button>
            )}
          </fieldset>
        );
      })}
      {!disabled && rules.length < 8 && (
        <Button
          size="sm"
          variant="outline"
          onClick={() =>
            onRules([
              ...rules,
              {
                by: ['ip'],
                window: 60,
                limit: 60,
                methods: [],
                scope: 'guests',
              },
            ])
          }
        >
          添加限流规则
        </Button>
      )}
      {ruleError && (
        <p role="alert" className="text-xs text-destructive">
          {ruleError}
        </p>
      )}
      {hasField && !hasAddress && (
        <p role="note" className="notice text-warning">
          只有开放字段规则、没有 IP
          规则：字段值由调用方自己填写，换一个值就能绕过。请再加一条按 IP
          的规则兜底。
        </p>
      )}
    </section>
  );
}
