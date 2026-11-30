-- Chạy một lần trong Supabase: SQL Editor -> dán toàn bộ -> Run.

create table if not exists accounts (
  id               uuid primary key default gen_random_uuid(),
  hrm_username     text unique not null,
  hrm_password_enc text not null,
  employee_id      text,
  company_id       text,
  full_name        text,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now(),
  last_login_at    timestamptz
);

create table if not exists configs (
  account_id           uuid primary key references accounts(id) on delete cascade,
  store_id             text,
  store_name           text,
  target_week          text not null default 'next',          -- 'this' | 'next'
  items                jsonb not null default '[]'::jsonb,     -- [{weekday:int(0=T2..6=CN), shift_id, shift_name}]
  enabled              boolean not null default false,
  lead_seconds         int not null default 90,
  retry_window_seconds int not null default 120,
  retry_interval_ms    int not null default 400,
  updated_at           timestamptz not null default now()
);

-- Quán có cần quản lý duyệt ca không? true: ca "Chờ duyệt" chưa chắc chắn; false: đăng ký xong là có ca.
alter table configs add column if not exists requires_approval boolean not null default true;

-- Tính năng tuỳ chọn, MẶC ĐỊNH TẮT (tập trung vào đăng ký tự động cho tuần kế tiếp):
alter table configs add column if not exists allow_register_now boolean not null default false;   -- nút "Đăng ký ngay"
alter table configs add column if not exists allow_this_week boolean not null default false;      -- đăng ký cho "Tuần hiện tại"

create table if not exists run_logs (
  id          bigserial primary key,
  account_id  uuid references accounts(id) on delete cascade,
  run_at      timestamptz not null default now(),
  target_date date,
  shift_id    text,
  status      text,              -- ok | error | info
  message     text
);
create index if not exists run_logs_acct_idx on run_logs(account_id, run_at desc);
