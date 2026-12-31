import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Loader2, Repeat, Target, TrendingUp, Trash2, XCircle } from 'lucide-react';
import { fetchJson, getApiBase } from '../api';

interface NetWorthPoint {
  date: string;
  cash: number;
  securities: number;
  total: number;
}

interface Budget {
  id: string;
  category_id: string;
  category_name: string;
  icon: string;
  monthly_limit: number;
  spent: number;
  remaining: number;
  pct: number;
  status: 'ok' | 'warning' | 'over';
}

interface BudgetCategory {
  id: string;
  name: string;
  icon: string;
}

interface Subscription {
  key: string;
  name: string;
  cadence: string;
  amount: number;
  monthly_cost: number;
  last_date: string;
  next_date: string;
  category_name: string;
  account_name: string;
  is_new: boolean;
  previous_amount: number | null;
  price_increased: boolean;
}

const euro = (v: number, digits = 2) =>
  `€${v.toLocaleString('de-DE', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
const monthLabel = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleString('en-GB', { month: 'short', year: '2-digit' });

const INK = '#1A1714';
const INK_MUTED = '#6B645A';
const INK_FAINT = '#8A8278';
const RULE = '#E5DFD4';
const SERIES = '#8F7848';
const STATUS = {
  ok: { color: '#3D6B54', label: 'On track', Icon: CheckCircle2 },
  warning: { color: '#9A6A1F', label: '80% used', Icon: AlertTriangle },
  over: { color: '#8C4A3A', label: 'Over budget', Icon: XCircle },
} as const;

// ── Net worth ──────────────────────────────────────────────────────────────

const NetWorthChart: React.FC<{ points: NetWorthPoint[] }> = ({ points }) => {
  const [hover, setHover] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(640);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setW(Math.max(280, Math.round(entry.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const H = 200;
  const pad = { l: 8, r: 8, t: 12, b: 24 };
  const values = points.map((p) => p.total);
  const min = Math.min(...values, 0);
  const max = Math.max(...values, 1);
  const span = max - min || 1;
  const x = (i: number) => pad.l + (points.length === 1 ? (W - pad.l - pad.r) / 2 : (i / (points.length - 1)) * (W - pad.l - pad.r));
  const y = (v: number) => pad.t + (1 - (v - min) / span) * (H - pad.t - pad.b);
  const path = points.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p.total).toFixed(1)}`).join(' ');
  const area = `${path} L${x(points.length - 1).toFixed(1)},${y(min).toFixed(1)} L${x(0).toFixed(1)},${y(min).toFixed(1)} Z`;
  const active = hover == null ? null : points[hover];
  const labelEvery = Math.max(1, Math.ceil(points.length / 6));

  const onMove = (e: React.MouseEvent<SVGRectElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const rel = ((e.clientX - rect.left) / rect.width) * W;
    let best = 0;
    points.forEach((_, i) => {
      if (Math.abs(x(i) - rel) < Math.abs(x(best) - rel)) best = i;
    });
    setHover(best);
  };

  return (
    <div className="relative" ref={box}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="block" role="img" aria-label="Net worth over time">
        {min < 0 && <line x1={pad.l} x2={W - pad.r} y1={y(0)} y2={y(0)} stroke={RULE} strokeWidth={1} />}
        <line x1={pad.l} x2={W - pad.r} y1={H - pad.b} y2={H - pad.b} stroke={RULE} strokeWidth={1} />
        <path d={area} fill={SERIES} opacity={0.1} />
        <path d={path} fill="none" stroke={SERIES} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {points.map((p, i) =>
          i % labelEvery === 0 || i === points.length - 1 ? (
            <text key={p.date} x={x(i)} y={H - 6} fontSize={10} fill={INK_FAINT} textAnchor={i === 0 ? 'start' : i === points.length - 1 ? 'end' : 'middle'}>
              {i === points.length - 1 ? 'Today' : monthLabel(p.date)}
            </text>
          ) : null
        )}
        <circle cx={x(points.length - 1)} cy={y(points[points.length - 1].total)} r={4} fill={SERIES} stroke="#FFFFFF" strokeWidth={2} />
        {active && hover != null && (
          <>
            <line x1={x(hover)} x2={x(hover)} y1={pad.t} y2={H - pad.b} stroke={INK_FAINT} strokeWidth={1} strokeDasharray="3 3" />
            <circle cx={x(hover)} cy={y(active.total)} r={4} fill={SERIES} stroke="#FFFFFF" strokeWidth={2} />
          </>
        )}
        <rect x={0} y={0} width={W} height={H} fill="transparent" onMouseMove={onMove} onMouseLeave={() => setHover(null)} />
      </svg>
      {active && hover != null && (
        <div
          className="absolute top-0 pointer-events-none bg-white border border-[#E5DFD4] px-3 py-2 text-[11px] shadow-sm"
          style={{ left: `${(x(hover) / W) * 100}%`, transform: hover > points.length / 2 ? 'translateX(-105%)' : 'translateX(5%)' }}
        >
          <p className="font-medium" style={{ color: INK }}>
            {hover === points.length - 1 ? 'Today' : new Date(`${active.date}T00:00:00`).toLocaleDateString('de-DE')}
          </p>
          <p style={{ color: INK }}>Total {euro(active.total)}</p>
          <p style={{ color: INK_MUTED }}>Cash {euro(active.cash)}</p>
          <p style={{ color: INK_MUTED }}>Securities {euro(active.securities)}</p>
        </div>
      )}
    </div>
  );
};

