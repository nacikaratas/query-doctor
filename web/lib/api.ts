export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export interface PlanNode {
  node_id: number; node_type: string; label: string; relation: string | null; index_name: string | null;
  filter: string | null; index_cond: string | null; total_cost: number; plan_rows: number;
  rows_total: number | null; loops: number; exclusive_time: number | null; total_time: number | null;
  rows_removed_by_filter: number; estimate_ratio: number | null; estimate_error: string | null;
  sort_method: string | null; hash_batches: number | null; uses_hypothetical_index: boolean; children: PlanNode[];
}
export interface Plan { root: PlanNode; planning_time: number | null; execution_time: number | null; analyzed: boolean; total_cost: number }
export interface Finding { rule: string; severity: 'info' | 'warning' | 'critical'; node_id: number; title: string; message: string; recommendation: string; details: Record<string, unknown> }
export interface Candidate { table: string; columns: string[]; ddl: string; reason: string; node_id: number }
export interface Report {
  sql: string; mode: 'analyze' | 'estimate' | 'generic'; plan: Plan; findings: Finding[]; candidates: Candidate[];
  explanation: { text: string; source: string } | null; notes: string[]; dominant_node_id: number | null;
}
export interface QueryStat { queryid: string; query: string; calls: number; total_time_ms: number; mean_time_ms: number; max_time_ms: number; rows: number; cache_hit_ratio: number | null; analyzable: boolean }
export interface Trial { ddl: string; cost_before: number; cost_after: number; improvement_pct: number; size_bytes: number; used: boolean; verdict: string; plan_before: Plan; plan_after: Plan }

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message); }
}

export async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  });
  const text = await res.text();
  const json = text ? JSON.parse(text) : undefined;
  if (!res.ok) throw new ApiError(res.status, json?.error?.code ?? 'ERROR', json?.error?.message ?? res.statusText);
  return json as T;
}

export const ms = (v: number): string => (v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v.toFixed(v < 10 ? 2 : 1)} ms`);
export const num = (v: number): string => Math.round(v).toLocaleString('en');
export const oneLine = (s: string): string => s.replace(/\s+/g, ' ').trim();
export const mb = (bytes: number): string => `${(bytes / 1024 / 1024).toFixed(1)} MB`;
