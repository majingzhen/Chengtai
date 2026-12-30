-- 默认不设预算，空值表示不限。委托单仍可单独写明上限。
UPDATE settings SET value_json='{"max_steps":null,"max_minutes":null,"max_output_chars":null,"max_tokens":null}'
WHERE key='default_budget';