const NetWorthCard: React.FC<{ points: NetWorthPoint[] | null }> = ({ points }) => {
  const [showTable, setShowTable] = useState(false);
  if (points == null) return <CardShell title="Net worth" Icon={TrendingUp} loading />;
  const last = points[points.length - 1];
  const first = points[0];
  const change = last && first ? last.total - first.total : 0;
  return (
    <CardShell
      title="Net worth"
      Icon={TrendingUp}
      action={
        points.length > 1 ? (
          <button type="button" className="text-[11px] text-[#8F7848] hover:underline" onClick={() => setShowTable((v) => !v)}>
            {showTable ? 'Chart' : 'Table'}
          </button>
        ) : null
      }
    >
      {!last ? (
        <p className="text-xs text-[#8A8278]">No accounts yet.</p>
      ) : (
        <>
          <div className="flex items-baseline gap-3 mb-1">
            <span className="text-[28px] font-semibold font-heading tracking-tight leading-none text-[#1A1714]">{euro(last.total, 0)}</span>
            {points.length > 1 && (
              <span className={`text-xs ${change < 0 ? 'text-[#8C4A3A]' : 'text-[#3D6B54]'}`}>
                {change >= 0 ? '+' : '−'}
                {euro(Math.abs(change), 0)} since {monthLabel(first.date)}
              </span>
            )}
          </div>
          <p className="text-[11px] text-[#8A8278] mb-3">
            Cash {euro(last.cash, 0)} · Securities {euro(last.securities, 0)} — all active accounts
          </p>
          {showTable ? (
            <table className="w-full text-[11px] tabular-nums">
              <thead>
                <tr className="text-[#8A8278] text-left">
                  <th className="font-medium py-1">Date</th>
                  <th className="font-medium py-1 text-right">Cash</th>
                  <th className="font-medium py-1 text-right">Securities</th>
                  <th className="font-medium py-1 text-right">Total</th>
                </tr>
              </thead>
              <tbody>
                {points.map((p) => (
                  <tr key={p.date} className="border-t border-[#E5DFD4] text-[#1A1714]">
                    <td className="py-1">{new Date(`${p.date}T00:00:00`).toLocaleDateString('de-DE')}</td>
                    <td className="py-1 text-right">{euro(p.cash)}</td>
                    <td className="py-1 text-right">{euro(p.securities)}</td>
                    <td className="py-1 text-right font-medium">{euro(p.total)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : points.length > 1 ? (
            <NetWorthChart points={points} />
          ) : (
            <p className="text-xs text-[#8A8278]">The chart fills in as months of bookings come in.</p>
          )}
          <p className="text-[10px] text-[#8A8278] mt-2">
            Cash is rebuilt from bookings; securities values start with the first depot sync.
          </p>
        </>
      )}
    </CardShell>
  );
};

// ── Budgets ────────────────────────────────────────────────────────────────

const BudgetsCard: React.FC<{
  budgets: Budget[] | null;
  categories: BudgetCategory[];
  onSave: (category: string, limit: number) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
}> = ({ budgets, categories, onSave, onDelete }) => {
  const [category, setCategory] = useState('');
  const [limit, setLimit] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  if (budgets == null) return <CardShell title="Budgets" Icon={Target} loading />;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const value = Number(limit.replace(',', '.'));
    if (!category || !(value > 0)) {
      setError('Pick a category and a monthly limit above 0.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      await onSave(category, value);
      setLimit('');
      setCategory('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the budget.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <CardShell title="Budgets this month" Icon={Target}>
      {budgets.length === 0 && <p className="text-xs text-[#8A8278] mb-3">No budgets yet. Telegram warns at 80% and when a budget is exceeded.</p>}
      <div className="space-y-3 mb-4">
        {budgets.map((b) => {
          const st = STATUS[b.status];
          return (
            <div key={b.id}>
              <div className="flex items-center justify-between text-xs mb-1 gap-2">
                <span className="text-[#1A1714] font-medium truncate">
                  {b.icon} {b.category_name}
                </span>
                <span className="flex items-center gap-2 text-[#6B645A] tabular-nums flex-shrink-0">
                  {euro(b.spent, 0)} / {euro(b.monthly_limit, 0)}
                  <button type="button" title={`Remove ${b.category_name} budget`} onClick={() => void onDelete(b.id)} className="text-[#8A8278] hover:text-[#8C4A3A]">
                    <Trash2 className="w-3 h-3" strokeWidth={1.6} />
                  </button>
                </span>
              </div>
              <div className="h-1.5 bg-[#F3F0EA] rounded-full overflow-hidden" role="progressbar" aria-valuenow={Math.round(b.pct)} aria-valuemin={0} aria-valuemax={100} aria-label={`${b.category_name} budget used`}>
                <div className="h-full rounded-full" style={{ width: `${Math.min(100, b.pct)}%`, background: st.color }} />
              </div>
              <p className="text-[10px] mt-1 flex items-center gap-1" style={{ color: b.status === 'ok' ? INK_FAINT : st.color }}>
                <st.Icon className="w-3 h-3" strokeWidth={1.8} /> {st.label} · {Math.round(b.pct)}% ·{' '}
                {b.remaining >= 0 ? `${euro(b.remaining, 0)} left` : `${euro(-b.remaining, 0)} over`}
              </p>
            </div>
          );
        })}
      </div>
      <form onSubmit={submit} className="flex flex-wrap gap-2 items-center">
        <select value={category} onChange={(e) => setCategory(e.target.value)} className="cream-input text-xs px-2 py-1.5 flex-1 min-w-[140px]">
          <option value="">Category…</option>
          {categories.map((c) => (
            <option key={c.id} value={c.id}>
              {c.icon} {c.name}
            </option>
          ))}
        </select>
        <input
          value={limit}
          onChange={(e) => setLimit(e.target.value)}
          inputMode="decimal"
          placeholder="€ / month"
          className="cream-input text-xs px-2 py-1.5 w-24"
        />
        <button type="submit" disabled={saving} className="gold-button-primary text-xs px-3 py-1.5 disabled:opacity-50">
          {saving ? 'Saving…' : 'Set / change'}
        </button>
      </form>
      {error && <p className="text-[11px] text-[#8C4A3A] mt-2">{error}</p>}
    </CardShell>
  );
};

// ── Subscriptions ──────────────────────────────────────────────────────────

const SubscriptionsCard: React.FC<{ data: { items: Subscription[]; monthly_total: number } | null }> = ({ data }) => {
  if (data == null) return <CardShell title="Recurring payments" Icon={Repeat} loading />;
  return (
    <CardShell title="Recurring payments" Icon={Repeat}>
      {data.items.length === 0 ? (
        <p className="text-xs text-[#8A8278]">Nothing recurring found yet — needs about three months of bookings.</p>
      ) : (
        <>
          <p className="text-xs text-[#6B645A] mb-3">
            About <span className="font-medium text-[#1A1714]">{euro(data.monthly_total)}</span> a month across {data.items.length} payments.
          </p>
          <ul className="divide-y divide-[#E5DFD4]">
            {data.items.map((s) => (
              <li key={`${s.account_name}:${s.key}`} className="py-2 flex items-start justify-between gap-3 text-xs">
                <div className="min-w-0">
                  <p className="text-[#1A1714] font-medium truncate">
                    {s.name}
                    {s.is_new && !s.previous_amount && <span className="ml-2 text-[10px] font-medium px-1.5 py-0.5 border border-[#C4B49A] text-[#8F7848]">New</span>}
                    {s.price_increased && <span className="ml-2 text-[10px] font-medium px-1.5 py-0.5 border border-[#E8D4CE] text-[#8C4A3A]">Price up</span>}
                  </p>
                  <p className="text-[11px] text-[#8A8278]">
                    {s.cadence} · {s.category_name} · next ~{new Date(`${s.next_date}T00:00:00`).toLocaleDateString('de-DE')}
                  </p>
                </div>
                <div className="text-right tabular-nums flex-shrink-0">
                  <p className="text-[#1A1714]">{euro(s.amount)}</p>
                  {s.previous_amount != null && <p className="text-[10px] text-[#8A8278] line-through">{euro(s.previous_amount)}</p>}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </CardShell>
  );
};

// ── Layout ─────────────────────────────────────────────────────────────────

const CardShell: React.FC<{
  title: string;
  Icon: React.ComponentType<{ className?: string; strokeWidth?: number }>;
  loading?: boolean;
  action?: React.ReactNode;
  children?: React.ReactNode;
}> = ({ title, Icon, loading, action, children }) => (
  <div className="cream-panel p-5">
    <div className="flex items-center justify-between mb-4">
      <span className="text-[11px] font-medium text-[#8A8278] tracking-wide uppercase flex items-center gap-1.5">
        <Icon className="w-4 h-4 text-[#8F7848]" strokeWidth={1.6} /> {title}
      </span>
      {action}
    </div>
    {loading ? <Loader2 className="w-4 h-4 animate-spin text-[#8A8278]" /> : children}
  </div>
);

export const InsightsPanel: React.FC<{ refreshKey?: unknown }> = ({ refreshKey }) => {
  const [netWorth, setNetWorth] = useState<NetWorthPoint[] | null>(null);
  const [budgets, setBudgets] = useState<Budget[] | null>(null);
  const [categories, setCategories] = useState<BudgetCategory[]>([]);
  const [subs, setSubs] = useState<{ items: Subscription[]; monthly_total: number } | null>(null);

  const loadBudgets = useCallback(async () => {
    setBudgets(await fetchJson<Budget[]>('/budgets').catch(() => []));
  }, []);

  useEffect(() => {
    void fetchJson<NetWorthPoint[]>('/insights/net-worth?months=12').then(setNetWorth).catch(() => setNetWorth([]));
    void fetchJson<{ items: Subscription[]; monthly_total: number }>('/insights/subscriptions')
      .then(setSubs)
      .catch(() => setSubs({ items: [], monthly_total: 0 }));
    void loadBudgets();
  }, [loadBudgets, refreshKey]);

  useEffect(() => {
    void fetchJson<BudgetCategory[]>('/budgets/categories').then(setCategories).catch(() => setCategories([]));
  }, []);

  return (
    <div className="mb-8 space-y-4">
      <NetWorthCard points={netWorth} />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <BudgetsCard
          budgets={budgets}
          categories={categories}
          onSave={async (category, monthly_limit) => {
            await fetchJson('/budgets', { method: 'PUT', body: JSON.stringify({ category, monthly_limit }) });
            await loadBudgets();
          }}
          onDelete={async (id) => {
            await fetch(`${getApiBase()}/budgets/${id}`, { method: 'DELETE', credentials: 'include' });
            await loadBudgets();
          }}
        />
        <SubscriptionsCard data={subs} />
      </div>
    </div>
  );
};
