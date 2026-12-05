// src/pages/Dashboard.jsx
import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  BarChart, Bar, CartesianGrid, Legend, Line, LineChart, XAxis, YAxis, Tooltip, ResponsiveContainer
} from 'recharts';
import {
  DollarSign, Leaf, CheckCircle, CheckCircle2, XCircle, Zap,
  Download, ChevronRight, ArrowUpRight, ArrowDownRight, TrendingUp
} from 'lucide-react';
import { api, getStoredUser } from '../api';
import './Dashboard.css';

/* ─── Status helpers ─────────────────────────────────────── */
const STATUS_MAP = {
  running:   { dot: 'running',  label: 'Running',             badge: 'badge-green' },
  awaiting:  { dot: 'awaiting', label: 'Awaiting',            badge: 'badge-amber' },
  awaiting_approval: { dot: 'awaiting', label: 'Awaiting approval', badge: 'badge-amber' },
  pending_approval: { dot: 'awaiting', label: 'Pending approval', badge: 'badge-amber' },
  approved: { dot: 'done', label: 'Approved', badge: 'badge-blue' },
  rejected: { dot: 'error', label: 'Rejected', badge: 'badge-amber' },
  completed: { dot: 'done',     label: 'Completed',           badge: 'badge-blue' },
  recovered: { dot: 'error',    label: 'Recovered',           badge: 'badge-amber' },
};
const WORKLOAD_MODES = [
  { mode: 'Cost', label: 'Cost priority', color: 'var(--blue)' },
  { mode: 'Balanced', label: 'Balanced', color: 'var(--purple)' },
  { mode: 'Carbon', label: 'Carbon priority', color: 'var(--green)' },
];

/* ─── Carbon bar color ─── */
function carbonColor(pct) {
  if (pct <= 20) return '#54C96A';
  if (pct <= 50) return '#36B779';
  if (pct <= 70) return '#E6921A';
  return '#D9897D';
}

/* ─── Custom Chart Tooltip ─── */
function ChartTooltip({ active, payload, label }) {
  if (!active || !payload?.length) return null;
  return (
    <div style={{
      background: '#1a1a1a',
      border: 'none',
      borderRadius: 10,
      padding: '8px 13px',
      boxShadow: '0 4px 20px rgba(0,0,0,0.2)',
    }}>
      <p style={{ fontSize: 11, color: 'rgba(255,255,255,0.55)', marginBottom: 5 }}>{label}</p>
      {payload.map((p, i) => (
        <p key={i} style={{ fontSize: 12.5, fontWeight: 600, color: p.color }}>
          {p.name}: <span style={{ fontFamily: 'JetBrains Mono' }}>${p.value.toLocaleString()}</span>
        </p>
      ))}
    </div>
  );
}

/* ─── Stat Card ─── */
function StatCard({ icon: Icon, label, value, change, changeLabel, direction = 'up' }) {
  return (
    <div className="stat-card fade-in">
      <div className="stat-card-top">
        <span className="stat-label">{label}</span>
        <div className="stat-icon">
          <Icon size={15} strokeWidth={1.8} />
        </div>
      </div>
      <p className="stat-value">{value}</p>
      {change && (
        <span className={`stat-change ${direction}`}>
          {direction === 'up'
            ? <ArrowUpRight size={11} />
            : <ArrowDownRight size={11} />}
          {change} {changeLabel}
        </span>
      )}
    </div>
  );
}

