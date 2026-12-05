import { useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ChevronRight } from 'lucide-react';
import { REGIONS, GPU_OPTIONS } from '../data/fakeData';
import { api } from '../api';
import './SubmitWorkload.css';

const WORKLOAD_TYPES = ['ML training', 'Batch / ETL', 'Rendering', 'Simulation'];
const OPT_MODES = [
  { id: 'Cost', title: 'Cost priority', desc: 'Optimize execution cost' },
  { id: 'Balanced', title: 'Balanced', desc: 'Balance cost and carbon' },
  { id: 'Carbon', title: 'Carbon priority', desc: 'Optimize carbon emissions' },
];

function defaultDeadline() {
  const deadline = new Date(Date.now() + 24 * 60 * 60 * 1000);
  deadline.setMinutes(deadline.getMinutes() - deadline.getTimezoneOffset());
  return deadline.toISOString().slice(0, 16);
}

export default function SubmitWorkload() {
  const navigate = useNavigate();
  const idempotencyKey = useRef(crypto.randomUUID());
  const submitting = useRef(false);
  const [selectedRegions, setSelectedRegions] = useState([]);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [form, setForm] = useState({
    name: '',
    description: '',
    image: '',
    workloadType: 'ML training',
    vcpu: '',
    memory: '',
    gpu: 'None',
    duration: '',
    deadline: defaultDeadline(),
    priority: 'Normal',
    maxCost: '',
    interruptionTolerance: 'Medium',
    preferredRegion: '',
    mode: 'Balanced',
    checkpointing: true,
  });

  const set = (field) => (event) => {
    const value = event.target.type === 'checkbox'
      ? event.target.checked
      : event.target.value;
    setForm((previous) => ({ ...previous, [field]: value }));
  };

  const toggleRegion = (region) => (event) => {
    setSelectedRegions((previous) => (
      event.target.checked
        ? [...previous, region]
        : previous.filter((selected) => selected !== region)
    ));
    if (!event.target.checked && form.preferredRegion === region) {
      setForm((previous) => ({ ...previous, preferredRegion: '' }));
    }
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (submitting.current) return;
    if (selectedRegions.length === 0) {
      setError('Select at least one eligible AWS region.');
      return;
    }

    submitting.current = true;
    setIsSubmitting(true);
    setError('');
    try {
      const workload = await api.createWorkload({
        name: form.name.trim(),
        description: form.description.trim(),
        image: form.image.trim(),
        workload_type: form.workloadType,
        priority: form.priority,
        duration_h: Number(form.duration),
        deadline: new Date(form.deadline).toISOString(),
        mode: form.mode,
        min_vcpu: Number(form.vcpu),
        min_memory_gb: Number(form.memory),
        min_gpus: form.gpu === 'None' ? 0 : Number.parseInt(form.gpu, 10),
        max_execution_cost: form.maxCost === '' ? null : Number(form.maxCost),
        interruption_tolerance: form.interruptionTolerance,
        preferred_region: form.preferredRegion || null,
        checkpointing: form.checkpointing,
        allowed_regions: selectedRegions,
      }, idempotencyKey.current);
      navigate('/dashboard', {
        state: {
          submittedWorkloadId: workload.id,
          notification: `${workload.name} was submitted for approval.`,
        },
      });
    } catch (requestError) {
      setError(requestError.message || 'Unable to submit the workload.');
      submitting.current = false;
      setIsSubmitting(false);
    }
  };

  return (
    <main className="submit-page" id="submit-workload-page">
      <form className="form-card glass fade-in" onSubmit={handleSubmit}>
        <h1>Submit workload</h1>
        <p className="form-card-sub">
          Workloads are saved for review. Submission and approval do not launch cloud instances.
        </p>

        <div className="form-grid">
          <div className="form-group">
            <label htmlFor="wl-name" className="form-label">Workload name</label>
            <input id="wl-name" className="input" value={form.name} onChange={set('name')} maxLength="200" required />
          </div>
          <div className="form-group">
            <label htmlFor="wl-type" className="form-label">Workload type</label>
            <select id="wl-type" className="select" value={form.workloadType} onChange={set('workloadType')}>
              {WORKLOAD_TYPES.map((type) => <option key={type}>{type}</option>)}
            </select>
          </div>
          <div className="form-group full-col">
            <label htmlFor="wl-description" className="form-label">Description</label>
            <textarea
              id="wl-description"
              className="input"
              value={form.description}
              onChange={set('description')}
              maxLength="2000"
              rows="3"
            />
          </div>
          <div className="form-group full-col">
            <label htmlFor="wl-image" className="form-label">Docker image</label>
            <input
              id="wl-image"
              className="input"
              value={form.image}
              onChange={set('image')}
              placeholder="registry.example.com/team/image:tag"
              maxLength="300"
              required
            />
          </div>
        </div>

        <div className="form-grid">
          <div className="form-group">
            <label htmlFor="wl-vcpu" className="form-label">CPU (vCPU)</label>
            <input id="wl-vcpu" className="input" type="number" min="1" max="192" step="1" value={form.vcpu} onChange={set('vcpu')} required />
          </div>
          <div className="form-group">
            <label htmlFor="wl-memory" className="form-label">RAM (GB)</label>
            <input id="wl-memory" className="input" type="number" min="0.1" max="2048" step="0.1" value={form.memory} onChange={set('memory')} required />
          </div>
          <div className="form-group">
            <label htmlFor="wl-gpu" className="form-label">GPU requirement</label>
            <select id="wl-gpu" className="select" value={form.gpu} onChange={set('gpu')}>
              {GPU_OPTIONS.map((gpu) => <option key={gpu}>{gpu}</option>)}
            </select>
          </div>
          <div className="form-group">
            <label htmlFor="wl-duration" className="form-label">Expected duration (hours)</label>
            <input id="wl-duration" className="input" type="number" min="0.1" max="720" step="0.1" value={form.duration} onChange={set('duration')} required />
          </div>
        </div>

        <div className="form-grid">
          <div className="form-group">
            <label htmlFor="wl-deadline" className="form-label">Hard deadline</label>
            <input id="wl-deadline" className="input" type="datetime-local" value={form.deadline} onChange={set('deadline')} required />
          </div>
          <div className="form-group">
            <label htmlFor="wl-priority" className="form-label">Workload priority</label>
            <select id="wl-priority" className="select" value={form.priority} onChange={set('priority')}>
              {['Low', 'Normal', 'High', 'Critical'].map((priority) => <option key={priority}>{priority}</option>)}
            </select>
          </div>
          <div className="form-group">
            <label htmlFor="wl-max-cost" className="form-label">Maximum acceptable cost (USD, optional)</label>
            <input id="wl-max-cost" className="input" type="number" min="0" step="0.01" value={form.maxCost} onChange={set('maxCost')} />
          </div>
          <div className="form-group">
            <label htmlFor="wl-tolerance" className="form-label">Interruption tolerance</label>
            <select id="wl-tolerance" className="select" value={form.interruptionTolerance} onChange={set('interruptionTolerance')}>
              {['Low', 'Medium', 'High'].map((tolerance) => <option key={tolerance}>{tolerance}</option>)}
            </select>
          </div>
          <div className="form-group">
            <label htmlFor="wl-preferred-region" className="form-label">Preferred execution region (optional)</label>
            <select id="wl-preferred-region" className="select" value={form.preferredRegion} onChange={set('preferredRegion')}>
              <option value="">No preference</option>
              {REGIONS.map((region) => (
                <option key={region} disabled={!selectedRegions.includes(region)}>{region}</option>
              ))}
            </select>
          </div>
        </div>

        <div style={{ marginBottom: 8 }}>
          <label className="form-label">Optimization mode</label>
          <div className="opt-modes">
            {OPT_MODES.map(({ id, title, desc }) => (
              <button
                key={id}
                type="button"
                className={`opt-card ${form.mode === id ? 'selected' : ''}`}
                onClick={() => setForm((previous) => ({ ...previous, mode: id }))}
                aria-pressed={form.mode === id}
              >
                <h3>{title}</h3>
                <p>{desc}</p>
              </button>
            ))}
          </div>
        </div>

        <div className="region-selection">
          <div className="region-selection-header">
            <label className="form-label">Eligible AWS regions</label>
            <span className="region-selection-count">{selectedRegions.length} selected</span>
          </div>
          <p className="region-selection-help">Choose the regions the scheduler may consider.</p>
          <div className="region-checkboxes">
            {REGIONS.map((region) => (
              <label key={region} className="region-checkbox">
                <input
                  type="checkbox"
                  checked={selectedRegions.includes(region)}
                  onChange={toggleRegion(region)}
                />
                <span>{region}</span>
              </label>
            ))}
          </div>
        </div>

        <label className="region-checkbox checkpointing-option">
          <input type="checkbox" checked={form.checkpointing} onChange={set('checkpointing')} />
          <span>Enable checkpointing for interruption recovery</span>
        </label>

        {error && <p className="submit-error" role="alert">{error}</p>}

        <div className="form-actions">
          <button type="button" className="btn btn-ghost" onClick={() => navigate('/dashboard')}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={isSubmitting}>
            {isSubmitting ? 'Submitting…' : 'Submit workload'}
            {!isSubmitting && <ChevronRight size={15} strokeWidth={2.5} />}
          </button>
        </div>
      </form>
    </main>
  );
}
