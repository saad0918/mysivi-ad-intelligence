import React, { useEffect, useMemo, useState } from 'react';

const API_BASE = import.meta.env.VITE_API_URL || '';

function formatRangeValue(value) {
  if (value === null || value === undefined || value === '') {
    return 'Unavailable (null)';
  }
  if (typeof value === 'object') {
    if ('lower_bound' in value || 'upper_bound' in value) {
      const low = value.lower_bound ?? '?';
      const high = value.upper_bound ?? '?';
      return `${low} - ${high}`;
    }
    return JSON.stringify(value);
  }
  return String(value);
}

function DistributionCard({ title, data }) {
  const entries = Object.entries(data || {}).sort((a, b) => b[1] - a[1]);
  const maxVal = entries.length ? Math.max(...entries.map(([, v]) => v)) : 1;

  return (
    <div className="panel">
      <h3 className="panel-title">{title}</h3>
      {entries.length === 0 ? (
        <p className="muted">No distribution data available yet.</p>
      ) : (
        entries.map(([label, count]) => (
          <div className="bar-row" key={label}>
            <div className="bar-meta">
              <span>{label}</span>
              <strong>{count}</strong>
            </div>
            <div className="bar-track">
              <div
                className="bar-fill"
                style={{ width: `${Math.round((count / maxVal) * 100)}%` }}
              />
            </div>
          </div>
        ))
      )}
    </div>
  );
}

