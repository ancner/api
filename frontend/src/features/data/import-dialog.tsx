import { useMemo, useRef, useState } from 'react';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { Modal } from '@/components/ui/dialog';
import { secureUuid } from '@/lib/uuid';
import { allows, type DataType } from './contracts';
import {
  buildPayload,
  csvEscape,
  parseImport,
  supportsForm,
  typeColumns,
  type ImportRow,
} from './model';
import { outcomeText, submitRecord } from './submit';

const MAX_ROWS = 2000;
const CONCURRENCY = 3;

type RowState =
  | 'waiting'
  | 'sending'
  | 'ok'
  | 'duplicate'
  | 'inactive'
  | 'invalid'
  | 'error'
  | 'unknown';
type Row = ImportRow & {
  submissionId: string;
  state: RowState;
  message?: string;
};

const stateLabel: Record<RowState, string> = {
  waiting: '待导入',
  sending: '导入中…',
  ok: '成功',
  duplicate: outcomeText.duplicate,
  inactive: outcomeText.inactive,
  invalid: outcomeText.invalid,
  error: outcomeText.error,
  unknown: outcomeText.unknown,
};
const stateClass = (state: RowState) =>
  state === 'ok'
    ? 'badge badge-success'
    : state === 'waiting' || state === 'sending'
      ? 'badge'
      : state === 'duplicate' || state === 'unknown'
        ? 'badge badge-warning'
        : 'badge text-destructive';

