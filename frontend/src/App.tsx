import { useState } from 'react';
import { Activity, Archive, ArrowUpRight, CheckCircle2, CircleAlert, Database, FileCheck2, Play, ShieldCheck } from 'lucide-react';

type Check = { name: string; passed: boolean; expected: string; actual: string; detail: string };
type Result = { fault: string; initial_report: { passed: boolean; high_water_mark: number; checks: Check[] }; proposed_repairs: { action: string; reason: string; requires_human: boolean }[]; note: string };

export default function App() {
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const [fault, setFault] = useState('missing_uploads');
  const run = async () => {
    setBusy(true);
    try {
      const response = await fetch('/api/demo/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ fault }) });
      if (!response.ok) throw new Error(`API returned ${response.status}`);
      setResult(await response.json() as Result);
    } catch (error) { setResult(null); window.alert(`Could not run demo: ${String(error)}. Start the API and configure the frontend proxy.`); }
    finally { setBusy(false); }
  };
  const checks = result?.initial_report.checks ?? [];
  return <main className="shell">
    <aside className="rail"><div className="brand"><div className="brandmark"><ShieldCheck size={19}/></div><span>RESTOREPROOF</span></div><div className="nav-label">WORKSPACE</div><div className="nav active"><Activity size={16}/> Recovery overview</div><div className="nav"><Database size={16}/> State inventory</div><div className="nav"><Archive size={16}/> Backup plans</div><div className="nav"><FileCheck2 size={16}/> Evidence reports</div><div className="rail-bottom"><span className="live-dot"/> LOCAL ENVIRONMENT</div></aside>
    <section className="content"><header><div><div className="eyebrow">RECOVERY ASSURANCE / OVERVIEW</div><h1>Recovery overview</h1><p className="sub">Prove that application state survives a restore — not just that a container starts.</p></div><div className="system-pill"><span className="live-dot"/> Engine ready</div></header>
      <section className="hero"><div className="hero-copy"><div className="eyebrow light">RESTORE VERIFICATION ENGINE</div><h2>A green health check<br/>is not proof of recovery.</h2><p>Restore into a clean room. Compare against ground truth. Repair what failed.</p><div className="hero-actions"><select value={fault} onChange={e=>setFault(e.target.value)}><option value="missing_uploads">Missing uploads volume</option><option value="missing_record">Missing committed record</option><option value="missing_secret">Missing encryption secret</option></select><button onClick={run} disabled={busy}><Play size={15} fill="currentColor"/>{busy?'Running…':'Run verification'}</button></div></div><div className="hero-graphic"><div className="orbit orbit-one"/><div className="orbit orbit-two"/><div className="core"><ShieldCheck size={42}/></div><div className="orbit-tag tag-a">LEDGER</div><div className="orbit-tag tag-b">RESTORE</div><div className="orbit-tag tag-c">VERIFY</div></div></section>
      <div className="section-head"><div><div className="eyebrow">SYSTEM SNAPSHOT</div><h3>Verification signals</h3></div><span className="muted">Live results appear after a run</span></div>
      <div className="metrics"><article className="metric"><div className="metric-top"><span>LEDGER HIGH-WATER MARK</span><Database size={16}/></div><strong>{result?.initial_report.high_water_mark ?? '—'}</strong><small>Committed transactions</small></article><article className="metric"><div className="metric-top"><span>DETERMINISTIC CHECKS</span><FileCheck2 size={16}/></div><strong>{result?checks.length:'—'}</strong><small>Independent verifier checks</small></article><article className="metric"><div className="metric-top"><span>RECOVERY VERDICT</span><ShieldCheck size={16}/></div><strong className={result?(result.initial_report.passed?'good':'bad'):''}>{result?(result.initial_report.passed?'PASS':'FAIL'):'—'}</strong><small>LLM-independent result</small></article></div>
      <section className="panel"><div className="panel-head"><div><div className="eyebrow">GROUND-TRUTH VALIDATION</div><h3>Verification results</h3></div>{result&&<span className={`status ${result.initial_report.passed?'pass':'fail'}`}>{result.initial_report.passed?'All checks passed':'Recovery not proven'}</span>}</div>{!result?<div className="empty"><div className="empty-icon"><FileCheck2 size={22}/></div><strong>No verification run yet</strong><span>Select a seeded failure above and run the verifier to inspect real checks.</span></div>:<div className="checks">{checks.map(check=><div className="check-row" key={check.name}><div className={`check-icon ${check.passed?'ok':'no'}`}>{check.passed?<CheckCircle2 size={17}/>:<CircleAlert size={17}/>}</div><div className="check-main"><strong>{check.name.replaceAll('_',' ')}</strong><span>{check.detail}</span><code>{check.actual}</code></div><span className={`check-status ${check.passed?'ok-text':'no-text'}`}>{check.passed?'PASS':'FAIL'}</span></div>)}</div>}</section>
      {result&&<section className="panel repair"><div className="panel-head"><div><div className="eyebrow">REPAIR PLANNER</div><h3>Suggested next actions</h3></div><span className="muted">Rule-based fallback</span></div>{result.proposed_repairs.length?result.proposed_repairs.map((repair,i)=><div className="repair-row" key={i}><ArrowUpRight size={17}/><div><strong>{repair.action}</strong><p>{repair.reason}</p></div><span className={repair.requires_human?'needs-human':'safe'}>{repair.requires_human?'HUMAN REQUIRED':'PROPOSED'}</span></div>):<p className="muted">No repair actions required.</p>}<p className="disclaimer">{result.note}</p></section>}
      <footer>RESTOREPROOF <span>DETERMINISTIC VERIFICATION · LOCAL DEMO</span></footer>
    </section>
  </main>;
}