export default function App() {
  const [statusInfo, setStatusInfo] = useState(null);
  const [latest, setLatest] = useState(null);
  const [mode, setMode] = useState('demo');
  const [running, setRunning] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [selectedAdId, setSelectedAdId] = useState(null);

  // Filters
  const [formatFilter, setFormatFilter] = useState('ALL');
  const [funnelFilter, setFunnelFilter] = useState('ALL');
  const [ctaFilter, setCtaFilter] = useState('ALL');
  const [languageFilter, setLanguageFilter] = useState('ALL');
  const [hookFilter, setHookFilter] = useState('ALL');
  const [minScore, setMinScore] = useState(0);

  async function refreshData() {
    try {
      const [statusRes, latestRes] = await Promise.all([
        fetch(`${API_BASE}/api/status`),
        fetch(`${API_BASE}/api/latest`),
      ]);
      if (statusRes.ok) {
        const st = await statusRes.json();
        setStatusInfo(st);
      }
      if (latestRes.ok) {
        const lt = await latestRes.json();
        setLatest(lt);
        if (lt.ads?.length && !selectedAdId) {
          setSelectedAdId(lt.ads[0].ad.ad_id);
        }
      }
    } catch (err) {
      setErrorMsg(`Backend connection error: ${err.message}`);
    }
  }

  useEffect(() => {
    refreshData();
  }, []);

  async function handleRunAnalysis() {
    setRunning(true);
    setErrorMsg('');
    try {
      const res = await fetch(`${API_BASE}/api/run-pipeline`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'Pipeline execution failed.');
      }
      setLatest(data);
      if (data.ads?.length) {
        setSelectedAdId(data.ads[0].ad.ad_id);
      }
      await refreshData();
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setRunning(false);
    }
  }

  async function handleImportFile(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    setRunning(true);
    setErrorMsg('');
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const res = await fetch(`${API_BASE}/api/import`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(parsed),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || 'JSON import failed.');
      }
      setLatest(data);
      if (data.ads?.length) {
        setSelectedAdId(data.ads[0].ad.ad_id);
      }
      await refreshData();
    } catch (err) {
      setErrorMsg(`Import failed: ${err.message}`);
    } finally {
      setRunning(false);
      event.target.value = '';
    }
  }

  const ads = latest?.ads || [];
  const summary = latest?.execution_summary || statusInfo?.latest_run || null;
  const aggregates = latest?.aggregate_insights || null;

  const filterOptions = useMemo(() => {
    const uniq = (fn) => ['ALL', ...Array.from(new Set(ads.map(fn).filter(Boolean)))];
    return {
      formats: uniq((r) => r.analysis.creative_format),
      funnels: uniq((r) => r.analysis.funnel_stage),
      ctas: uniq((r) => r.analysis.cta),
      languages: uniq((r) => r.analysis.language),
      hooks: uniq((r) => r.analysis.hook_type),
    };
  }, [ads]);

  const filteredAds = useMemo(() => {
    return ads.filter((r) => {
      if (formatFilter !== 'ALL' && r.analysis.creative_format !== formatFilter) return false;
      if (funnelFilter !== 'ALL' && r.analysis.funnel_stage !== funnelFilter) return false;
      if (ctaFilter !== 'ALL' && r.analysis.cta !== ctaFilter) return false;
      if (languageFilter !== 'ALL' && r.analysis.language !== languageFilter) return false;
      if (hookFilter !== 'ALL' && r.analysis.hook_type !== hookFilter) return false;
      if (r.total_creative_score < minScore) return false;
      return true;
    });
  }, [ads, formatFilter, funnelFilter, ctaFilter, languageFilter, hookFilter, minScore]);

  const selectedAd = useMemo(() => {
    return (
      filteredAds.find((r) => r.ad.ad_id === selectedAdId) ||
      ads.find((r) => r.ad.ad_id === selectedAdId) ||
      filteredAds[0] ||
      null
    );
  }, [filteredAds, ads, selectedAdId]);

  const ctaDistribution = useMemo(() => {
    const dist = {};
    ads.forEach((r) => {
      const key = r.analysis.cta || 'Not identifiable';
      dist[key] = (dist[key] || 0) + 1;
    });
    return dist;
  }, [ads]);

  const isDemoDataset = summary?.mode === 'demo' || ads.some((r) => r.is_synthetic);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div>
          <h1 className="brand-title">MySivi Ad Intelligence & Creative Analysis</h1>
          <p className="brand-sub">
            Meta Ad Library (India) &bull; Deterministic 100-Point Rubric &bull; Heuristic Quality Scoring (Not Conversion Data)
          </p>
        </div>

        <div className="controls">
          <select value={mode} onChange={(e) => setMode(e.target.value)} aria-label="Pipeline Mode">
            <option value="demo">Demo Mode (Zero API Cost)</option>
            <option value="live">Live Mode (Apify + Gemini)</option>
          </select>

          <button className="btn btn-primary" onClick={handleRunAnalysis} disabled={running}>
            {running ? 'Running Pipeline...' : 'Run Analysis'}
          </button>

          <label className="btn" style={{ cursor: 'pointer' }}>
            Import JSON
            <input
              type="file"
              accept=".json,application/json"
              onChange={handleImportFile}
              style={{ display: 'none' }}
            />
          </label>

          <a className="btn btn-secondary" href={`${API_BASE}/api/exports/pdf`} target="_blank" rel="noreferrer">
            Download PDF
          </a>
          <a className="btn" href={`${API_BASE}/api/exports/json`} target="_blank" rel="noreferrer">
            Export JSON
          </a>
          <a className="btn" href={`${API_BASE}/api/exports/csv`} target="_blank" rel="noreferrer">
            Export CSV
          </a>
        </div>
      </header>

      {/* Mode & API Requirements Banner */}
      <div className={`banner ${isDemoDataset ? 'banner-demo' : 'banner-live'}`}>
        <div>
          {isDemoDataset ? (
            <>
              <strong>DEMO MODE ACTIVE:</strong> Displaying clearly labelled synthetic example ads (
              <code>DEMO_MYSIVI_*</code>). No paid Apify or Gemini calls executed.
            </>
          ) : (
            <>
              <strong>{summary ? `${summary.mode.toUpperCase()} MODE` : 'READY'}:</strong>{' '}
              Showing collected/imported Meta Ad Library records.
            </>
          )}
        </div>
        <div className="muted" style={{ fontSize: '0.82rem' }}>
          API Status &mdash; Apify: {statusInfo?.credentials?.apify_configured ? 'Configured' : 'Not Set'} | Gemini:{' '}
          {statusInfo?.credentials?.gemini_configured ? `Configured (${statusInfo?.credentials?.gemini_model})` : 'Not Set'}
        </div>
      </div>

      {errorMsg && (
        <div className="banner banner-error">
          <span><strong>Pipeline Notice:</strong> {errorMsg}</span>
        </div>
      )}

      {/* KPI Row */}
      <section className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">Ads Collected</div>
          <div className="kpi-value">{summary?.ads_collected ?? 0}</div>
          <div className="kpi-foot">Deduplicated: {summary?.ads_deduplicated ?? 0}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Ads Analysed</div>
          <div className="kpi-value">{summary?.ads_analysed ?? 0}</div>
          <div className="kpi-foot">Avg Score: {aggregates?.average_creative_score ?? 0} / 100</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Processing Status</div>
          <div className="kpi-value" style={{ fontSize: '1.25rem', textTransform: 'uppercase' }}>
            {running ? 'RUNNING' : summary?.status || 'IDLE'}
          </div>
          <div className="kpi-foot">Exec: {summary?.execution_id || 'None yet'}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Error Count</div>
          <div className="kpi-value">{summary?.error_count ?? 0}</div>
          <div className="kpi-foot">Warnings: {summary?.warnings?.length ?? 0}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Top-Ranked Ad</div>
          <div className="kpi-value" style={{ fontSize: '1.15rem' }}>
            {aggregates?.best_ad?.winner_ad_id || 'N/A'}
          </div>
          <div className="kpi-foot">
            Score: {aggregates?.best_ad ? `${aggregates.best_ad.total_creative_score}/100` : '—'}
          </div>
        </div>
      </section>

      {/* Filters */}
      <section className="panel">
        <h2 className="panel-title">Filter Analysed Creatives ({filteredAds.length} of {ads.length})</h2>
        <div className="filters-grid">
          <div className="filter-field">
            <label>Format</label>
            <select value={formatFilter} onChange={(e) => setFormatFilter(e.target.value)}>
              {filterOptions.formats.map((opt) => <option key={opt} value={opt}>{opt}</option>)}
            </select>
          </div>
          <div className="filter-field">
            <label>Funnel Stage</label>
            <select value={funnelFilter} onChange={(e) => setFunnelFilter(e.target.value)}>
              {filterOptions.funnels.map((opt) => <option key={opt} value={opt}>{opt}</option>)}
            </select>
          </div>
          <div className="filter-field">
            <label>CTA Type</label>
            <select value={ctaFilter} onChange={(e) => setCtaFilter(e.target.value)}>
              {filterOptions.ctas.map((opt) => <option key={opt} value={opt}>{opt}</option>)}
            </select>
          </div>
          <div className="filter-field">
            <label>Language</label>
            <select value={languageFilter} onChange={(e) => setLanguageFilter(e.target.value)}>
              {filterOptions.languages.map((opt) => <option key={opt} value={opt}>{opt}</option>)}
            </select>
          </div>
          <div className="filter-field">
            <label>Hook Type</label>
            <select value={hookFilter} onChange={(e) => setHookFilter(e.target.value)}>
              {filterOptions.hooks.map((opt) => <option key={opt} value={opt}>{opt}</option>)}
            </select>
          </div>
          <div className="filter-field">
            <label>Min Score: {minScore}</label>
            <input
              type="range"
              min="0"
              max="100"
              step="5"
              value={minScore}
              onChange={(e) => setMinScore(Number(e.target.value))}
            />
          </div>
        </div>
      </section>

      {/* Charts */}
      <section className="charts-grid">
        <DistributionCard title="Creative Format Distribution" data={aggregates?.creative_format_distribution} />
        <DistributionCard title="CTA Distribution" data={ctaDistribution} />
        <DistributionCard title="Marketing Angle Distribution" data={aggregates?.marketing_angle_distribution} />
      </section>

      {/* Main Workspace: Ranking Table + Ad Detail View */}
      <section className="workspace-grid">
        <div className="panel">
          <h2 className="panel-title">Ad Ranking Table (Deterministic Creative Quality Score)</h2>
          {filteredAds.length === 0 ? (
            <p className="muted">No ads match the current filters. Click "Run Analysis" to populate data.</p>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <table>
                <thead>
                  <tr>
                    <th>Rank</th>
                    <th>Ad ID</th>
                    <th>Format</th>
                    <th>Hook</th>
                    <th>CTA</th>
                    <th>Score</th>
                    <th>Link</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredAds.map((r) => (
                    <tr
                      key={r.ad.ad_id}
                      className={selectedAd?.ad.ad_id === r.ad.ad_id ? 'selected' : ''}
                      onClick={() => setSelectedAdId(r.ad.ad_id)}
                    >
                      <td><strong>#{r.rank}</strong></td>
                      <td>
                        <code>{r.ad.ad_id}</code>
                        {r.is_synthetic && <div className="muted" style={{ fontSize: '0.72rem' }}>Synthetic Demo</div>}
                      </td>
                      <td><span className="badge">{r.analysis.creative_format}</span></td>
                      <td>{r.analysis.hook.slice(0, 68)}{r.analysis.hook.length > 68 ? '...' : ''}</td>
                      <td>{r.analysis.cta}</td>
                      <td><span className="badge badge-score">{r.total_creative_score.toFixed(1)}</span></td>
                      <td>
                        <a
                          className="link"
                          href={r.ad.ad_library_url}
                          target="_blank"
                          rel="noreferrer"
                          onClick={(e) => e.stopPropagation()}
                        >
                          Ad Library
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Individual Ad Detail View */}
        <div className="panel">
          <h2 className="panel-title">Individual Ad Detail & Score Breakdown</h2>
          {!selectedAd ? (
            <p className="muted">Select an ad from the ranking table to inspect creative extraction and rubric evidence.</p>
          ) : (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                <div>
                  <strong>#{selectedAd.rank} &mdash; {selectedAd.ad.ad_id}</strong>
                  <div className="muted" style={{ fontSize: '0.82rem' }}>
                    {selectedAd.ad.page_name} &bull; {selectedAd.analysis.language} &bull; {selectedAd.analysis.funnel_stage}
                  </div>
                </div>
                <span className="badge badge-score" style={{ fontSize: '1rem', padding: '4px 12px' }}>
                  {selectedAd.total_creative_score.toFixed(1)} / 100
                </span>
              </div>

              <div className="detail-section">
                <p><strong>Original Primary Text (Observed):</strong><br />{selectedAd.ad.primary_text || 'Not available'}</p>
                <p><strong>Hook:</strong> {selectedAd.analysis.hook}</p>
                <p><strong>Body:</strong> {selectedAd.analysis.body}</p>
                <p><strong>CTA:</strong> {selectedAd.analysis.cta} | <strong>Offer:</strong> {selectedAd.analysis.offer}</p>
                <p><strong>Target Audience:</strong> {selectedAd.analysis.target_audience}</p>
                <p><strong>Pain Point:</strong> {selectedAd.analysis.pain_point}</p>
                <p><strong>Marketing Angle:</strong> {selectedAd.analysis.marketing_angle} | <strong>Proof:</strong> {selectedAd.analysis.proof_type}</p>
                <p>
                  <a className="link" href={selectedAd.ad.ad_library_url} target="_blank" rel="noreferrer">
                    Open in Meta Ad Library &rarr;
                  </a>
                </p>
              </div>

              {selectedAd.ad.media_type === 'video' && (
                <div className="detail-section">
                  <strong>Video Analysis Coverage:</strong>{' '}
                  <span className="badge badge-warn">
                    {selectedAd.analysis.video_insights?.analysis_coverage || 'text_and_metadata_only'}
                  </span>
                  <p className="muted" style={{ fontSize: '0.82rem', marginTop: 6 }}>
                    Opening 3s: {selectedAd.analysis.video_insights?.opening_3s_hook || 'Not identifiable'}
                    <br />
                    Note: {selectedAd.analysis.video_insights?.limitations || 'No limitations logged.'}
                  </p>
                </div>
              )}

              <div className="detail-section">
                <strong>Rubric Breakdown (Explainable Heuristic)</strong>
                {Object.values(selectedAd.rubric).map((crit) => (
                  <div className="bar-row" key={crit.criterion_key} style={{ marginTop: 8 }}>
                    <div className="bar-meta">
                      <span>{crit.criterion_name}</span>
                      <strong>{crit.score} / {crit.max_score}</strong>
                    </div>
                    <div className="bar-track">
                      <div
                        className="bar-fill"
                        style={{ width: `${Math.round((crit.score / crit.max_score) * 100)}%` }}
                      />
                    </div>
                    <div className="muted" style={{ fontSize: '0.76rem' }}>{crit.rationale}</div>
                  </div>
                ))}
              </div>

              <div className="detail-section">
                <strong>Observed Delivery Signal (Separate from Quality Score)</strong>
                <div className="muted" style={{ fontSize: '0.82rem', marginTop: 4 }}>
                  Active Days: {selectedAd.delivery_signal?.active_days ?? 'Unavailable'} | Impressions:{' '}
                  {formatRangeValue(selectedAd.ad.impressions_range)} | Spend:{' '}
                  {formatRangeValue(selectedAd.ad.spend_range)}
                  <br />
                  <em>{selectedAd.delivery_signal?.note}</em>
                </div>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Growth Recommendations */}
      {aggregates?.growth_recommendations?.length > 0 && (
        <section className="panel" style={{ marginTop: 18 }}>
          <h2 className="panel-title">Actionable Growth Recommendations (Hypotheses Derived from Dataset)</h2>
          <div className="rec-grid">
            {aggregates.growth_recommendations.map((rec) => (
              <div className="rec-card" key={rec.id}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
                  <strong>{rec.id}: {rec.area}</strong>
                  <span className="badge badge-warn">HYPOTHESIS ({rec.confidence_level})</span>
                </div>
                <p><strong>Observed Pattern:</strong> {rec.observed_pattern}</p>
                <p><strong>Hypothesis:</strong> {rec.marketing_hypothesis}</p>
                <p><strong>Experiment:</strong> {rec.suggested_experiment}</p>
                <p><strong>Proposed Hook:</strong> &ldquo;{rec.proposed_creative_hook}&rdquo; | <strong>CTA:</strong> {rec.proposed_cta}</p>
                <p className="muted"><strong>Success Metric:</strong> {rec.success_metric} &bull; Ads: {rec.supporting_ad_ids.join(', ')}</p>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