/* ─── Main Component ─── */
export default function Dashboard() {
  const navigate = useNavigate();
  const location = useLocation();
  const currentUser = getStoredUser();
  const [data, setData] = useState(null);
  const [workloads, setWorkloads] = useState([]);
  const [selectedId, setSelectedId] = useState('');
  const [candidateIndex, setCandidateIndex] = useState(0);
  const [selectionResult, setSelectionResult] = useState(null);
  const [search, setSearch] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [decisionError, setDecisionError] = useState('');
  const [rejectionReason, setRejectionReason] = useState('');
  const [isDeciding, setIsDeciding] = useState(false);

  useEffect(() => {
    let active = true;
    Promise.all([api.dashboard(), api.workloads()])
      .then(([dashboardData, workloadRows]) => {
        if (!active) return;
        setData(dashboardData);
        setWorkloads(workloadRows);
        const submittedId = location.state?.submittedWorkloadId;
        setSelectedId((previous) => (
          String(submittedId || workloadRows.find((row) => String(row.id) === String(previous))?.id || workloadRows[0]?.id || '')
        ));
        setNotice(location.state?.notification || '');
      })
      .catch((requestError) => {
        if (active) setError(requestError.message);
      });
    return () => { active = false; };
  }, [location.key, location.state]);

  useEffect(() => {
    if (!selectedId) return undefined;
    let active = true;
    Promise.all([api.workload(selectedId), api.workloadComparison(selectedId)])
      .then(([workload, result]) => {
        if (!active) return;
        setSelectionResult({ id: String(selectedId), workload, comparison: result });
      })
      .catch((requestError) => {
        if (active) setSelectionResult({ id: String(selectedId), error: requestError.message });
      });
    return () => { active = false; };
  }, [selectedId]);

  const refreshDashboard = async (keepSelectedId = selectedId) => {
    const [dashboardData, workloadRows] = await Promise.all([api.dashboard(), api.workloads()]);
    setData(dashboardData);
    setWorkloads(workloadRows);
    setSelectedId(String(workloadRows.some((row) => String(row.id) === String(keepSelectedId))
      ? keepSelectedId
      : workloadRows[0]?.id || ''));
  };

  const decideWorkload = async (decision) => {
    if (!selectedWorkload || isDeciding) return;
    setIsDeciding(true);
    setDecisionError('');
    try {
      const updated = decision === 'approve'
        ? await api.approve(selectedWorkload.id, candidateIndex)
        : await api.reject(selectedWorkload.id, rejectionReason);
      setSelectionResult((previous) => ({
        ...previous,
        id: String(updated.id),
        workload: updated,
      }));
      setRejectionReason('');
      setNotice(`Workload ${decision === 'approve' ? 'approved' : 'rejected'}.`);
      await refreshDashboard(selectedWorkload.id);
    } catch (requestError) {
      setDecisionError(requestError.message);
    } finally {
      setIsDeciding(false);
    }
  };

  if (error) return <main className="dashboard"><div className="empty-state">{error}</div></main>;
  if (!data) return <main className="dashboard"><div className="empty-state">Loading dashboard…</div></main>;
  const costSaved = data.cost_saved;
  const costSavedPct = data.cost_saved_pct;
  const carbonAvoided = data.carbon_avoided_kg;
  const carbonAvoidedPct = data.carbon_avoided_pct;
  const deadlineCompliance = data.deadlines_met_pct ?? 0;
  const complianceOf = `${data.deadlines_met} of ${data.deadlines_total} jobs`;
  const activeWorkloads = data.active_workloads;
  const awaitingApproval = data.awaiting_approval;
  const costOverTime = data.months.map((row) => ({ month: row.label, onDemand: row.on_demand, withGC: row.actual }));
  const hasCostData = costOverTime.some((row) => row.onDemand || row.withGC);
  const recentWorkloads = data.recent.map((row) => ({
    ...row, estCost: row.est_cost || 0, actCost: row.actual_cost,
  }));
  const maxCarbon = Math.max(...data.carbon_now.map((row) => row.g_per_kwh), 1);
  const carbonIntensity = data.carbon_now.map((row) => ({
    region: row.region, value: row.g_per_kwh, pct: Math.round(row.g_per_kwh / maxCarbon * 100),
  }));
  const modeCounts = new Map((data.mode_breakdown || []).map(({ mode, count }) => [mode, count]));
  const workloadModes = WORKLOAD_MODES.map((item) => ({
    ...item,
    count: modeCounts.get(item.mode) || 0,
  }));
  const totalModeCount = workloadModes.reduce((total, item) => total + item.count, 0);
  const filteredWorkloads = workloads.filter((row) => (
    row.name.toLowerCase().includes(search.trim().toLowerCase())
  ));
  const selectionIsCurrent = selectionResult?.id === String(selectedId);
  const selectedWorkload = selectionIsCurrent ? selectionResult.workload : null;
  const comparison = selectionIsCurrent ? selectionResult.comparison : null;
  const comparisonError = selectionIsCurrent ? selectionResult.error : '';
  const comparisonRows = comparison?.available
    ? [
        { strategy: 'AWS On-Demand', cost: comparison.on_demand?.estimated_cost, carbon: comparison.on_demand?.estimated_carbon_kg },
        { strategy: 'GreenCloud AI', cost: comparison.recommended?.estimated_cost, carbon: comparison.recommended?.estimated_carbon_kg },
      ]
    : [];
  const historicalPrices = (comparison?.history || []).filter((row) => (
    row.on_demand_hourly_usd != null || row.spot_hourly_usd != null
  )).map((row) => ({
    ...row,
    time: new Date(row.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
  }));
  const isPendingApproval = ['PENDING_APPROVAL', 'Awaiting approval'].includes(selectedWorkload?.status);
  const approvalCandidates = selectedWorkload?.plan?.best
    ? [selectedWorkload.plan.best, ...(selectedWorkload.plan.alternatives || [])]
    : [];
  const selectedApprovalCandidate = approvalCandidates[candidateIndex] || approvalCandidates[0];

  return (
    <main className="dashboard" id="dashboard-page">
      {notice && <p className="dashboard-notice" role="status">{notice}</p>}

      {/* ═══ 2-Column Layout ═══ */}
      <div className="dash-layout">

        {/* ──── Main column ──── */}
        <div className="dash-main">

          {/* Stat cards */}
          <div className="stats-grid">
            <StatCard
              icon={DollarSign}
              label="Estimated savings this month"
              value={costSaved == null ? '—' : `$${costSaved.toLocaleString()}`}
              change={costSavedPct == null ? '—' : `${costSavedPct}%`}
              changeLabel={costSavedPct == null ? 'on-demand estimate unavailable' : 'vs on-demand estimate'}
              direction="up"
            />
            <StatCard
              icon={Leaf}
              label="Estimated carbon avoided this month"
              value={carbonAvoided == null ? '—' : `${carbonAvoided} kg`}
              change={carbonAvoidedPct == null ? '—' : `${carbonAvoidedPct}%`}
              changeLabel={carbonAvoidedPct == null ? 'run-now estimate unavailable' : 'vs run-now estimate'}
              direction="up"
            />
            <StatCard
              icon={CheckCircle}
              label="Deadline compliance"
              value={`${deadlineCompliance}%`}
              change={complianceOf}
              changeLabel=""
              direction="up"
            />
            <StatCard
              icon={Zap}
              label="Active workloads"
              value={activeWorkloads}
              change={`${awaitingApproval} awaiting`}
              changeLabel="approval"
              direction="neutral"
            />
          </div>

          <section className="chart-card workload-selection-card" aria-label="Selected workload">
            <div className="workload-selector-header">
              <div>
                <p className="chart-card-title">Workload comparison</p>
                <p className="chart-card-sub">Select a saved workload to load its details and live estimates.</p>
              </div>
              <input
                className="input workload-search"
                type="search"
                aria-label="Search workloads by name"
                placeholder="Search workloads"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </div>
            {workloads.length > 0 ? (
              <select
                className="select workload-select"
                value={selectedId}
                aria-label="Select workload"
                onChange={(event) => {
                  setCandidateIndex(0);
                  setSelectedId(event.target.value);
                }}
              >
                {filteredWorkloads.length === 0
                  ? <option value={selectedId}>No matching workloads</option>
                  : filteredWorkloads.map((workload) => (
                    <option key={workload.id} value={workload.id}>
                      {workload.name} · {workload.status}
                    </option>
                  ))}
              </select>
            ) : (
              <div className="dashboard-chart-empty">No workloads submitted yet.</div>
            )}

            {selectedId && !selectedWorkload && !comparisonError && (
              <p className="comparison-loading" role="status">Loading selected workload…</p>
            )}
            {comparisonError && <p className="dashboard-inline-error" role="alert">{comparisonError}</p>}
            {selectedWorkload && (
              <div className="selected-workload">
                <div className="selected-workload-title">
                  <div>
                    <h2>{selectedWorkload.name}</h2>
                    <p>{selectedWorkload.description || 'No description provided.'}</p>
                  </div>
                  <span className={`badge ${STATUS_MAP[selectedWorkload.status.toLowerCase().replaceAll(' ', '_')]?.badge || 'badge-amber'}`}>
                    {selectedWorkload.status.replaceAll('_', ' ')}
                  </span>
                </div>
                <div className="selected-workload-facts">
                  <span>{selectedWorkload.workload_type}</span>
                  <span>{selectedWorkload.min_vcpu} vCPU</span>
                  <span>{selectedWorkload.min_memory_gb} GB RAM</span>
                  <span>{selectedWorkload.min_gpus} GPU(s)</span>
                  <span>{selectedWorkload.duration_h} h expected</span>
                  <span>Priority: {selectedWorkload.priority}</span>
                  <span>Interruption tolerance: {selectedWorkload.interruption_tolerance}</span>
                  <span>Preferred region: {selectedWorkload.preferred_region || 'None'}</span>
                  <span>Maximum cost: {selectedWorkload.max_execution_cost == null ? 'Not set' : `$${selectedWorkload.max_execution_cost.toFixed(2)}`}</span>
                  <span>Deadline: {new Date(selectedWorkload.deadline).toLocaleString()}</span>
                </div>
                <p className="selected-workload-image">Container image: {selectedWorkload.image}</p>
                {comparison?.available ? (
                  <>
                    <p className="estimate-disclaimer">Estimates only; no cloud execution has started.</p>
                    <div className="comparison-metrics">
                      <div><span>On-Demand estimated cost</span><strong>{comparison.on_demand?.estimated_cost == null ? 'Unavailable' : `$${comparison.on_demand.estimated_cost.toFixed(2)}`}</strong></div>
                      <div><span>GreenCloud estimated cost</span><strong>{comparison.recommended?.estimated_cost == null ? 'Unavailable' : `$${comparison.recommended.estimated_cost.toFixed(2)}`}</strong></div>
                      <div><span>Potential cost savings</span><strong>{comparison.recommended?.potential_savings == null ? 'Unavailable' : `$${comparison.recommended.potential_savings.toFixed(2)}`}</strong></div>
                      <div><span>On-Demand carbon</span><strong>{comparison.on_demand?.estimated_carbon_kg == null ? 'Unavailable' : `${comparison.on_demand.estimated_carbon_kg.toFixed(3)} kg`}</strong></div>
                      <div><span>GreenCloud carbon</span><strong>{comparison.recommended?.estimated_carbon_kg == null ? 'Unavailable' : `${comparison.recommended.estimated_carbon_kg.toFixed(3)} kg`}</strong></div>
                      <div><span>Maximum cost</span><strong>{comparison.within_maximum_cost === false ? 'Recommendation exceeds limit' : selectedWorkload.max_execution_cost == null ? 'Not set' : `$${selectedWorkload.max_execution_cost.toFixed(2)}`}</strong></div>
                    </div>
                    <div className="recommendation-summary">
                      <strong>Recommendation</strong>
                      <span>{comparison.recommended?.region || 'Region unavailable'} · {comparison.recommended?.instance_type || 'Instance unavailable'} · {comparison.recommended?.purchase || 'Purchase type unavailable'}</span>
                      <span>{comparison.recommended?.estimated_duration_h ?? selectedWorkload.duration_h} h estimated
                        {comparison.recommended?.interruption_risk ? ` · ${comparison.recommended.interruption_risk} Spot interruption risk` : ''}
                      </span>
                    </div>
                    {(selectedWorkload.plan?.reasons?.length > 0 || selectedWorkload.plan?.warnings?.length > 0) && (
                      <div className="plan-notes">
                        {selectedWorkload.plan?.reasons?.map((reason) => <p key={reason}>{reason}</p>)}
                        {selectedWorkload.plan?.warnings?.map((warning) => <p key={warning} className="plan-warning">{warning}</p>)}
                      </div>
                    )}
                  </>
                ) : (
                  <p className="dashboard-inline-empty">
                    {comparisonError || comparison?.unavailable_reason || 'Comparison data is unavailable.'}
                  </p>
                )}

                {currentUser?.role === 'Admin' && isPendingApproval && (
                  <div className="approval-actions">
                    {approvalCandidates.length > 0 && (
                      <>
                        <label className="form-label" htmlFor="approval-plan-option">Plan option to approve</label>
                        <select
                          id="approval-plan-option"
                          className="select"
                          value={candidateIndex}
                          onChange={(event) => setCandidateIndex(Number(event.target.value))}
                        >
                          {approvalCandidates.map((candidate, index) => (
                            <option key={`${candidate.region}-${candidate.instance}-${index}`} value={index}>
                              {index === 0 ? 'Recommended' : `Alternative ${index}`} · {candidate.region} · {candidate.instance} · {candidate.purchase}
                            </option>
                          ))}
                        </select>
                        {selectedApprovalCandidate && (
                          <p className="approval-candidate-summary">
                            Selected option estimate: ${selectedApprovalCandidate.cost.toFixed(2)} · {selectedApprovalCandidate.carbon_kg.toFixed(3)} kg CO₂ · {selectedApprovalCandidate.purchase === 'Spot' ? `${selectedApprovalCandidate.risk_label} Spot interruption risk` : 'No Spot interruption risk'}
                          </p>
                        )}
                      </>
                    )}
                    <label className="form-label" htmlFor="rejection-reason">Rejection reason (required to reject)</label>
                    <textarea
                      id="rejection-reason"
                      className="input"
                      rows="2"
                      maxLength="1000"
                      value={rejectionReason}
                      onChange={(event) => setRejectionReason(event.target.value)}
                    />
                    <div className="approval-buttons">
                      <button className="btn btn-primary" type="button" disabled={isDeciding} onClick={() => decideWorkload('approve')}>
                        <CheckCircle2 size={15} />{isDeciding ? 'Saving…' : 'Approve'}
                      </button>
                      <button
                        className="btn btn-ghost"
                        type="button"
                        disabled={isDeciding || !rejectionReason.trim()}
                        onClick={() => decideWorkload('reject')}
                      >
                        <XCircle size={15} />Reject
                      </button>
                    </div>
                    {decisionError && <p className="dashboard-inline-error" role="alert">{decisionError}</p>}
                  </div>
                )}
              </div>
            )}
          </section>

          {selectedWorkload && (
            <section className="comparison-charts" aria-label="Workload estimate charts">
              <div className="chart-card">
                <p className="chart-card-title">Estimated cost comparison</p>
                <p className="chart-card-sub">USD for the same workload duration and instance requirements</p>
                {comparisonRows.some((row) => row.cost != null) ? (
                  <ResponsiveContainer width="100%" height={220}>
                    <LineChart data={comparisonRows}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#E5E5E5" />
                      <XAxis dataKey="strategy" />
                      <YAxis label={{ value: 'USD', angle: -90, position: 'insideLeft' }} />
                      <Tooltip formatter={(value) => [`$${Number(value).toFixed(2)}`, 'Estimated cost']} />
                      <Legend />
                      <Line type="monotone" dataKey="cost" name="Estimated cost" stroke="#36B779" strokeWidth={2} connectNulls />
                    </LineChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="dashboard-chart-empty">Cost estimates are unavailable for this workload.</div>
                )}
              </div>
              <div className="chart-card">
                <p className="chart-card-title">Estimated carbon comparison</p>
                <p className="chart-card-sub">kg CO₂ for the same workload duration</p>
                {comparisonRows.some((row) => row.carbon != null) ? (
                  <ResponsiveContainer width="100%" height={220}>
                    <LineChart data={comparisonRows}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#E5E5E5" />
                      <XAxis dataKey="strategy" />
                      <YAxis label={{ value: 'kg CO₂', angle: -90, position: 'insideLeft' }} />
                      <Tooltip formatter={(value) => [`${Number(value).toFixed(3)} kg`, 'Estimated emissions']} />
                      <Legend />
                      <Line type="monotone" dataKey="carbon" name="Estimated emissions" stroke="#4A90D9" strokeWidth={2} connectNulls />
                    </LineChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="dashboard-chart-empty">Carbon estimates are unavailable for this workload.</div>
                )}
              </div>
              <div className="chart-card historical-chart-card">
                <p className="chart-card-title">Historical market prices</p>
                <p className="chart-card-sub">Actual saved pricing records for the recommended region and instance, USD/hour</p>
                {historicalPrices.length > 0 ? (
                  <ResponsiveContainer width="100%" height={220}>
                    <LineChart data={historicalPrices}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#E5E5E5" />
                      <XAxis dataKey="time" />
                      <YAxis label={{ value: 'USD/hour', angle: -90, position: 'insideLeft' }} />
                      <Tooltip formatter={(value) => [`$${Number(value).toFixed(4)}/h`]} />
                      <Legend />
                      <Line type="monotone" dataKey="on_demand_hourly_usd" name="On-Demand history" stroke="#8A8A8A" strokeWidth={2} connectNulls />
                      <Line type="monotone" dataKey="spot_hourly_usd" name="Spot history" stroke="#36B779" strokeWidth={2} connectNulls />
                    </LineChart>
                  </ResponsiveContainer>
                ) : (
                  <div className="dashboard-chart-empty">No historical pricing records are available for this recommendation.</div>
                )}
              </div>
            </section>
          )}

          {/* Cost over time chart */}
          <div className="chart-card fade-in">
            <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', marginBottom: 16 }}>
              <div>
                <p className="chart-card-title">Cost over time</p>
                <p className="chart-card-sub">On-demand vs GreenCloud scheduling</p>
              </div>
              <button className="filter-pill">
                Last 6 months <ChevronRight size={12} />
              </button>
            </div>
            {hasCostData ? (
              <>
                <div className="chart-legend">
                  <span className="legend-item">
                    <span className="legend-dot" style={{ background: '#E0E0E0' }} />
                    On-demand
                  </span>
                  <span className="legend-item">
                    <span className="legend-dot" style={{ background: '#54C96A' }} />
                    With GreenCloud
                  </span>
                </div>
                <ResponsiveContainer width="100%" height={200}>
                  <BarChart data={costOverTime} barCategoryGap="30%" barGap={3}>
                    <XAxis
                      dataKey="month"
                      tick={{ fill: '#A5A5A5', fontSize: 11 }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <YAxis hide />
                    <Tooltip content={<ChartTooltip />} cursor={{ fill: 'rgba(0,0,0,0.03)' }} />
                    <Bar dataKey="onDemand" name="On-demand" fill="#E0E0E0" radius={[5, 5, 0, 0]} />
                    <Bar dataKey="withGC" name="GreenCloud" fill="#54C96A" radius={[5, 5, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </>
            ) : (
              <div className="dashboard-chart-empty">
                No completed workload cost data in the last six months yet.
              </div>
            )}
          </div>

          {/* Recent workloads table */}
          <div>
            <div className="section-header">
              <span className="section-title">Recent workloads</span>
              <button className="export-btn" aria-label="Export CSV">
                <Download size={12} />
                Export CSV
              </button>
            </div>
            <div className="table-card fade-in">
              <table className="workload-table" role="table" aria-label="Recent workloads">
                <thead>
                  <tr>
                    <th>Workload</th>
                    <th>Mode</th>
                    <th>Status</th>
                    <th>Region</th>
                    <th>Est / Actual</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {recentWorkloads.map(wl => {
                    const s = STATUS_MAP[wl.status.toLowerCase().replaceAll(' ', '_')] || STATUS_MAP.running;
                    return (
                      <tr key={wl.id}>
                        <td><span className="wl-name">{wl.name}</span></td>
                        <td>
                          <span className="badge" style={{
                            background: wl.mode === 'Cost'    ? '#EBF4FD' :
                                        wl.mode === 'Carbon'  ? '#E8F6EF' :
                                        '#F3F0FA',
                            color: wl.mode === 'Cost'    ? '#2c5f8a' :
                                   wl.mode === 'Carbon'  ? '#1a7a4a' :
                                   '#5a3d8a',
                          }}>
                            {wl.mode}
                          </span>
                        </td>
                        <td>
                          <div className="status-cell">
                            <span className={`status-dot ${s.dot}`} />
                            <span style={{ fontSize: 12.5 }}>{s.label}</span>
                          </div>
                        </td>
                        <td style={{ fontSize: 12, color: 'var(--text-secondary)', fontFamily: 'JetBrains Mono' }}>
                          {wl.region}
                        </td>
                        <td className="cost-cell">
                          ${(wl.estCost || 0).toFixed(2)} / {wl.actCost != null ? `$${wl.actCost.toFixed(2)}` : '—'}
                        </td>
                        <td>
                          <button
                            className="icon-btn"
                            style={{ width: 28, height: 28 }}
                            aria-label={`View ${wl.name}`}
                            onClick={() => navigate('/workloads')}
                          >
                            <ChevronRight size={13} />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        {/* ──── Aside column ──── */}
        <div className="dash-aside">

          {/* Carbon intensity card */}
          <div className="chart-card fade-in">
            <p className="chart-card-title">Carbon intensity</p>
            <p className="chart-card-sub" style={{ marginBottom: 16 }}>Live gCO₂/kWh by region</p>
            {carbonIntensity.length > 0 ? (
              <>
                <div className="carbon-list">
                  {carbonIntensity.map(({ region, value, pct }) => (
                    <div key={region} className="carbon-row">
                      <span className="carbon-region">{region}</span>
                      <div className="carbon-bar-track">
                        <div
                          className="carbon-bar-fill"
                          style={{ width: `${pct}%`, background: carbonColor(pct) }}
                        />
                      </div>
                      <span className="carbon-value" style={{ color: carbonColor(pct) }}>
                        {value}
                      </span>
                    </div>
                  ))}
                </div>
                <p className="carbon-footer">Lower = greener. Live readings from configured sources.</p>
              </>
            ) : (
              <div className="dashboard-chart-empty dashboard-carbon-empty">
                No current carbon readings. Configure the carbon data source and run the collector.
              </div>
            )}
          </div>

          {/* Quick stats aside */}
          <div className="chart-card fade-in">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
              <p className="chart-card-title" style={{ marginBottom: 0 }}>Workload modes</p>
              <TrendingUp size={14} color="var(--text-muted)" />
            </div>
            <p className="chart-card-sub">Distribution across your workloads</p>
            {totalModeCount > 0 ? (
              <div className="workload-mode-list">
                {workloadModes.map(({ mode, label, color, count }) => (
                  <div className="workload-mode-row" key={mode}>
                    <div className="workload-mode-meta">
                      <span>{label}</span>
                      <strong>{count}</strong>
                    </div>
                    <div className="workload-mode-track">
                      <div
                        className="workload-mode-fill"
                        style={{
                          width: `${count / totalModeCount * 100}%`,
                          background: color,
                        }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="dashboard-chart-empty dashboard-carbon-empty">
                Submit a workload to see its optimization mode here.
              </div>
            )}
          </div>

        </div>
      </div>
    </main>
  );
}