export function ImportDialog({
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
  const [text, setText] = useState('');
  const [rows, setRows] = useState<Row[]>([]);
  const [ignored, setIgnored] = useState<string[]>([]);
  const [parseError, setParseError] = useState<string>();
  const [running, setRunning] = useState(false);
  const stop = useRef(false);
  const canRead = allows(profile, 'data.read');

  const counts = useMemo(() => {
    const c: Record<RowState, number> = {
      waiting: 0,
      sending: 0,
      ok: 0,
      duplicate: 0,
      inactive: 0,
      invalid: 0,
      error: 0,
      unknown: 0,
    };
    for (const row of rows) c[row.state] += 1;
    return c;
  }, [rows]);
  const finished = rows.length - counts.waiting - counts.sending;

  function preview() {
    const parsed = parseImport(text, columns);
    setParseError(parsed.error);
    setIgnored(parsed.ignored);
    if (parsed.error) return setRows([]);
    if (parsed.rows.length > MAX_ROWS)
      setParseError(`一次最多导入 ${MAX_ROWS} 行，已截取前 ${MAX_ROWS} 行。`);
    setRows(
      parsed.rows.slice(0, MAX_ROWS).map((row) => {
        const built = buildPayload(columns, row.values);
        return 'errors' in built
          ? {
              ...row,
              submissionId: secureUuid(),
              state: 'invalid' as const,
              message: Object.entries(built.errors)
                .map(([k, v]) => `${k}：${v}`)
                .join('；'),
            }
          : { ...row, submissionId: secureUuid(), state: 'waiting' as const };
      }),
    );
  }

  async function run(target: RowState[]) {
    if (!type) return;
    stop.current = false;
    setRunning(true);
    const indices = rows
      .map((row, index) => (target.includes(row.state) ? index : -1))
      .filter((index) => index >= 0);
    let cursor = 0;
    const update = (index: number, change: Partial<Row>) =>
      setRows((current) =>
        current.map((row, i) => (i === index ? { ...row, ...change } : row)),
      );
    const worker = async () => {
      for (;;) {
        if (stop.current) return;
        const index = cursor++;
        const position = indices[index];
        if (position === undefined) return;
        const row = rows[position];
        if (!row) return;
        const built = buildPayload(columns, row.values);
        if ('errors' in built) {
          update(position, { state: 'invalid' });
          continue;
        }
        update(position, { state: 'sending' });
        const result = await submitRecord(
          session,
          profile.id,
          type.id,
          built.payload,
          canRead,
          row.submissionId,
        );
        update(
          position,
          result.status === 'ok'
            ? { state: 'ok', message: undefined }
            : { state: result.status, message: result.message },
        );
      }
    };
    await Promise.all(Array.from({ length: CONCURRENCY }, () => worker()));
    setRunning(false);
    onSaved();
  }

  function download(name: string, content: string) {
    const url = URL.createObjectURL(
      new Blob(['﻿' + content], { type: 'text/csv;charset=utf-8' }),
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    link.click();
    URL.revokeObjectURL(url);
  }
  const keys = columns.map((c) => c.key);
  const failed = rows.filter(
    (r) => !['ok', 'waiting', 'sending'].includes(r.state),
  );

  return (
    <Modal
      title="批量导入数据"
      onClose={running ? () => undefined : onClose}
      wide
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-end gap-3">
          <label className="space-y-1.5 text-sm font-medium">
            导入到数据模型
            <select
              className="select mt-1.5 block min-w-56"
              value={typeId}
              disabled={running}
              onChange={(e) => {
                setTypeId(e.target.value);
                setRows([]);
                setParseError(undefined);
              }}
            >
              {types.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}（{t.code}）
                </option>
              ))}
            </select>
          </label>
          <Button
            type="button"
            variant="outline"
            disabled={!type || !supportsForm(type)}
            onClick={() =>
              download(
                `${type?.code ?? 'template'}-模板.csv`,
                keys.join(',') + '\n',
              )
            }
          >
            <Icon name="download" />
            下载 CSV 模板
          </Button>
          <label className="inline-flex h-10 cursor-pointer items-center gap-2 rounded-md border border-border px-4 text-sm font-medium hover:bg-muted">
            <Icon name="upload" />
            选择文件
            <input
              type="file"
              accept=".csv,.tsv,.txt,.json,.jsonl"
              className="sr-only"
              disabled={running}
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (!file) return;
                void file.text().then((content) => {
                  setText(content);
                  setRows([]);
                });
                e.target.value = '';
              }}
            />
          </label>
        </div>
        <p className="text-xs leading-5 text-muted-foreground">
          支持 CSV / TSV（第一行为字段标识：{keys.join('、') || '—'}），也支持
          JSON 数组或每行一个 JSON 对象。可直接从 Excel
          复制粘贴。每行单独提交并各自判重，重复的会被跳过。
        </p>
        <textarea
          className="textarea min-h-32"
          spellCheck={false}
          aria-label="导入内容"
          placeholder={`${keys.join(',')}\n张三,13800000000`}
          value={text}
          disabled={running}
          onChange={(e) => {
            setText(e.target.value);
            setRows([]);
          }}
        />
        {parseError && (
          <p role="alert" className="notice text-destructive">
            {parseError}
          </p>
        )}
        {ignored.length > 0 && (
          <p className="text-xs text-warning">
            以下列不属于该模型，已忽略：{ignored.join('、')}
          </p>
        )}
        {rows.length === 0 ? (
          <div className="modal-actions flex justify-end gap-2">
            <Button variant="outline" onClick={onClose}>
              关闭
            </Button>
            <Button disabled={!text.trim() || !type} onClick={preview}>
              解析并预览
            </Button>
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
              <p role="status">
                共 {rows.length} 行 · 成功 {counts.ok} · 重复 {counts.duplicate}{' '}
                · 失败 {counts.invalid + counts.error + counts.inactive} ·
                未确认 {counts.unknown}
                {running && ` · 进度 ${finished}/${rows.length}`}
              </p>
              <div className="h-2 w-40 overflow-hidden rounded-full bg-muted">
                <div
                  className="h-full bg-primary transition-all"
                  style={{
                    width: `${rows.length ? (finished / rows.length) * 100 : 0}%`,
                  }}
                />
              </div>
            </div>
            <div className="table-wrap max-h-72 overflow-y-auto">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>行</th>
                    {columns.slice(0, 4).map((c) => (
                      <th key={c.key}>{c.key}</th>
                    ))}
                    <th>结果</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.slice(0, 200).map((row) => (
                    <tr key={row.line}>
                      <td>{row.line}</td>
                      {columns.slice(0, 4).map((c) => (
                        <td key={c.key} className="max-w-40 truncate">
                          {String(row.values[c.key] ?? '')}
                        </td>
                      ))}
                      <td>
                        <span className={stateClass(row.state)}>
                          {stateLabel[row.state]}
                        </span>
                        {row.message && row.state === 'invalid' && (
                          <span className="ml-2 text-xs text-muted-foreground">
                            {row.message}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {rows.length > 200 && (
              <p className="text-xs text-muted-foreground">
                仅预览前 200 行，导入会处理全部行。
              </p>
            )}
            <div className="modal-actions flex flex-wrap justify-end gap-2">
              {failed.length > 0 && !running && (
                <Button
                  variant="outline"
                  onClick={() =>
                    download(
                      '导入失败行.csv',
                      [
                        [...keys, '原因'].map(csvEscape).join(','),
                        ...failed.map((r) =>
                          [
                            ...keys.map((k) => r.values[k] ?? ''),
                            stateLabel[r.state] +
                              (r.message ? `（${r.message}）` : ''),
                          ]
                            .map(csvEscape)
                            .join(','),
                        ),
                      ].join('\n'),
                    )
                  }
                >
                  <Icon name="download" />
                  导出未成功的行
                </Button>
              )}
              {counts.unknown > 0 && !running && (
                <Button variant="outline" onClick={() => void run(['unknown'])}>
                  重试未确认的行
                </Button>
              )}
              {running ? (
                <Button variant="outline" onClick={() => (stop.current = true)}>
                  停止
                </Button>
              ) : (
                <>
                  <Button variant="outline" onClick={() => setRows([])}>
                    重新编辑
                  </Button>
                  {counts.waiting > 0 ? (
                    <Button onClick={() => void run(['waiting'])}>
                      开始导入 {counts.waiting} 行
                    </Button>
                  ) : (
                    <Button onClick={onClose}>完成</Button>
                  )}
                </>
              )}
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
