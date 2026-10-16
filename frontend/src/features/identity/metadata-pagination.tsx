import { Button } from '@/components/ui/button';

export function MetadataPagination({
  label,
  page,
  total,
  pageSize,
  disabled,
  onPage,
}: {
  label: string;
  page: number;
  total: number;
  pageSize: number;
  disabled: boolean;
  onPage: (page: number) => void;
}) {
  return (
    <nav
      aria-label={label}
      className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-5"
    >
      <p className="text-xs text-muted-foreground">
        第{page}页 · 共{total}项
      </p>
      <div className="flex gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || page === 1}
          onClick={() => onPage(page - 1)}
        >
          上一页
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || page * pageSize >= total}
          onClick={() => onPage(page + 1)}
        >
          下一页
        </Button>
      </div>
    </nav>
  );
}
