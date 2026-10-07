import { z } from 'zod';

const password = z
  .string()
  .refine(
    (value) => Array.from(value).length >= 1 && Array.from(value).length <= 128,
    '请输入密码，最多128个字符',
  );
export const loginForm = z.object({
  username: z
    .string()
    .trim()
    .toLowerCase()
    .regex(
      /^[a-z0-9][a-z0-9_.-]{2,63}$/,
      '请输入有效账号（3–64位字母、数字或_.-）',
    ),
  password,
});
export const verifyForm = z.object({ password });
export const passwordForm = z
  .object({
    current_password: password,
    new_password: z
      .string()
      .refine(
        (value) =>
          Array.from(value).length >= 15 && Array.from(value).length <= 128,
        '新密码须为15–128个字符',
      ),
    confirm_password: z.string(),
  })
  .refine((value) => value.new_password === value.confirm_password, {
    message: '两次输入的新密码不一致',
    path: ['confirm_password'],
  });
