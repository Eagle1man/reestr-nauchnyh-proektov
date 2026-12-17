import { FormEvent, useMemo, useState } from 'react';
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
  if (!/[a-zа-я]/.test(password)) return 'Добавьте строчную букву.';
  if (!/[A-ZА-ЯЁ]/.test(password)) return 'Добавьте прописную букву.';
  if (!/\d/.test(password)) return 'Добавьте цифру.';
  if (!/[^A-Za-zА-Яа-яЁё0-9\s]/.test(password)) return 'Добавьте спецсимвол (например !, ?, #, _).';
  return null;
}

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
  const [busy, setBusy] = useState(false);

  const loginSuggestion = useMemo(() => suggestLogin(fullName), [fullName]);

  if (user) return <Navigate to="/" replace />;

  const effectiveDepartment = departmentChoice === DEPARTMENT_OTHER
    ? departmentOther.trim()
    : departmentChoice.trim();

  function onFullNameChange(value: string) {
    setFullName(value);
    if (!loginTouched) {
      setLogin(suggestLogin(value));
    }
  }

  function onLoginChange(value: string) {
    setLoginTouched(true);
    setLogin(value);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);

    const trimmedName = fullName.trim();
    const trimmedPosition = position.trim();
    const trimmedEmail = email.trim();
    const trimmedPhone = phone.trim();
    const trimmedLogin = login.trim();

    if (!trimmedName) {
      setError(new Error('Укажите ФИО полностью.'));
      return;
    }
    if (!trimmedPosition) {
      setError(new Error('Укажите должность.'));
      return;
    }
    if (!effectiveDepartment) {
      setError(new Error('Выберите подразделение или укажите его вручную.'));
      return;
    }
    if (!trimmedEmail) {
      setError(new Error('Укажите контактный e-mail.'));
      return;
    }
    if (!trimmedPhone) {
      setError(new Error('Укажите телефон.'));
      return;
    }
    if (!loginLooksValid(trimmedLogin)) {
      setError(new Error('Логин должен быть длиной 3–40 символов и содержать только латиницу, цифры, точку, подчёркивание или дефис.'));
      return;
    }
    const passwordProblem = validatePassword(password);
    if (passwordProblem) {
      setError(new Error(passwordProblem));
      return;
    }
    if (password !== password2) {
      setError(new Error('Пароль и подтверждение пароля не совпадают.'));
      return;
    }

    const payload: RegisterPayload = {
      full_name: trimmedName,
      position: trimmedPosition,
      department: effectiveDepartment,
      person_role: personRole,
      academic_degree: academicDegree,
      academic_title: academicTitle,
      email: trimmedEmail,
      phone: trimmedPhone,
      login: trimmedLogin,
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

  return (
    <div style={{ maxWidth: 720, margin: '32px auto', padding: '0 16px' }}>
      <div className="card">
        <h1 style={{ fontSize: 20, marginTop: 0 }}>Регистрация</h1>
        <p className="muted small" style={{ marginTop: -6 }}>
          Для преподавателей и научных сотрудников ИУБиП. После регистрации вы сразу попадёте в личный кабинет.
        </p>

        <ErrorAlert error={error} />

        <form onSubmit={submit} noValidate>
          <Field
            label="ФИО"
            required
            hint="Укажите фамилию, имя и отчество полностью, как в документах. Пример: Иванов Иван Иванович."
          >
            <input
              type="text"
              value={fullName}
              onChange={(e) => onFullNameChange(e.target.value)}
              autoComplete="name"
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
            >
              <input
                type="text"
                value={position}
                onChange={(e) => setPosition(e.target.value)}
                autoComplete="organization-title"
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
          >
            <select
              value={departmentChoice}
              onChange={(e) => setDepartmentChoice(e.target.value)}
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
            >
              <input
                type="text"
                value={departmentOther}
                onChange={(e) => setDepartmentOther(e.target.value)}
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
            >
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="email"
                required
                disabled={busy}
                placeholder="ivanov@iubip.ru"
              />
            </Field>

            <Field
              label="Телефон"
              required
              hint="Номер телефона для связи. Пример: +7 900 000-00-00."
            >
              <input
                type="tel"
                style={{ width: '100%' }}
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                autoComplete="tel"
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
          >
            <input
              type="text"
              value={login}
              onChange={(e) => onLoginChange(e.target.value)}
              autoComplete="username"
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
            >
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="new-password"
                required
                disabled={busy}
              />
            </Field>

            <Field
              label="Подтверждение пароля"
              required
              hint="Введите тот же пароль ещё раз, чтобы исключить опечатку."
            >
              <input
                type="password"
                value={password2}
                onChange={(e) => setPassword2(e.target.value)}
                autoComplete="new-password"
                required
                disabled={busy}
              />
            </Field>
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
