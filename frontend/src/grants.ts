export type GrantStatus = 'draft' | 'open' | 'closed' | 'archived';

export interface Grant {
  id: string;
  funder: string;
  title: string;
  short_description: string | null;
  url: string | null;
  status: GrantStatus;
  starts_at: string | null;
  deadline_at: string;
  funding_min: number | null;
  funding_max: number | null;
  currency: string;
  eligibility: string | null;
  required_documents: string | null;
  requirements: string | null;
  keywords: string[];
  contact: string | null;
  source_verified_at: string | null;
  created_at: string;
  updated_at: string;
  is_bookmarked: boolean;
  days_left: number | null;
  match_score?: number;
  matched_terms?: string[];
}

export interface GrantsResponse {
  items: Grant[];
  total: number;
  limit: number;
  offset: number;
  funders: string[];
  project: { id: string; code: string; title: string } | null;
}

export const GRANT_STATUS_TITLES: Record<GrantStatus, string> = {
  draft: 'Черновик',
  open: 'Открыт',
  closed: 'Закрыт',
  archived: 'Архив',
};

export const GRANT_STATUS_TONES: Record<GrantStatus, string> = {
  draft: 'neutral',
  open: 'green',
  closed: 'red',
  archived: 'neutral',
};

export function formatFunding(grant: Grant): string {
  if (grant.funding_min == null && grant.funding_max == null) return 'не указано';
  const number = new Intl.NumberFormat('ru-RU');
  const currency = grant.currency === 'RUB' ? '₽' : grant.currency;
  if (grant.funding_min != null && grant.funding_max != null && grant.funding_min !== grant.funding_max) {
    return `${number.format(grant.funding_min)}–${number.format(grant.funding_max)} ${currency}`;
  }
  return `${number.format(grant.funding_min ?? grant.funding_max ?? 0)} ${currency}`;
}

export function deadlineLabel(days: number | null): string {
  if (days == null) return 'срок не указан';
  if (days < 0) return `закрыт ${Math.abs(days)} дн. назад`;
  if (days === 0) return 'закрывается сегодня';
  if (days === 1) return 'остался 1 день';
  return `осталось ${days} дн.`;
}
