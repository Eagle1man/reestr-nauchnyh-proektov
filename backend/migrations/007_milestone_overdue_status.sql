-- Обработка 007: просрочка контрольной точки — вычисляемый признак,
-- а не сохраняемый статус (п.5.4).
--
-- Старый recompute_risk записывал status='overdue' и не снимал его после
-- переноса срока. Из-за этого точка с будущей датой оставалась «Просрочена».
-- Возвращаем такие строки в рабочее состояние; дальнейшие отчёты считают
-- просрочку по planned_date и status NOT IN ('done','cancelled').

UPDATE milestones
SET status = 'planned', updated_at = strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
WHERE status = 'overdue';
