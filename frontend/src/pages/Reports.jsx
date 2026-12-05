// src/pages/Reports.jsx
import {
  AreaChart, Area, LineChart, Line, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer
} from 'recharts';
import { useEffect, useState } from 'react';
import { TrendingDown, Leaf, Award } from 'lucide-react';
import { api } from '../api';
import './Reports.css';

function ChartTooltip({ active, payload, label, labelFormatter, valueFormatter }) {
  if (!active || !payload?.length) return null;
  return (
    <div style={{
      background: 'rgba(255,255,255,0.97)',
      border: '1px solid rgba(0,0,0,0.10)',
      borderRadius: 10,
      padding: '10px 14px',
      backdropFilter: 'blur(12px)',
      boxShadow: '0 4px 16px rgba(0,0,0,0.10)',
    }}>
      <p style={{ fontSize: 11, color: '#4a5568', marginBottom: 6 }}>
        {labelFormatter ? labelFormatter(label) : label}
      </p>
      {payload.map((p, i) => (
        <p key={i} style={{ fontSize: 12, fontWeight: 600, color: p.color, marginBottom: 2 }}>
          {p.name}: <span style={{ fontFamily: 'monospace' }}>
            {valueFormatter ? valueFormatter(p.value) : p.value}
          </span>
        </p>
      ))}
    </div>
  );
}

const COLORS = ['#00a651', '#1565c0', '#e65100', '#6a1b9a', '#0097a7'];
const MODE_LABELS = {
  Cost: 'Cost priority',
  Balanced: 'Balanced',
  Carbon: 'Carbon priority',
};
const MODE_COLORS = {
  Cost: 'var(--blue)',
  Balanced: 'var(--purple)',
  Carbon: 'var(--green)',
};
const formatSpotAxisTime = (timestamp) => new Date(timestamp).toLocaleTimeString([], {
  hour: '2-digit',
  minute: '2-digit',
});
const formatSpotTooltipTime = (timestamp) => new Date(timestamp).toLocaleString([], {
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
});

