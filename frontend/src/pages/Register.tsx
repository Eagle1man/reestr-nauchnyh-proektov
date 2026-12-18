import { FormEvent, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth';
import { RegisterPayload } from '../api';
import { ErrorAlert, Field } from '../components/ui';
import { DEPARTMENTS, DEPARTMENT_OTHER } from '../data/departments';

const DEGREE_OPTIONS = [
  { value: 'none', label: 'Нет' },
  { value: 'candidate', label: 'Кандидат наук' },
  { value: 'doctor', label: 'Доктор наук' },
] as const;

const TITLE_OPTIONS = [
  { value: 'none', label: 'Нет' },
  { value: 'docent', label: 'Доцент' },
  { value: 'professor', label: 'Профессор' },
] as const;

const ROLE_OPTIONS = [
  { value: 'teacher', label: 'Преподаватель' },
  { value: 'researcher', label: 'Научный сотрудник' },
] as const;

const TRANSLIT: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z',
  и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r',
  с: 's', т: 't', у: 'u', ф: 'f', х: 'kh', ц: 'ts', ч: 'ch', ш: 'sh', щ: 'sch',
  ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
};

function translit(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .split('')
    .map((ch) => TRANSLIT[ch] ?? ch)
    .join('');
}

function suggestLogin(fullName: string): string {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '';
  const surname = translit(parts[0]);
  const initials = parts
    .slice(1, 3)
    .map((p) => translit(p).slice(0, 1))
    .join('');
  const raw = initials ? `${surname}.${initials}` : surname;
  const cleaned = raw
    .replace(/[^a-z0-9._-]+/g, '')
    .replace(/^[._-]+|[._-]+$/g, '')
    .slice(0, 40);
  return cleaned;
}

function validatePassword(password: string): string | null {
  if (password.length < 12) return 'Пароль должен быть не короче 12 символов.';
  if (!/[a-zа-яё]/.test(password)) return 'Добавьте строчную букву.';
  if (!/[A-ZА-ЯЁ]/.test(password)) return 'Добавьте прописную букву.';
  if (!/\d/.test(password)) return 'Добавьте цифру.';
  if (!/[^A-Za-zА-Яа-яЁё0-9\s]/.test(password)) return 'Добавьте спецсимвол (например !, ?, #, _).';
  return null;
}

const PASSWORD_RULES: { label: string; ok: (value: string) => boolean }[] = [
  { label: '12+ символов', ok: (v) => v.length >= 12 },
  { label: 'строчная буква', ok: (v) => /[a-zа-яё]/.test(v) },
  { label: 'прописная буква', ok: (v) => /[A-ZА-ЯЁ]/.test(v) },
  { label: 'цифра', ok: (v) => /\d/.test(v) },
  { label: 'спецсимвол (!, ?, #, _)', ok: (v) => /[^A-Za-zА-Яа-яЁё0-9\s]/.test(v) },
];

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

type FieldKey =
  | 'fullName' | 'position' | 'department' | 'email'
  | 'phone' | 'login' | 'password' | 'password2';

type FieldErrors = Partial<Record<FieldKey, string>>;

function loginLooksValid(login: string): boolean {
  return /^[A-Za-z0-9._-]{3,40}$/.test(login);
}

