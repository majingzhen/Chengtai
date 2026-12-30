-- 手动粘贴原共用 manual/local/paste 会话，不同时间粘贴的消息会混进同一份会话摘要与简报线程。
-- 改为：填了会话名的粘贴按会话名归组，未填会话名的每条各自成会话（会话标识由提交编号派生）。
UPDATE messages SET chat_id = CASE
    WHEN chat_name IS NOT NULL AND trim(chat_name) <> ''
        THEN 'paste-c-' || substr(sha256(trim(chat_name)), 1, 16)
    ELSE 'paste-' || external_id
END
 WHERE source = 'manual' AND account_id = 'local' AND chat_id = 'paste';

UPDATE suggestions
   SET chat_id = (SELECT m.chat_id FROM messages m WHERE m.id = suggestions.anchor_message_id)
 WHERE source = 'manual' AND account_id = 'local' AND chat_id = 'paste'
   AND EXISTS (SELECT 1 FROM messages m WHERE m.id = suggestions.anchor_message_id);

DELETE FROM thread_summaries
 WHERE source = 'manual' AND account_id = 'local' AND chat_id = 'paste';

-- 旧简报条目保留原有线程键（读取时按 basis.threads 取消息），只把展开原文用的 chat_id 指向新会话。
UPDATE digests
   SET entries = (
       SELECT json_group_array(json(
           CASE WHEN json_extract(e.value, '$.source') = 'manual'
                  AND json_extract(e.value, '$.account_id') = 'local'
                  AND json_extract(e.value, '$.chat_id') = 'paste'
                THEN json_set(e.value, '$.chat_id', COALESCE((
                    SELECT m.chat_id FROM messages m
                     WHERE m.id = json_extract(e.value, '$.message_ids[0]')), ''))
                ELSE e.value END))
       FROM json_each(digests.entries) AS e
   )
 WHERE json_valid(entries)
   AND EXISTS (SELECT 1 FROM json_each(digests.entries) AS e
               WHERE json_extract(e.value, '$.source') = 'manual'
                 AND json_extract(e.value, '$.account_id') = 'local'
                 AND json_extract(e.value, '$.chat_id') = 'paste');
