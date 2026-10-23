// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { DeploymentGate } from './deployment-gate';
import { ApiError, type ApiClient } from '@/lib/http';

afterEach(cleanup);

it('supports the existing deployment only on a definite 404; errors keep business UI closed', async () => {
  const request = vi.fn().mockRejectedValue(new ApiError(503, 'UNAVAILABLE'));
  render(
    <DeploymentGate client={{ request } as ApiClient}>
      <p>业务界面</p>
    </DeploymentGate>,
  );
  await screen.findByRole('alert');
  expect(screen.queryByText('业务界面')).toBeNull();
  request.mockRejectedValue(new ApiError(404, 'NOT_FOUND'));
  await userEvent.click(screen.getByRole('button', { name: '核对初始化状态' }));
  await screen.findByText('业务界面');
});

it('clears secrets on an unknown create result and requires a read-only status before retry', async () => {
  const user = userEvent.setup();
  const request = vi.fn().mockResolvedValue({ state: 'pending' });
  render(
    <DeploymentGate client={{ request } as ApiClient}>
      <p>业务界面</p>
    </DeploymentGate>,
  );
  await screen.findByLabelText('一次性设置码');
  await user.type(
    screen.getByLabelText('一次性设置码'),
    'test-only-0123456789abcdefghijklmnopqrstuv',
  );
  await user.type(screen.getByLabelText('管理员账号'), 'fixture_admin');
  await user.type(screen.getByLabelText('显示名称'), '测试管理员');
  await user.type(
    screen.getByLabelText('管理员密码'),
    'test-only-secure-password',
  );
  await user.type(
    screen.getByLabelText('确认密码'),
    'test-only-secure-password',
  );
  request.mockRejectedValueOnce(new ApiError(0, 'NETWORK_UNAVAILABLE'));
  await user.click(screen.getByRole('button', { name: '创建超级管理员' }));
  await screen.findByText('初始化结果尚未确认，请先核对状态，不要重复提交。');
  expect(
    (screen.getByLabelText('一次性设置码') as HTMLInputElement).value,
  ).toBe('');
  expect((screen.getByLabelText('管理员密码') as HTMLInputElement).value).toBe(
    '',
  );
  expect(
    (
      screen.getByRole('button', {
        name: '创建超级管理员',
      }) as HTMLButtonElement
    ).matches(':disabled'),
  ).toBe(true);
  expect(request.mock.calls.filter(([r]) => r.method === 'POST')).toHaveLength(
    1,
  );
  request.mockResolvedValueOnce({ state: 'complete' });
  await user.click(screen.getByRole('button', { name: '核对初始化状态' }));
  await screen.findByText('业务界面');
  expect(request.mock.calls.filter(([r]) => r.method === 'POST')).toHaveLength(
    1,
  );
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});

it('does not accept a late status after unmount and cancels the pending read', async () => {
  const request = vi.fn().mockImplementation(() => new Promise(() => {}));
  const view = render(
    <DeploymentGate client={{ request } as ApiClient}>
      <p>业务界面</p>
    </DeploymentGate>,
  );
  await waitFor(() => expect(request).toHaveBeenCalledOnce());
  const signal = request.mock.calls[0]?.[0].signal as AbortSignal | undefined;
  if (!signal) throw new Error('Missing cancellation signal');
  view.unmount();
  expect(signal.aborted).toBe(true);
});
