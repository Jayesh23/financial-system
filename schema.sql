CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS transactions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  source_bank TEXT,
  account_mask TEXT,
  date DATE,
  posted_date DATE,
  description TEXT NOT NULL,
  merchant TEXT,
  amount NUMERIC(14, 2) NOT NULL,
  currency TEXT DEFAULT 'INR',
  category TEXT NOT NULL,
  subcategory TEXT,
  tags JSONB DEFAULT '[]'::jsonb,
  import_id TEXT UNIQUE NOT NULL,
  raw_file TEXT NOT NULL,
  created_at TIMESTAMPTZ DEFAULT now(),
  updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS merchant_mappings (
  id SERIAL PRIMARY KEY,
  token TEXT UNIQUE NOT NULL,
  category TEXT NOT NULL,
  example TEXT,
  created_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions (date);
CREATE INDEX IF NOT EXISTS idx_transactions_category ON transactions (category);