export default function Reports() {
  const [report, setReport] = useState(null);
  const [dashboard, setDashboard] = useState(null);
  const [carbonTrend, setCarbonTrend] = useState([]);
  const [spotPriceHistory, setSpotPriceHistory] = useState([]);
  const [spotInstanceTypes, setSpotInstanceTypes] = useState([]);
  const [spotInstanceType, setSpotInstanceType] = useState('');
  const [spotLoading, setSpotLoading] = useState(true);
  const [spotError, setSpotError] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    Promise.all([
      api.reports(6),
      api.dashboard(),
      api.carbonTrend(),
    ])
      .then(([reportData, dashboardData, carbonData]) => {
        setReport(reportData);
        setDashboard(dashboardData);
        setCarbonTrend(carbonData);
      })
      .catch((requestError) => setError(requestError.message));
  }, []);

  useEffect(() => {
    let active = true;
    api.spotPriceInstanceTypes()
      .then((types) => {
        if (!active) return;
        setSpotInstanceTypes(types);
        setSpotInstanceType((current) => (
          current && types.includes(current)
            ? current
            : types.includes('g5.xlarge') ? 'g5.xlarge' : types[0] || ''
        ));
        if (types.length === 0) setSpotLoading(false);
      })
      .catch((requestError) => {
        if (!active) return;
        setSpotError(requestError.message);
        setSpotLoading(false);
      });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!spotInstanceType) return undefined;
    let active = true;
    api.spotPriceHistory(spotInstanceType)
      .then((history) => {
        if (active) setSpotPriceHistory(history);
      })
      .catch((requestError) => {
        if (active) setSpotError(requestError.message);
      })
      .finally(() => {
        if (active) setSpotLoading(false);
      });
    return () => { active = false; };
  }, [spotInstanceType]);

  if (error) return <main className="reports-page"><div className="empty-state">{error}</div></main>;
  if (!report || !dashboard) return <main className="reports-page"><div className="empty-state">Loading reports…</div></main>;
  const totalSaved = report.saved;
  const avgSavePct = report.saved_pct ?? 0;
  const costOverTime = report.rows.map((row) => ({
    month: row.label, onDemand: row.on_demand, withGC: row.actual,
  }));
  const carbonRegions = Array.from(new Set(
    carbonTrend.flatMap((row) => Object.keys(row).filter((key) => key !== 'time'))
  )).sort();
  const spotRegions = Array.from(new Set(
    spotPriceHistory.flatMap((row) => Object.keys(row).filter((key) => key !== 'time'))
  )).sort();
  const spotChartData = spotPriceHistory
    .map((row) => ({ ...row, timestamp: Date.parse(row.time) }))
    .filter((row) => Number.isFinite(row.timestamp));
  const modeBreakdown = report.mode_breakdown || [];
  const modeTotal = modeBreakdown.reduce((total, row) => total + row.count, 0);
  const hasCostData = costOverTime.some((row) => row.onDemand || row.withGC);

  return (
    <main className="reports-page" id="reports-page">
      <h1 className="page-title">Reports & Analytics</h1>

      {/* Summary row */}
      <div className="report-summary-grid">
        <div className="report-summary-card glass fade-in">
          <div style={{ display:'flex', gap:12, alignItems:'center' }}>
            <div className="report-icon" style={{ background: 'rgba(0,230,118,0.15)' }}>
              <TrendingDown size={18} color="var(--green)" />
            </div>
            <div>
              <p style={{ fontSize:11, color:'var(--text-muted)', textTransform:'uppercase', letterSpacing:'0.07em', fontWeight:600 }}>
                6-month savings
              </p>
              <p style={{ fontSize:26, fontWeight:800, letterSpacing:'-0.02em' }}>
                ${totalSaved.toLocaleString()}
              </p>
              <p style={{ fontSize:12, color:'var(--green)', marginTop:2 }}>~{avgSavePct}% avg vs on-demand</p>
            </div>
          </div>
        </div>

        <div className="report-summary-card glass fade-in">
          <div style={{ display:'flex', gap:12, alignItems:'center' }}>
            <div className="report-icon" style={{ background: 'rgba(0,188,212,0.15)' }}>
              <Leaf size={18} color="var(--teal)" />
            </div>
            <div>
              <p style={{ fontSize:11, color:'var(--text-muted)', textTransform:'uppercase', letterSpacing:'0.07em', fontWeight:600 }}>
                Carbon avoided (6 mo)
              </p>
              <p style={{ fontSize:26, fontWeight:800, letterSpacing:'-0.02em' }}>{dashboard.carbon_avoided_kg} kg</p>
              <p style={{ fontSize:12, color:'var(--teal)', marginTop:2 }}>CO₂ equivalent</p>
            </div>
          </div>
        </div>

        <div className="report-summary-card glass fade-in">
          <div style={{ display:'flex', gap:12, alignItems:'center' }}>
            <div className="report-icon" style={{ background: 'rgba(255,171,64,0.15)' }}>
              <Award size={18} color="var(--amber)" />
            </div>
            <div>
              <p style={{ fontSize:11, color:'var(--text-muted)', textTransform:'uppercase', letterSpacing:'0.07em', fontWeight:600 }}>
                Jobs scheduled optimally
              </p>
              <p style={{ fontSize:26, fontWeight:800, letterSpacing:'-0.02em' }}>{dashboard.deadlines_met}</p>
              <p style={{ fontSize:12, color:'var(--amber)', marginTop:2 }}>{dashboard.deadlines_met_pct ?? 0}% deadline compliance</p>
            </div>
          </div>
        </div>
      </div>

      {/* Charts */}
      <div className="reports-charts-grid">
        {/* Cost area chart */}
        <div className="chart-card glass fade-in">
          <h2 className="chart-title">Cost savings over time</h2>
          {hasCostData ? (
          <ResponsiveContainer width="100%" height={240}>
            <AreaChart data={costOverTime}>
              <defs>
                <linearGradient id="gcGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%"  stopColor="#448aff" stopOpacity={0.3} />
                  <stop offset="95%" stopColor="#448aff" stopOpacity={0.02} />
                </linearGradient>
                <linearGradient id="odGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%"  stopColor="#4a5568" stopOpacity={0.3} />
                  <stop offset="95%" stopColor="#4a5568" stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.05)" />
              <XAxis dataKey="month" tick={{ fill:'#8b98a9', fontSize:12 }} axisLine={false} tickLine={false} />
              <YAxis tick={{ fill:'#8b98a9', fontSize:11 }} axisLine={false} tickLine={false}
                     tickFormatter={v => `$${v}`} />
              <Tooltip content={<ChartTooltip />} />
              <Area type="monotone" dataKey="onDemand" name="On-demand" stroke="#4a5568"
                    strokeWidth={2} fill="url(#odGrad)" dot={{ r: 3 }} />
              <Area type="monotone" dataKey="withGC" name="With GreenCloud" stroke="#448aff"
                    strokeWidth={2} fill="url(#gcGrad)" dot={{ r: 3 }} />
            </AreaChart>
          </ResponsiveContainer>
          ) : (
            <div className="empty-state chart-empty">No completed workload cost data in the last six months yet.</div>
          )}
        </div>

        {/* Carbon trend */}
        <div className="chart-card glass fade-in">
          <h2 className="chart-title">Carbon intensity trend — last 30 days (gCO₂/kWh)</h2>
          {carbonTrend.length > 0 && carbonRegions.length > 0 ? (
            <ResponsiveContainer width="100%" height={240}>
              <LineChart data={carbonTrend}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.05)" />
                <XAxis dataKey="time" tick={{ fill:'#8b98a9', fontSize:12 }} axisLine={false} tickLine={false} />
                <YAxis tick={{ fill:'#8b98a9', fontSize:11 }} axisLine={false} tickLine={false} />
                <Tooltip content={<ChartTooltip />} />
                {carbonRegions.slice(0, COLORS.length).map((region, i) => (
                  <Line key={region} type="monotone" dataKey={region} stroke={COLORS[i]} strokeWidth={2} dot />
                ))}
              </LineChart>
            </ResponsiveContainer>
          ) : (
            <div className="empty-state chart-empty">No carbon history available. Configure the carbon data source and run the carbon collector.</div>
          )}
          <div style={{ display:'flex', gap:16, flexWrap:'wrap', marginTop:12 }}>
            {carbonRegions.slice(0, COLORS.length).map((region, i) => (
              <span key={region} style={{ fontSize:11, color:'var(--text-secondary)', display:'flex', alignItems:'center', gap:5 }}>
                <span style={{ width:16, height:2, borderRadius:1, background:COLORS[i], display:'inline-block' }}/>
                {region}
              </span>
            ))}
          </div>
        </div>

        {/* Spot price history */}
        <div className="chart-card glass fade-in">
          <div className="spot-history-header">
            <h2 className="chart-title">Spot price history — last 24 hours ($/hr)</h2>
            <label className="spot-instance-control">
              <span>Instance type</span>
              <select
                className="spot-instance-select"
                value={spotInstanceType}
                onChange={(event) => {
                  setSpotLoading(true);
                  setSpotError('');
                  setSpotPriceHistory([]);
                  setSpotInstanceType(event.target.value);
                }}
                disabled={spotLoading || spotInstanceTypes.length === 0}
              >
                {spotInstanceTypes.map((instanceType) => (
                  <option key={instanceType} value={instanceType}>{instanceType}</option>
                ))}
              </select>
            </label>
          </div>
          {!spotError && spotLoading ? (
            <div className="empty-state chart-empty">Loading spot price history…</div>
          ) : spotError ? (
            <div className="empty-state chart-empty">{spotError}</div>
          ) : spotChartData.length > 0 && spotRegions.length > 0 ? (
            <ResponsiveContainer width="100%" height={240}>
              <LineChart data={spotChartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.05)" />
                <XAxis
                  dataKey="timestamp"
                  type="number"
                  scale="time"
                  domain={['dataMin', 'dataMax']}
                  tickFormatter={formatSpotAxisTime}
                  tick={{ fill:'#8b98a9', fontSize:12 }}
                  axisLine={false}
                  tickLine={false}
                  minTickGap={24}
                />
                <YAxis tick={{ fill:'#8b98a9', fontSize:11 }} axisLine={false} tickLine={false}
                       tickFormatter={v => `$${Number(v).toFixed(2)}`} />
                <Tooltip content={<ChartTooltip
                  labelFormatter={formatSpotTooltipTime}
                  valueFormatter={(value) => `$${Number(value).toFixed(4)}/hr`}
                />} />
                {spotRegions.slice(0, COLORS.length).map((region, i) => (
                  <Line
                    key={region}
                    type="stepAfter"
                    dataKey={region}
                    name={region}
                    stroke={COLORS[i]}
                    strokeWidth={2}
                    dot={spotChartData.length === 1}
                    connectNulls
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          ) : (
            <div className="empty-state chart-empty">
              {spotInstanceTypes.length === 0
                ? 'No spot price history was collected in the last 24 hours.'
                : `No recent history is available for ${spotInstanceType}.`}
            </div>
          )}
          <div style={{ display:'flex', gap:16, flexWrap:'wrap', marginTop:12 }}>
            {spotRegions.slice(0, COLORS.length).map((region, i) => (
              <span key={region} style={{ fontSize:11, color:'var(--text-secondary)', display:'flex', alignItems:'center', gap:5 }}>
                <span style={{ width:16, height:2, borderRadius:1, background:COLORS[i], display:'inline-block' }}/>
                {region}
              </span>
            ))}
          </div>
        </div>

        {/* Mode breakdown */}
        <div className="chart-card glass fade-in mode-breakdown">
          <h2 className="chart-title">Optimization mode usage</h2>
          {modeTotal > 0 ? (
            <div className="mode-bars">
            {modeBreakdown.map(({ mode, count }) => (
              <div key={mode} className="mode-bar-row">
                <div style={{ display:'flex', justifyContent:'space-between', marginBottom:6 }}>
                  <span style={{ fontSize:13, fontWeight:500, color:'var(--text-secondary)' }}>{MODE_LABELS[mode] || mode}</span>
                  <span style={{ fontSize:12, fontWeight:700, fontFamily:'monospace', color:MODE_COLORS[mode] || 'var(--text-primary)' }}>
                    {Math.round(count / modeTotal * 100)}% <span style={{ color:'var(--text-muted)', fontWeight:400 }}>({count} jobs)</span>
                  </span>
                </div>
                <div className="progress-track">
                  <div className="progress-fill" style={{
                    width:`${count / modeTotal * 100}%`,
                    background: MODE_COLORS[mode] || 'var(--text-primary)',
                  }} />
                </div>
              </div>
            ))}
            </div>
          ) : (
            <div className="empty-state chart-empty">No workloads recorded in the last six months yet.</div>
          )}
        </div>
      </div>
    </main>
  );
}
