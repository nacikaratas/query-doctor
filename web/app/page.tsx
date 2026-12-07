'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  api, ApiError, Candidate, Finding, mb, ms, num, oneLine, Plan, PlanNode, QueryStat, Report, Trial,
} from '../lib/api';

type Order = 'total_time' | 'mean_time' | 'calls';

function PlanTree({ plan, dominant }: { plan: Plan; dominant: number | null }) {
  const timed = plan.analyzed;
  const nodes: PlanNode[] = [];
  const collect = (n: PlanNode) => { nodes.push(n); n.children.forEach(collect); };
  collect(plan.root);
  const self = (n: PlanNode) => timed ? n.exclusive_time ?? 0 : Math.max(n.total_cost - n.children.reduce((a, c) => a + c.total_cost, 0), 0);
  const total = nodes.reduce((a, n) => a + self(n), 0) || 1;

  const render = (n: PlanNode) => {
    const share = (100 * self(n)) / total;
    const colour = share >= 50 ? 'var(--bad)' : share >= 20 ? 'var(--warn)' : 'var(--ok)';
    const bad = n.estimate_ratio !== null && n.estimate_ratio >= 10;
    return (
      <li key={n.node_id}>
        <div className={`node ${n.node_id === dominant ? 'dom' : ''} ${n.uses_hypothetical_index ? 'hypo' : ''}`}>
          <div className="head">
            <span>{n.label}{n.index_name ? <span className="muted"> using {n.index_name}</span> : null}</span>
            <span className="mono">{timed ? ms(self(n)) : `cost ${num(self(n))}`} · {share.toFixed(0)}%</span>
          </div>
          <div className="meta">
            <span>rows {num(n.plan_rows)}{n.rows_total !== null ? ` → ${num(n.rows_total)}` : ''}</span>
            {n.loops > 1 && <span>loops {num(n.loops)}</span>}
            {n.rows_removed_by_filter > 0 && <span className="warn">filtered out {num(n.rows_removed_by_filter * n.loops)}</span>}
            {bad && <span className="bad">estimate off ×{num(n.estimate_ratio ?? 0)} ({n.estimate_error})</span>}
            {n.sort_method && <span className={n.sort_method.startsWith('external') ? 'bad' : ''}>{n.sort_method}</span>}
            {(n.hash_batches ?? 1) > 1 && <span className="bad">hash batches {n.hash_batches}</span>}
          </div>
          {n.filter && <div className="filter">filter: {n.filter}</div>}
          <div className="bar"><i style={{ width: `${Math.max(share, 1)}%`, background: colour }} /></div>
        </div>
        {n.children.length > 0 && <ul>{n.children.map(render)}</ul>}
      </li>
    );
  };
  return <ul className="tree">{render(plan.root)}</ul>;
}

function Findings({ findings }: { findings: Finding[] }) {
  if (findings.length === 0) return <div className="banner">No findings: the plan looks reasonable for this query.</div>;
  return (
    <div>
      {findings.map((f, i) => (
        <div className="finding" key={i}>
          <div className="title"><span className={`pill ${f.severity}`}>{f.severity}</span>{f.title}<span className="muted mono">{f.rule} · node {f.node_id}</span></div>
          <p>{f.message}</p>
          <p className="fix">→ {f.recommendation}</p>
        </div>
      ))}
    </div>
  );
}

function TrialView({ trial }: { trial: Trial }) {
  return (
    <div>
      <div className="row"><span className="ddl">{trial.ddl}</span><span className="muted">hypothetical · ~{mb(trial.size_bytes)}</span></div>
      <div className="trial">
        <div className="stat"><b>{num(trial.cost_before)}</b><span>planner cost before</span></div>
        <div className="stat"><b className={trial.used ? 'ok' : 'warn'}>{trial.cost_after.toFixed(1)}</b><span>planner cost after</span></div>
        <div className="stat"><b className={trial.improvement_pct >= 30 ? 'ok' : 'warn'}>{trial.improvement_pct.toFixed(1)}%</b><span>cheaper</span></div>
        <div className="stat"><b>{trial.used ? 'yes' : 'no'}</b><span>plan uses the index</span></div>
      </div>
      <div className={`banner ${trial.used && trial.improvement_pct >= 30 ? '' : 'note'}`}>{trial.verdict}</div>
      <h2 style={{ marginTop: 12 }}>Plan with the index</h2>
      <PlanTree plan={trial.plan_after} dominant={null} />
    </div>
  );
}

