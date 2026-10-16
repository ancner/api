import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { profileBoundary, type Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { MetadataPagination } from '@/features/identity/metadata-pagination';
import { allows, dataError, typePageSchema } from './contracts';

const statuses = { draft: '草稿', active: '已激活', paused: '已暂停' };

export function TypePicker({
  profile,
  disabled,
  onSelect,
}: {
  profile: Profile;
  disabled: boolean;
  onSelect: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  if (!allows(profile, 'data.type.read')) return null;
  return (
    <div className="space-y-3">
      <Button
        type="button"
        variant="outline"
        disabled={disabled}
        aria-expanded={open && !disabled}
        onClick={() => setOpen(!open)}
      >
        {open ? '关闭类型选择' : '从目录选择类型'}
      </Button>
      {open && !disabled && (
        <TypeCatalogue
          profile={profile}
          onSelect={(id) => {
            onSelect(id);
            setOpen(false);
          }}
        />
      )}
    </div>
  );
}

function TypeCatalogue({
  profile,
  onSelect,
}: {
  profile: Profile;
  onSelect: (id: string) => void;
}) {
  const { session } = useApplication();
  const [page, setPage] = useState(1);
  const types = useQuery({
    queryKey: ['data', profileBoundary(profile), 'type-picker', page],
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-types',
        params: { page, page_size: 20 },
        signal,
        schema: typePageSchema.refine(
          (value) => value.page === page && value.page_size === 20,
        ),
      }),
  });
  return (
    <section
      aria-label="选择数据类型"
      className="space-y-3 rounded-md border p-3"
    >
      <p className="text-sm">
        按页浏览当前授权目录。选择只填入编号，不提交或领取；类型状态以服务端实际处理为准，不表示有可领取数据。也可关闭后手动填写编号。
      </p>
      <Button
        type="button"
        variant="outline"
        disabled={types.isFetching}
        onClick={() => void types.refetch()}
      >
        刷新可选类型
      </Button>
      {types.isFetching || types.isPending ? (
        <p role="status">正在读取可选类型…</p>
      ) : types.isError ? (
        <p role="alert">{dataError(types.error) ?? publicError(types.error)}</p>
      ) : (
        <>
          {types.data.items.length === 0 && <p>当前页没有可选类型。</p>}
          <ul className="space-y-2">
            {types.data.items.map((value) => (
              <li key={value.id} className="space-y-1">
                <Button
                  type="button"
                  variant="outline"
                  className="h-auto min-h-10 whitespace-normal break-all py-2 text-left"
                  onClick={() => onSelect(value.id)}
                >
                  选择：{value.name} · {value.code} · {statuses[value.status]}
                </Button>
                <p className="break-all text-xs">{value.id}</p>
              </li>
            ))}
          </ul>
          <MetadataPagination
            label="可选类型分页"
            page={page}
            pageSize={20}
            total={types.data.total}
            disabled={types.isFetching}
            onPage={setPage}
          />
        </>
      )}
    </section>
  );
}
