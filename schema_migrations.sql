-- Idempotent migrations (run after schema.sql). PostgreSQL 11+.

CREATE TABLE IF NOT EXISTS accounts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  bank TEXT NOT NULL,
  account_type TEXT NOT NULL CHECK (account_type IN ('savings', 'credit_card', 'other')),
  label TEXT NOT NULL,
  mask_last4 TEXT,
  currency TEXT DEFAULT 'INR',
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_bank_type_mask
  ON accounts (bank, account_type, (COALESCE(mask_last4, '')));

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS account_id UUID REFERENCES accounts(id);
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS txn_type TEXT NOT NULL DEFAULT 'expense';
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS balance_after NUMERIC(14, 2);

UPDATE transactions SET txn_type = 'income' WHERE amount > 0 AND txn_type = 'expense';

CREATE INDEX IF NOT EXISTS idx_transactions_account_id ON transactions (account_id);
CREATE INDEX IF NOT EXISTS idx_transactions_txn_type ON transactions (txn_type);
CREATE INDEX IF NOT EXISTS idx_transactions_merchant ON transactions (merchant);

CREATE TABLE IF NOT EXISTS budgets (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  year_month TEXT NOT NULL,
  category TEXT NOT NULL,
  account_id UUID REFERENCES accounts(id),
  amount_limit NUMERIC(14, 2) NOT NULL,
  rollover BOOLEAN DEFAULT false,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_budgets_global
  ON budgets (year_month, category) WHERE account_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_budgets_per_account
  ON budgets (year_month, category, account_id) WHERE account_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS savings_goals (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL,
  target_amount NUMERIC(14, 2) NOT NULL,
  target_date DATE,
  linked_category TEXT,
  saved_amount NUMERIC(14, 2) NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS loan_ledger (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  counterparty TEXT NOT NULL,
  direction TEXT NOT NULL CHECK (direction IN ('lent', 'borrowed')),
  amount NUMERIC(14, 2) NOT NULL,
  note TEXT,
  txn_date DATE NOT NULL,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS scenarios (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL,
  monthly_income_delta NUMERIC(14, 2) DEFAULT 0,
  monthly_expense_delta NUMERIC(14, 2) DEFAULT 0,
  one_time_cash NUMERIC(14, 2) DEFAULT 0,
  created_at TIMESTAMPTZ DEFAULT now()
);