export default function Home() {
  const [order, setOrder] = useState<Order>('total_time');
  const [stats, setStats] = useState<QueryStat[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [sql, setSql] = useState('');
  const [report, setReport] = useState<Report | null>(null);
  const [trial, setTrial] = useState<Trial | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadStats = useCallback(() => {
    api<QueryStat[]>('GET', `/api/queries?limit=12&order=${order}`).then(setStats).catch((e) => setError(String(e.message ?? e)));
  }, [order]);
  useEffect(loadStats, [loadStats]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setError(null);
    try { await fn(); } catch (e) { setError(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e)); } finally { setBusy(false); }
  };

  const pick = (s: QueryStat) => run(async () => {
    setSelected(s.queryid); setSql(s.query); setTrial(null); setReport(null);
    if (!s.analyzable) throw new ApiError(400, 'NOT_ANALYZABLE', 'Only SELECT statements can be analysed.');
    setReport(await api<Report>('POST', '/api/analyze', { sql: s.query, explain: true }));
  });

  const analyze = (executeIt: boolean) => run(async () => {
    setTrial(null);
    setReport(await api<Report>('POST', '/api/analyze', { sql, analyze: executeIt, explain: true }));
  });

  const tryIndex = (c: Candidate) => run(async () => {
    setTrial(await api<Trial>('POST', '/api/try-index', { sql: report?.sql ?? sql, ddl: c.ddl }));
  });

  const maxTotal = Math.max(1, ...stats.map((s) => s.total_time_ms));

  return (
    <main>
      <header>
        <h1>query-doctor</h1>
        <span className="sub">find slow queries · read the plan · test the index before you create it</span>
      </header>
      {error && <div className="banner err">{error}</div>}
      <div className="layout">
        <div>
          <section>
            <h2>Workload (pg_stat_statements)</h2>
            <div className="seg" role="group" aria-label="order">
              {(['total_time', 'mean_time', 'calls'] as Order[]).map((o) => (
                <button key={o} className={o === order ? 'on' : ''} onClick={() => setOrder(o)}>{o.replace('_', ' ')}</button>
              ))}
            </div>
            <table style={{ marginTop: 10 }}>
              <thead><tr><th>query</th><th className="num">calls</th><th className="num">mean</th><th className="num">total</th></tr></thead>
              <tbody>
                {stats.map((s) => (
                  <tr key={s.queryid} className={s.queryid === selected ? 'sel' : ''} onClick={() => pick(s)}>
                    <td><div className="q mono" title={oneLine(s.query)}>{oneLine(s.query)}</div>
                      <div className="bar"><i style={{ width: `${(100 * s.total_time_ms) / maxTotal}%`, background: 'var(--accent)' }} /></div></td>
                    <td className="num">{num(s.calls)}</td>
                    <td className="num">{ms(s.mean_time_ms)}</td>
                    <td className="num">{ms(s.total_time_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section>
            <h2>Query</h2>
            <textarea value={sql} onChange={(e) => setSql(e.target.value)} aria-label="sql" spellCheck={false}
              placeholder="Paste a SELECT. Replace $1 placeholders with real values to get EXPLAIN ANALYZE timings." />
            <div className="row">
              <button className="act" disabled={busy || !sql.trim()} onClick={() => analyze(true)}>EXPLAIN ANALYZE</button>
              <button className="act sec" disabled={busy || !sql.trim()} onClick={() => analyze(false)}>Estimate only</button>
              <span className="muted">read-only transaction · statement timeout · rolled back</span>
            </div>
          </section>
        </div>

        <div>
          {!report && <section><div className="muted">Pick a statement on the left or paste a query.</div></section>}
          {report && (
            <>
              <section>
                <h2>
                  Plan · {report.mode === 'analyze' ? `executed in ${ms(report.plan.execution_time ?? 0)}` : report.mode === 'generic' ? 'generic plan (not executed)' : 'estimate only'}
                </h2>
                {report.notes.map((n, i) => <div className="banner note" key={i}>{n}</div>)}
                <PlanTree plan={report.plan} dominant={report.dominant_node_id} />
              </section>
              <section>
                <h2>Findings</h2>
                <Findings findings={report.findings} />
              </section>
              {report.candidates.length > 0 && (
                <section>
                  <h2>Index candidates</h2>
                  {report.candidates.map((c) => (
                    <div className="row" key={c.ddl}>
                      <span className="ddl">{c.ddl}</span>
                      <button className="act sec" disabled={busy} onClick={() => tryIndex(c)}>Try with hypopg</button>
                    </div>
                  ))}
                  {trial && <div style={{ marginTop: 14 }}><TrialView trial={trial} /></div>}
                </section>
              )}
              {report.explanation && (
                <section>
                  <h2>Explanation · {report.explanation.source}</h2>
                  <div className="explain">{report.explanation.text}</div>
                </section>
              )}
            </>
          )}
        </div>
      </div>
    </main>
  );
}