export default function RegisterPage() {
  const { user, register } = useAuth();
  const navigate = useNavigate();

  const [fullName, setFullName] = useState('');
  const [position, setPosition] = useState('');
  const [departmentChoice, setDepartmentChoice] = useState('');
  const [departmentOther, setDepartmentOther] = useState('');
  const [personRole, setPersonRole] = useState<'teacher' | 'researcher'>('teacher');
  const [academicDegree, setAcademicDegree] = useState<'none' | 'candidate' | 'doctor'>('none');
  const [academicTitle, setAcademicTitle] = useState<'none' | 'docent' | 'professor'>('none');
  const [email, setEmail] = useState('');
  const [phone, setPhone] = useState('');
  const [login, setLogin] = useState('');
  const [loginTouched, setLoginTouched] = useState(false);
  const [password, setPassword] = useState('');
  const [password2, setPassword2] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [busy, setBusy] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);

  const loginSuggestion = useMemo(() => suggestLogin(fullName), [fullName]);

  useEffect(() => {
    if (error) errorRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }, [error]);

  if (user) return <Navigate to="/" replace />;

  const effectiveDepartment = departmentChoice === DEPARTMENT_OTHER
    ? departmentOther.trim()
    : departmentChoice.trim();

  function clearFieldError(key: FieldKey) {
    setFieldErrors((prev) => {
      if (!prev[key]) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    if (error) setError(null);
  }

  function onFullNameChange(value: string) {
    setFullName(value);
    clearFieldError('fullName');
    if (!loginTouched) {
      setLogin(suggestLogin(value));
      clearFieldError('login');
    }
  }

  function onLoginChange(value: string) {
    setLoginTouched(true);
    setLogin(value);
    clearFieldError('login');
  }

  function validateForm(): FieldErrors {
    const errs: FieldErrors = {};
    const trimmedName = fullName.trim();
    const trimmedPosition = position.trim();
    const trimmedEmail = email.trim();
    const trimmedPhone = phone.trim();
    const trimmedLogin = login.trim();

    if (!trimmedName) {
      errs.fullName = 'Укажите ФИО полностью.';
    } else if (trimmedName.split(/\s+/).length < 2) {
      errs.fullName = 'Укажите фамилию и имя (лучше полностью, с отчеством).';
    }

    if (!trimmedPosition) {
      errs.position = 'Укажите должность.';
    } else if (trimmedPosition.length < 2) {
      errs.position = 'Укажите должность (не короче 2 символов).';
    }

    if (!departmentChoice) {
      errs.department = 'Выберите подразделение из списка.';
    } else if (departmentChoice === DEPARTMENT_OTHER && departmentOther.trim().length < 2) {
      errs.department = 'Напишите название подразделения (не короче 2 символов).';
    }

    if (!trimmedEmail) {
      errs.email = 'Укажите контактный e-mail.';
    } else if (!EMAIL_RE.test(trimmedEmail)) {
      errs.email = 'Проверьте e-mail: пример ivanov@iubip.ru.';
    }

    if (!trimmedPhone) {
      errs.phone = 'Укажите телефон.';
    } else {
      const digits = trimmedPhone.replace(/\D/g, '');
      if (digits.length < 10 || digits.length > 15) {
        errs.phone = 'Телефон должен содержать 10–15 цифр. Пример: +7 900 000-00-00.';
      }
    }

    if (!loginLooksValid(trimmedLogin)) {
      errs.login = 'Логин: 3–40 символов, латиница, цифры, точка, подчёркивание или дефис.';
    }

    if (!password) {
      errs.password = 'Придумайте пароль.';
    } else {
      const passwordProblem = validatePassword(password);
      if (passwordProblem) errs.password = passwordProblem;
    }

    if (!password2) {
      errs.password2 = 'Повторите пароль.';
    } else if (password2 !== password) {
      errs.password2 = 'Пароли не совпадают.';
    }

    return errs;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setError(null);

    const errs = validateForm();
    setFieldErrors(errs);
    const firstKey = (Object.keys(errs) as FieldKey[]).find((key) => errs[key]);
    if (firstKey) {
      // Показываем ошибки и прокручиваем к первому проблемному полю: иначе
      // на длинной форме сообщение об ошибке оставалось за пределами экрана.
      requestAnimationFrame(() => {
        const target = firstKey === 'department' && departmentChoice === DEPARTMENT_OTHER
          ? 'departmentOther'
          : firstKey;
        const el = formRef.current?.querySelector<HTMLElement>(`[data-field="${target}"]`);
        el?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        el?.focus({ preventScroll: true });
      });
      return;
    }

    const payload: RegisterPayload = {
      full_name: fullName.trim(),
      position: position.trim(),
      department: effectiveDepartment,
      person_role: personRole,
      academic_degree: academicDegree,
      academic_title: academicTitle,
      email: email.trim(),
      phone: phone.trim(),
      login: login.trim(),
      password,
    };

    setBusy(true);
    try {
      await register(payload);
      navigate('/', { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const errorCount = (Object.keys(fieldErrors) as FieldKey[]).filter((key) => fieldErrors[key]).length;

  return (
    <div style={{ maxWidth: 720, margin: '32px auto', padding: '0 16px' }}>
      <div className="card">
        <h1 style={{ fontSize: 20, marginTop: 0 }}>Регистрация</h1>
        <p className="muted small" style={{ marginTop: -6 }}>
          Для преподавателей и научных сотрудников ИУБиП. После регистрации вы сразу попадёте в личный кабинет.
        </p>

        <form ref={formRef} onSubmit={submit} noValidate>
          <Field
            label="ФИО"
            required
            hint="Укажите фамилию, имя и отчество полностью, как в документах. Пример: Иванов Иван Иванович."
            error={fieldErrors.fullName}
          >
            <input
              type="text"
              value={fullName}
              onChange={(e) => onFullNameChange(e.target.value)}
              autoComplete="name"
              data-field="fullName"
              aria-invalid={fieldErrors.fullName ? true : undefined}
              required
              disabled={busy}
              placeholder="Иванов Иван Иванович"
            />
          </Field>

          <div className="grid grid--2">
            <Field
              label="Должность"
              required
              hint="Ваша должность в вузе. Пример: старший преподаватель, доцент, научный сотрудник."
              error={fieldErrors.position}
            >
              <input
                type="text"
                value={position}
                onChange={(e) => { setPosition(e.target.value); clearFieldError('position'); }}
                autoComplete="organization-title"
                data-field="position"
                aria-invalid={fieldErrors.position ? true : undefined}
                required
                disabled={busy}
                placeholder="Старший преподаватель"
              />
            </Field>

            <Field
              label="Кто вы"
              required
              hint="Выберите свою роль для учёта. Права доступа у всех одинаковые базовые."
            >
              <select
                value={personRole}
                onChange={(e) => setPersonRole(e.target.value as 'teacher' | 'researcher')}
                disabled={busy}
              >
                {ROLE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </Field>
          </div>

          <Field
            label="Подразделение"
            required
            hint="Выберите ваше подразделение из списка. Если его нет — выберите «Другое» и впишите название."
            error={departmentChoice === DEPARTMENT_OTHER ? undefined : fieldErrors.department}
          >
            <select
              value={departmentChoice}
              onChange={(e) => { setDepartmentChoice(e.target.value); clearFieldError('department'); }}
              data-field="departmentChoice"
              aria-invalid={fieldErrors.department ? true : undefined}
              required
              disabled={busy}
            >
              <option value="">— выберите подразделение —</option>
              {DEPARTMENTS.map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
              <option value={DEPARTMENT_OTHER}>Другое (укажите вуз/подразделение)</option>
            </select>
          </Field>

          {departmentChoice === DEPARTMENT_OTHER && (
            <Field
              label="Ваше подразделение (вручную)"
              required
              hint="Напишите полное название подразделения или вуза."
              error={fieldErrors.department}
            >
              <input
                type="text"
                value={departmentOther}
                onChange={(e) => { setDepartmentOther(e.target.value); clearFieldError('department'); }}
                data-field="departmentOther"
                aria-invalid={fieldErrors.department ? true : undefined}
                required
                disabled={busy}
                placeholder="Название подразделения"
              />
            </Field>
          )}

          <div className="grid grid--2">
            <Field
              label="Учёная степень"
              required
              hint="Если степени нет — выберите «Нет»."
            >
              <select
                value={academicDegree}
                onChange={(e) => setAcademicDegree(e.target.value as 'none' | 'candidate' | 'doctor')}
                disabled={busy}
              >
                {DEGREE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </Field>

            <Field
              label="Учёное звание"
              required
              hint="Если звания нет — выберите «Нет»."
            >
              <select
                value={academicTitle}
                onChange={(e) => setAcademicTitle(e.target.value as 'none' | 'docent' | 'professor')}
                disabled={busy}
              >
                {TITLE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </Field>
          </div>

          <div className="grid grid--2">
            <Field
              label="Контактный e-mail"
              required
              hint="Рабочая или личная почта для связи. Пример: ivanov@iubip.ru."
              error={fieldErrors.email}
            >
              <input
                type="email"
                value={email}
                onChange={(e) => { setEmail(e.target.value); clearFieldError('email'); }}
                autoComplete="email"
                data-field="email"
                aria-invalid={fieldErrors.email ? true : undefined}
                required
                disabled={busy}
                placeholder="ivanov@iubip.ru"
              />
            </Field>

            <Field
              label="Телефон"
              required
              hint="Номер телефона для связи. Пример: +7 900 000-00-00."
              error={fieldErrors.phone}
            >
              <input
                type="tel"
                style={{ width: '100%' }}
                value={phone}
                onChange={(e) => { setPhone(e.target.value); clearFieldError('phone'); }}
                autoComplete="tel"
                data-field="phone"
                aria-invalid={fieldErrors.phone ? true : undefined}
                required
                disabled={busy}
                placeholder="+7 900 000-00-00"
              />
            </Field>
          </div>

          <Field
            label="Логин"
            required
            hint="Латиница, цифры, точка, подчёркивание или дефис; 3–40 символов. Логин можно изменить."
            error={fieldErrors.login}
          >
            <input
              type="text"
              value={login}
              onChange={(e) => onLoginChange(e.target.value)}
              autoComplete="username"
              data-field="login"
              aria-invalid={fieldErrors.login ? true : undefined}
              required
              disabled={busy}
              placeholder={loginSuggestion || 'ivanov.ii'}
              minLength={3}
              maxLength={40}
            />
            {!loginTouched && loginSuggestion && (
              <div className="field__hint">Предложен автоматически по ФИО: {loginSuggestion}</div>
            )}
          </Field>

          <div className="grid grid--2">
            <Field
              label="Пароль"
              required
              hint="Не менее 12 символов: строчные и прописные буквы, цифры, спецсимволы."
              error={fieldErrors.password}
            >
              <input
                type="password"
                value={password}
                onChange={(e) => { setPassword(e.target.value); clearFieldError('password'); clearFieldError('password2'); }}
                autoComplete="new-password"
                data-field="password"
                aria-invalid={fieldErrors.password ? true : undefined}
                required
                disabled={busy}
              />
            </Field>

            <Field
              label="Подтверждение пароля"
              required
              hint="Введите тот же пароль ещё раз, чтобы исключить опечатку."
              error={fieldErrors.password2}
            >
              <input
                type="password"
                value={password2}
                onChange={(e) => { setPassword2(e.target.value); clearFieldError('password2'); }}
                autoComplete="new-password"
                data-field="password2"
                aria-invalid={fieldErrors.password2 ? true : undefined}
                required
                disabled={busy}
              />
            </Field>
          </div>
          <div className="pw-checks" aria-live="polite">
            {PASSWORD_RULES.map((rule) => (
              <span key={rule.label} className={rule.ok(password) ? 'pw-check--ok' : undefined}>
                {rule.ok(password) ? '✓' : '•'} {rule.label}
              </span>
            ))}
          </div>

          {errorCount > 0 && !error && (
            <div className="alert alert--error" role="alert" style={{ marginTop: 12 }}>
              Форма пока не отправлена: проверьте выделенные поля ({errorCount}).
            </div>
          )}
          <div ref={errorRef} style={{ marginTop: 12 }}>
            <ErrorAlert error={error} />
          </div>

          <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', marginTop: 8 }}>
            <button className="btn" type="submit" disabled={busy}>
              {busy ? 'Создаём учётную запись…' : 'Зарегистрироваться'}
            </button>
            <Link to="/login">У меня уже есть аккаунт</Link>
          </div>
        </form>
      </div>

      <p className="small muted" style={{ marginTop: 12 }}>
        Учётная запись создаётся сразу. Если профиль с вашими фамилией и инициалами уже есть в системе,
        регистрация привяжет его к вашему входу.
      </p>
    </div>
  );
}
