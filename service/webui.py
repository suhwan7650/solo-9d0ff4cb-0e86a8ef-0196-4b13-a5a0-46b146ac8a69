"""Single-page inspection console served at ``GET /``."""

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>线阵读行检修台 · read-line</title>
<style>
  :root { --bg:#0f1420; --panel:#171f2e; --line:#2a3650; --txt:#e6ecf7;
          --muted:#93a1bd; --ok:#3ddc97; --bad:#ff6b6b; --warn:#ffd166;
          --accent:#5aa9ff; --mono:"SFMono-Regular",Consolas,"Liberation Mono",Menlo,monospace; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
         background:var(--bg); color:var(--txt); line-height:1.55; }
  header { padding:22px 28px 14px; border-bottom:1px solid var(--line);
           background:linear-gradient(120deg,#14203a,#0f1420); }
  header h1 { margin:0 0 6px; font-size:22px; }
  header p { margin:2px 0; color:var(--muted); font-size:13px; }
  main { max-width:1180px; margin:0 auto; padding:20px 28px 60px; }
  .card { background:var(--panel); border:1px solid var(--line); border-radius:12px;
          padding:18px 20px; margin:16px 0; }
  .card h2 { font-size:16px; margin:0 0 12px; }
  .row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  button { background:#1d2a44; color:var(--txt); border:1px solid var(--line);
           border-radius:8px; padding:8px 14px; font-size:13px; cursor:pointer; }
  button:hover { border-color:var(--accent); color:#fff; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#08111f;
                    font-weight:600; }
  button.primary:disabled { opacity:.5; cursor:wait; }
  textarea { width:100%; min-height:210px; background:#0c1220; color:#cfe0ff;
             border:1px solid var(--line); border-radius:8px; padding:12px;
             font-family:var(--mono); font-size:12px; line-height:1.45; resize:vertical; }
  .hint { color:var(--muted); font-size:12px; margin:8px 0 0; }
  pre.wave { background:#0c1220; border:1px solid var(--line); border-radius:8px;
             padding:12px; overflow-x:auto; font-family:var(--mono); font-size:12px;
             line-height:1.35; white-space:pre; }
  .verdict { font-size:17px; font-weight:700; padding:10px 14px; border-radius:8px;
             display:inline-block; margin-bottom:12px; }
  .verdict.pass { background:rgba(61,220,151,.12); color:var(--ok); border:1px solid var(--ok); }
  .verdict.fail { background:rgba(255,107,107,.12); color:var(--bad); border:1px solid var(--bad); }
  table { border-collapse:collapse; width:100%; font-size:13px; }
  th,td { text-align:left; padding:6px 10px; border-bottom:1px solid var(--line); }
  th { color:var(--muted); font-weight:600; }
  .ok-yes { color:var(--ok); } .ok-no { color:var(--bad); font-weight:700; }
  .muted { color:var(--muted); }
  .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:860px){ .grid2{ grid-template-columns:1fr; } }
  details { margin-top:10px; }
  summary { cursor:pointer; color:var(--accent); font-size:13px; }
  pre.json { max-height:360px; overflow:auto; background:#0c1220; border:1px solid var(--line);
             border-radius:8px; padding:12px; font-family:var(--mono); font-size:12px; }
  code.curl { display:block; background:#0c1220; border:1px solid var(--line); border-radius:8px;
              padding:10px 12px; font-family:var(--mono); font-size:12px; overflow-x:auto; }
  .tag { display:inline-block; font-size:11px; padding:1px 8px; border-radius:999px;
         border:1px solid var(--line); color:var(--muted); margin-left:6px; }
</style>
</head>
<body>
<a href="/defect" style="position:fixed;right:18px;bottom:18px;z-index:99;background:#5aa9ff;color:#08111f;text-decoration:none;font:600 13px/1.4 -apple-system,'Segoe UI',sans-serif;padding:10px 16px;border-radius:999px;box-shadow:0 6px 20px rgba(0,0,0,.4)">连续扫片缺陷串口台 → /defect-uart</a>
<header>
  <h1>线阵检修台 · 读行模块仿真服务 <span class="tag">read_line.v</span></h1>
  <p>每次试读 8 个像素：提交一次读行脉冲与同一监测时钟下采到的主/备钟电平序列，服务返回模块逐拍仿真的 <code>shift_clk</code> 与 <code>line_done</code>。</p>
  <p>重点验证：主钟在行内停高 / 停低时换备钟，是否恰好读满 8 个像素（不多读、不少读）。</p>
</header>
<main>
  <section class="card">
    <h2>1. 选择检修场景（自动填充请求）</h2>
    <div class="row" id="scenario-buttons">
      <button data-scenario="normal_main">全程主钟</button>
      <button data-scenario="main_stop_high">主钟停高</button>
      <button data-scenario="main_stop_low">主钟停低</button>
      <button data-scenario="main_stop_high_early">停高(仅2脉冲)</button>
      <button data-scenario="main_stop_low_late">停低(6脉冲后)</button>
      <button data-scenario="main_never_rises">主钟始终低</button>
    </div>
    <p class="hint">也可以直接粘贴自己采集的 JSON：字段 <code>main_clk</code>、<code>backup_clk</code> 为 0/1 逐拍序列，<code>read_req</code> 为读行脉冲序列（可省略，默认第 1 拍一个脉冲）。</p>
  </section>

  <section class="card">
    <h2>2. 请求 JSON</h2>
    <textarea id="payload" spellcheck="false"></textarea>
    <div class="row" style="margin-top:12px">
      <button class="primary" id="submit">提交 POST /read-line</button>
      <button id="format">格式化 JSON</button>
      <span class="muted" id="engine-note"></span>
    </div>
    <p class="hint">curl 示例：</p>
    <code class="curl">curl -s -X POST http://localhost:8000/read-line -H 'Content-Type: application/json' -d @payload.json</code>
  </section>

  <section class="card" id="result-card" style="display:none">
    <h2>3. 仿真结果与检修判定</h2>
    <div id="verdict"></div>
    <div class="grid2">
      <div>
        <table id="checks-table"><thead><tr><th>检查项</th><th>结果</th></tr></thead><tbody></tbody></table>
      </div>
      <div>
        <table id="summary-table"><tbody></tbody></table>
      </div>
    </div>
    <h2 style="margin-top:18px">逐拍波形</h2>
    <pre class="wave" id="wave"></pre>
    <h2 style="margin-top:18px">事件序列</h2>
    <table id="events-table"><thead><tr><th>拍</th><th>事件</th><th>来源/像素</th><th>说明</th></tr></thead><tbody></tbody></table>
    <details><summary>完整 JSON 响应</summary><pre class="json" id="raw-json"></pre></details>
  </section>
</main>

<script>
const $ = (id) => document.getElementById(id);
const WAVE_CH = {main_clk:'主钟 main  ', backup_clk:'备钟 backup', shift_clk:'移位 shift', line_done:'完成 done '};

function loadScenario(name){
  fetch('/examples/' + encodeURIComponent(name)).then(r => r.json()).then(body => {
    $('payload').value = JSON.stringify(body, null, 2);
  }).catch(e => alert('加载场景失败: ' + e));
}
document.querySelectorAll('#scenario-buttons button').forEach(btn => {
  btn.addEventListener('click', () => loadScenario(btn.dataset.scenario));
});
$('format').addEventListener('click', () => {
  try { $('payload').value = JSON.stringify(JSON.parse($('payload').value), null, 2); }
  catch(e){ alert('JSON 解析失败: ' + e.message); }
});

function ruler(n){
  let tens = '', ones = '';
  for (let i=0;i<n;i++){ tens += (i%10===0) ? String(Math.floor(i/10)%10) : ' ';
                       ones += (i%10===0) ? '0' : String(i%10); }
  return '拍索引  ' + tens + '\n          ' + ones;
}
function waveRow(label, arr, marks){
  let s = label + ' ';
  for (let i=0;i<arr.length;i++){
    let ch = arr[i] ? '█' : '·';
    if (marks && marks.has(i)) ch = arr[i] ? '▓' : '▒';
    s += ch;
  }
  return s;
}
function renderWave(resp){
  const n = resp.beats;
  const pulses = resp.analysis.pulses || [];
  const riseMarks = new Set(pulses.map(p => p.rise));
  const doneMarks = new Set((resp.analysis.counts.line_done_beats || []));
  let out = ruler(n) + '\n';
  out += waveRow(WAVE_CH.main_clk, resp.main_clk) + '\n';
  out += waveRow(WAVE_CH.backup_clk, resp.backup_clk) + '\n';
  out += waveRow(WAVE_CH.shift_clk, resp.shift_clk, riseMarks) + '\n';
  out += waveRow(WAVE_CH.line_done, resp.line_done, doneMarks) + '\n';
  out += '\n图例: █=高电平 ·=低电平 ▓/▒=关键沿/完成拍（移位上升沿、done 拍）';
  $('wave').textContent = out;
}
function renderChecks(resp){
  const tb = $('checks-table').querySelector('tbody');
  tb.innerHTML = '';
  const labels = {
    exactly_eight_shift_pulses: '移位脉冲恰为 8 个（无多读/少读）',
    pulse_widths_at_least_two_beats: '每个脉冲高/低电平各 ≥ 2 拍',
    rise_aligned_to_clock_source: '移位上升沿与所用钟源上升沿同拍',
    first_rise_after_request: '首个移位沿在读行请求之后',
    source_counts_sum_to_eight: '主+备移位脉冲数合计 = 8',
    switch_within_second_backup_rise: '判停后最迟第二个备钟上升沿换钟',
    line_done_exactly_one_beat: 'line_done 仅拉高一个拍',
    done_on_eighth_pulse_fall: 'done 与第 8 脉冲落下同拍',
    shift_low_after_done: '完成后 shift_clk 保持低',
    trace_length_matches_inputs: '输出逐拍长度与输入一致'
  };
  for (const [k, v] of Object.entries(resp.analysis.checks)){
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>' + (labels[k] || k) + '</td>' +
      '<td class="' + (v ? 'ok-yes">通过 ✓' : 'ok-no">不通过 ✗') + '</td>';
    tb.appendChild(tr);
  }
  const st = resp.analysis.switch || {};
  const rows = [
    ['仿真引擎', resp.engine],
    ['序列拍数', resp.beats],
    ['主钟判停拍', st.module_stop_beat ?? '—（全程未判停/行内未停）'],
    ['主钟脉冲数', resp.analysis.counts.main_pulses],
    ['备钟脉冲数', resp.analysis.counts.backup_pulses],
    ['首个备钟移位拍', st.first_backup_shift_beat ?? '—'],
    ['判停后第 2 个备钟上升沿', st.second_backup_rise_after_stop ?? '—'],
    ['line_done 拍', resp.analysis.counts.done_beat ?? '—']
  ];
  const sb = $('summary-table').querySelector('tbody');
  sb.innerHTML = rows.map(r => '<tr><th>' + r[0] + '</th><td>' + r[1] + '</td></tr>').join('');
}
function renderEvents(resp){
  const tb = $('events-table').querySelector('tbody');
  tb.innerHTML = '';
  for (const e of (resp.events || [])){
    const tr = document.createElement('tr');
    const src = e.source ? (e.source === 'main' ? '主钟' : '备钟') : '';
    tr.innerHTML = '<td>' + e.beat + '</td><td>' + e.type + '</td>' +
      '<td>' + (src || '') + (e.pixel ? ' #' + e.pixel : '') + '</td>' +
      '<td class="muted">' + (e.note || '') + '</td>';
    tb.appendChild(tr);
  }
}
async function submit(){
  const btn = $('submit'); btn.disabled = true; btn.textContent = '仿真中…';
  $('engine-note').textContent = '';
  try {
    let body;
    try { body = JSON.parse($('payload').value); }
    catch(e){ throw new Error('请求 JSON 解析失败: ' + e.message); }
    const t0 = performance.now();
    const r = await fetch('/read-line', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    const resp = await r.json();
    const ms = Math.round(performance.now() - t0);
    if (!r.ok){
      $('result-card').style.display = 'block';
      $('verdict').className = 'verdict fail';
      $('verdict').textContent = '请求被拒绝 (HTTP ' + r.status + '): ' + (resp.error && resp.error.message || JSON.stringify(resp));
      return;
    }
    $('result-card').style.display = 'block';
    const ok = resp.analysis.ok;
    $('verdict').className = 'verdict ' + (ok ? 'pass' : 'fail');
    $('verdict').textContent = ok
      ? '检修结论：8 个像素完整读取，换钟无多读/少读，全部时序约束通过。'
      : '检修结论：发现时序违例：' + (resp.analysis.violations || []).join('；');
    renderChecks(resp); renderWave(resp); renderEvents(resp);
    $('raw-json').textContent = JSON.stringify(resp, null, 2);
    $('engine-note').textContent = '引擎: ' + resp.engine + ' · 耗时 ' + ms + ' ms';
    $('result-card').scrollIntoView({behavior:'smooth', block:'start'});
  } catch(e){
    $('result-card').style.display = 'block';
    $('verdict').className = 'verdict fail';
    $('verdict').textContent = '请求失败: ' + e.message;
  } finally {
    btn.disabled = false; btn.textContent = '提交 POST /read-line';
  }
}
$('submit').addEventListener('click', submit);
// 页面打开后自动载入“主钟停高”示例，方便直接提交。
loadScenario('main_stop_high');
</script>
</body>
</html>
"""
