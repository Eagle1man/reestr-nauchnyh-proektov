-- Индексы под реальные запросы (003).
--
-- ЗАЧЕМ. Нагрузочный прогон на копии базы (10 000 проектов, 120 000 связанных
-- записей) показал: список проектов отвечал 1,5 секунды, а страница с
-- offset=5000 — 60 секунд. Причина не в объёме, а в отсутствии индексов:
--   * список сортирует все проекты по updated_at и фильтрует по archived_at;
--   * в каждой строке считается число просроченных точек подзапросом по
--     milestones.project_id — без индекса это полный просмотр таблицы на
--     каждую строку, то есть квадратичная работа.
--
-- ЧТО ДАЮТ. Список и фильтры перестают сканировать таблицу целиком, а
-- подзапрос по точкам идёт по индексу. Индексы не меняют данные и не влияют
-- на корректность — только на скорость.

-- Список: активные проекты, свежие сверху (самый частый запрос).
CREATE INDEX IF NOT EXISTS idx_projects_archived_updated
    ON projects (archived_at, updated_at DESC);

-- Фильтры из FR-25.
CREATE INDEX IF NOT EXISTS idx_projects_status ON projects (status);
CREATE INDEX IF NOT EXISTS idx_projects_risk ON projects (risk_level);
CREATE INDEX IF NOT EXISTS idx_projects_program ON projects (program_id);
CREATE INDEX IF NOT EXISTS idx_projects_leader ON projects (leader_person_id);
CREATE INDEX IF NOT EXISTS idx_projects_code ON projects (code);

-- Точки проекта: и для подзапроса «просроченные», и для карточки.
CREATE INDEX IF NOT EXISTS idx_milestones_project
    ON milestones (project_id, archived_at, status);

-- Результаты: связь с проектом и фильтр по виду результата.
CREATE INDEX IF NOT EXISTS idx_result_projects_project
    ON result_projects (project_id);
CREATE INDEX IF NOT EXISTS idx_results_type ON results (result_type);

-- Журнал аудита: история по объекту и выборка по времени.
CREATE INDEX IF NOT EXISTS idx_audit_object ON audit_events (object_id, happened_at);
CREATE INDEX IF NOT EXISTS idx_audit_happened ON audit_events (happened_at);

-- Поиск людей по фамилии (справочники и подстановка руководителя).
CREATE INDEX IF NOT EXISTS idx_persons_name ON persons (full_name);
