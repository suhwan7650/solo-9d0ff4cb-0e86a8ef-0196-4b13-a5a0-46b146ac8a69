"""Single-page console for the continuous-scan ``POST /defect-uart`` service."""

DEFECT_INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>连续扫片缺陷串口台 · defect-uart</title>
<style>
  :root { --bg:#0f1420; --panel:#171f2e; --line:#2a3650; --txt:#e6ecf7;
          --muted:#93a1bd; --ok:#3ddc97; --bad:#ff6b6b; --warn:#ffd166;
          --accent:#5aa9ff; --mono:"SFMono-Regular",Consolas,"Liberation Mono",Menlo,monospace; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
         background:var(--bg); color:var(--txt); line-height:1.55; }
  header { padding:22px 28px 14px; border-bottom:1px solid var(--line);
           background:linear-gradient(120deg,#10241f,#0f1420); }
  header h1 { margin:0 0 6px; font-size:22px; }
  header p { margin:2px 0; color:var(--muted); font-size:13px; }
  main { max-width:1240px; margin:0 auto; padding:20px 28px 80px; }
  .card { background:var(--panel); border:1px solid var(--line); border-radius:12px;
          padding:18px 20px; margin:16px 0; }
  .card h2 { font-size:16px; margin:0 0 12px; }
  .row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  button { background:#1d2a44; color:var(--txt); border:1px solid var(--line);
           border-radius:8px; padding:8px 14px; font-size:13px; cursor:pointer; }
  button:hover { border-color:var(--accent); color:#fff; }
  button.primary { background:var(--ok); border-color:var(--ok); color:#08111f;
                   font-weight:700; }
  button.primary:disabled { opacity:.5; cursor:wait; }
  input[type=number],select { background:#0c1220; color:#cfe0ff; border:1px solid var(--line);
            border-radius:8px; padding:8px 10px; font-size:13px; font-family:var(--mono); }
  textarea { width:100%; min-height:220px; background:#0c1220; color:#cfe0ff;
             border:1px solid var(--line); border-radius:8px; padding:12px;
             font-family:var(--mono); font-size:12px; line-height:1.45; resize:vertical; }
  .hint { color:var(--muted); font-size:12px; margin:8px 0 0; }
  pre.wave { background:#0c1220; border:1px solid var(--line); border-radius:8px;
             padding:12px; overflow-x:auto; font-family:var(--mono); font-size:11px;
             line-height:1.35; white-space:pre; }
  .verdict { font-size:17px; font-weight:700; padding:10px 14px; border-radius:8px;
             display:inline-block; margin-bottom:12px; }
  .verdict.pass { background:rgba(61,220,151,.12); color:var(--ok); border:1px solid var(--ok); }
  .verdict.fail { background:rgba(255,107,107,.12); color:var(--bad); border:1px solid var(--bad); }
  table { border-collapse:collapse; width:100%; font-size:13px; }
  th,td { text-align:left; padding:6px 10px; border-bottom:1px solid var(--line); vertical-align:top; }
  th { color:var(--muted); font-weight:600; }
  .ok-yes { color:var(--ok); } .ok-no { color:var(--bad); font-weight:700; }
  .muted { color:var(--muted); }
  .grid2 { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
  @media (max-width:860px){ .grid2{ grid-template-columns:1fr; } }
  details { margin-top:10px; }
  summary { cursor:pointer; color:var(--accent); font-size:13px; }
  pre.json { max-height:380px; overflow:auto; background:#0c1220; border:1px solid var(--line);
             border-radius:8px; padding:12px; font-family:var(--mono); font-size:12px; }
  code.curl { display:block; background:#0c1220; border:1px solid var(--line); border-radius:8px;
              padding:10px 12px; font-family:var(--mono); font-size:12px; overflow-x:auto; }
  .tag { display:inline-block; font-size:11px; padding:1px 8px; border-radius:999px;
         border:1px solid var(--line); color:var(--muted); margin-left:6px; }
  a.nav { color:var(--accent); text-decoration:none; font-size:13px; }
  .bytes { font-family:var(--mono); }
  .bytechip { display:inline-block; min-width:46px; text-align:center; margin:2px;
              padding:3px 8px; border-radius:6px; background:#0c1220; border:1px solid var(--line);
              font-family:var(--mono); font-size:12px; }
  .bytechip.inv { border-color:var(--warn); color:var(--warn); }
</style>
</head>
<body>
<header>
  <div class="row" style="justify-content:space-between;align-items:flex-start">
    <div>
      <h1>连续扫片 · 亮斑串口上报检修台 <span class="tag">defect_uart.v</span>
        <span class="tag">POST /defect-uart</span></h1>
      <p>逐拍提交主/备钟、行请求、8 位像素与 CTS（阈值 1～254），返回逐拍
        <code>ready</code> / <code>shift_clk</code> / <code>line_done</code> / <code>tx</code>
        以及实际发出的完整字节。电路为可综合、无锁存器 Verilog，缓冲至多 18 字节。</p>
      <p>规则：请求与就绪同高开新行；读行中或余量不足 9 字节拉低就绪；含 255 整行作废只发 0x00；
        全低于阈值不发；否则发低位为首列的掩码与按序达标像素；UART 每比特 2 拍、CTS 同拍开门。</p>
    </div>
    <a class="nav" href="/">← 原 /read-line 单行检修台</a>
  </div>
</header>
<main>
  <section class="card">
    <h2>1. 选择连续扫片场景（自动填充请求）</h2>
    <div class="row" id="scenario-buttons"></div>
    <p class="hint">也可直接粘贴自己采集的 JSON；阈值可用右侧输入框统一覆盖。</p>
    <div class="row" style="margin-top:10px">
      <label class="muted" for="threshold">阈值 threshold (1–254)</label>
      <input id="threshold" type="number" min="1" max="254" value="50" style="width:110px">
      <label class="muted" for="engine">仿真后端</label>
      <select id="engine">
        <option value="auto">auto（有 iverilog 用真实 Verilog）</option>
        <option value="verilog">verilog（强制 Icarus）</option>
        <option value="python">python（周期孪生模型）</option>
      </select>
    </div>
  </section>

  <section class="card">
    <h2>2. 请求 JSON</h2>
    <textarea id="payload" spellcheck="false"></textarea>
    <div class="row" style="margin-top:12px">
      <button class="primary" id="submit">提交 POST /defect-uart</button>
      <button id="format">格式化 JSON</button>
      <span class="muted" id="engine-note"></span>
    </div>
    <p class="hint">curl 示例：</p>
    <code class="curl">curl -s -X POST http://localhost:8000/defect-uart -H 'Content-Type: application/json' -d @payload_defect_basic.json</code>
  </section>

  <section class="card" id="result-card" style="display:none">
    <h2>3. 仿真结果与逐条判定</h2>
    <div id="verdict"></div>
    <div class="grid2">
      <div>
        <table id="checks-table"><thead><tr><th>检查项</th><th>结果</th></tr></thead><tbody></tbody></table>
      </div>
      <div>
        <table id="summary-table"><tbody></tbody></table>
      </div>
    </div>

    <h2 style="margin-top:18px">发出的完整字节（tx 解码）</h2>
    <div id="bytes-chips"></div>
    <table id="bytes-table" style="margin-top:8px"><thead>
      <tr><th>#</th><th>起始拍</th><th>字节(hex)</th><th>字节(dec)</th><th>来源行/报告</th></tr>
    </thead><tbody></tbody></table>

    <h2 style="margin-top:18px">各行报告</h2>
    <table id="lines-table"><thead><tr>
      <th>行</th><th>接受拍</th><th>完成拍</th><th>钟源</th><th>采样像素</th>
      <th>掩码</th><th>达标像素</th><th>入队字节</th>
    </tr></thead><tbody></tbody></table>

    <h2 style="margin-top:18px">逐拍波形</h2>
    <pre class="wave" id="wave"></pre>

    <h2 style="margin-top:18px">事件序列</h2>
    <table id="events-table"><thead><tr><th>拍</th><th>事件</th><th>详情</th></tr></thead><tbody></tbody></table>
    <details><summary>完整 JSON 响应</summary><pre class="json" id="raw-json"></pre></details>
  </section>
</main>

<script>
const $ = (id) => document.getElementById(id);
const WAVE_CH = [
  ['main_clk',  '主钟 main  '],
  ['backup_clk','备钟 backup'],
  ['line_req',  '行请求 req '],
  ['ready',     '就绪 ready '],
  ['shift_clk', '移位 shift'],
  ['line_done', '完成 done '],
  ['tx',        '串口 tx    '],
];
const CHECK_LABELS = {
  trace_lengths_match_inputs: '四条输出与输入等长',
  outputs_are_binary: '输出均为 0/1（无 X）',
  buffer_occupancy_within_18: '缓冲占用始终 ≤ 18 字节',
  reset_clears_line_buffer_and_uart: '复位清在途行/缓冲，ready=tx=1',
  ready_low_while_reading_or_under_9_free: '就绪规则：读行中或余量<9 拉低',
  request_ready_handshake_starts_lines: '请求与就绪同拍握手开新行',
  all_accepted_lines_completed: '所有被接受的行在窗口内读完 8 像素',
  eight_pulses_per_line_width2_aligned: '每行 8 个移位脉冲、宽 2 拍且对齐钟沿',
  line_done_one_beat_per_line: 'line_done 每行恰一个拍',
  no_stray_shift_pulses: '无多余移位脉冲',
  clock_switch_deadline_and_sticky_backup: '停判换钟期限 + 判停后粘滞备钟至复位',
  pixel_threshold_mask_encoding: '255 作废 / 阈值比较 / 掩码位序正确',
  report_bytes_match_uart_stream: '行报告拼接 == tx 发出字节（含 FIFO 顺序）',
  uart_2beat_frames_lsb_first_stop: 'UART：2 拍/比特、低位在前、停止位',
  cts_gates_start_only: 'CTS 同拍才发起始位，帧内拉低不中断',
  verilog_python_traces_agree: 'Verilog 与 Python 逐拍一致（无 engine_mismatch）'
};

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
function esc(x){ return String(x).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }

async function loadScenarios(){
  try {
    const r = await fetch('/defect-examples');
    const data = await r.json();
    const box = $('scenario-buttons');
    box.innerHTML = '';
    for (const s of (data.scenarios || [])){
      const b = document.createElement('button');
      b.textContent = s.name;
      b.title = s.description || '';
      b.addEventListener('click', () => loadScenario(s.name));
      box.appendChild(b);
    }
  } catch(e){ /* ignore */ }
}
function loadScenario(name){
  fetch('/defect-examples/' + encodeURIComponent(name)).then(r => r.json()).then(body => {
    const req = {threshold: body.threshold, main_clk: body.main_clk,
      backup_clk: body.backup_clk, line_req: body.line_req,
      pixels: body.pixels, cts: body.cts};
    $('payload').value = JSON.stringify(req, null, 2);
    $('threshold').value = body.threshold;
  }).catch(e => alert('加载场景失败: ' + e));
}
$('format').addEventListener('click', () => {
  try { $('payload').value = JSON.stringify(JSON.parse($('payload').value), null, 2); }
  catch(e){ alert('JSON 解析失败: ' + e.message); }
});

function render(resp){
  const n = resp.beats;
  const a = resp.analysis || {};
  $('verdict').className = 'verdict ' + (resp.ok ? 'pass' : 'fail');
  $('verdict').textContent = resp.ok
    ? '判定通过：握手/就绪、8 像素移位与换钟、掩码编码、18 字节缓冲、UART 帧与 CTS 全部符合规格，共发出 '
      + (resp.tx_bytes.length) + ' 字节。'
    : '发现规格违例：' + ((a.violations || []).join('；') || '见检查项');

  const tb = $('checks-table').querySelector('tbody'); tb.innerHTML = '';
  for (const [k, v] of Object.entries(a.checks || {})){
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>' + esc(CHECK_LABELS[k] || k) + '</td>'
      + '<td class="' + (v ? 'ok-yes">通过 ✓' : 'ok-no">不通过 ✗') + '</td>';
    tb.appendChild(tr);
  }

  const c = a.counts || {};
  const rows = [
    ['仿真引擎', resp.engine],
    ['阈值 threshold', resp.threshold],
    ['序列拍数', n],
    ['接受 / 完成行', (c.accepted_lines ?? '—') + ' / ' + (c.completed_lines ?? '—')],
    ['移位上升沿总数', c.shift_rising_edges ?? '—'],
    ['line_done 拍', JSON.stringify(c.line_done_beats || [])],
    ['UART 完整帧', c.uart_frames ?? '—'],
    ['发出字节数', c.tx_byte_count ?? resp.tx_bytes.length],
    ['缓冲峰值占用', (c.peak_buffer_occupancy ?? '—') + ' / 18'],
    ['ready 低电平拍数', c.ready_low_beats ?? '—'],
    ['帧起始拍', JSON.stringify(c.frame_starts || [])],
  ];
  $('summary-table').querySelector('tbody').innerHTML =
    rows.map(r => '<tr><th>' + esc(r[0]) + '</th><td>' + esc(r[1]) + '</td></tr>').join('');

  // bytes chips + table
  const chips = $('bytes-chips'); chips.innerHTML = '';
  const bt = $('bytes-table').querySelector('tbody'); bt.innerHTML = '';
  const frames = resp.frames || [];
  const lineOfByte = {};
  let cursor = 0;
  for (const ln of (resp.lines || [])){
    for (let j=0;j<(ln.message||[]).length;j++){ lineOfByte[cursor++] = '行#' + ln.index + (j===0 ? ' 掩码' : ' 像素'); }
  }
  (resp.tx_bytes || []).forEach((b, i) => {
    const chip = document.createElement('span');
    chip.className = 'bytechip' + (b === 0 && (resp.lines||[]).some(l => l.invalid_255 && l.message && l.message[0]===0) ? ' inv' : '');
    chip.textContent = '0x' + b.toString(16).padStart(2,'0').toUpperCase();
    chip.title = 'dec=' + b;
    chips.appendChild(chip);
    const fr = frames[i] || {};
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>' + i + '</td><td>' + (fr.start_beat ?? '—') + '</td>'
      + '<td class="bytes">0x' + b.toString(16).padStart(2,'0').toUpperCase() + '</td>'
      + '<td>' + b + '</td><td class="muted">' + esc(lineOfByte[i] || '—') + '</td>';
    bt.appendChild(tr);
  });
  if (!resp.tx_bytes.length){
    chips.innerHTML = '<span class="muted">无完整字节发出（所有行均全低于阈值，或窗口在帧结束前截断）。</span>';
  }

  // lines table
  const lt = $('lines-table').querySelector('tbody'); lt.innerHTML = '';
  for (const ln of (resp.lines || [])){
    const src = (ln.sources||[]).map(s => s==='main' ? '主' : '备').join('');
    const msgHex = (ln.message||[]).map(b => '0x'+b.toString(16).padStart(2,'0').toUpperCase()).join(' ');
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>#' + ln.index + '</td><td>' + ln.accept_beat + '</td><td>' + (ln.done_beat ?? '—') + '</td>'
      + '<td class="muted">' + esc(src) + '</td><td class="bytes">' + esc((ln.pixels||[]).join(',')) + '</td>'
      + '<td>' + (ln.mask_hex ?? '—') + (ln.invalid_255 ? ' <span class="tag" style="border-color:var(--warn);color:var(--warn)">255作废</span>' : '') + '</td>'
      + '<td class="bytes">' + esc((ln.qualifying||[]).join(',')) + '</td>'
      + '<td class="bytes">' + esc(msgHex || '（无字节）') + '</td>';
    lt.appendChild(tr);
  }

  // wave
  const shiftMarks = new Set((a.pulse_detail||[]).map(p => p.rise));
  const doneMarks = new Set(c.line_done_beats || []);
  const txMarks = new Set((c.frame_starts || []));
  let out = ruler(n) + '\n';
  for (const [key, label] of WAVE_CH){
    const arr = resp[key] || [];
    let marks = null;
    if (key==='shift_clk') marks = shiftMarks;
    if (key==='line_done') marks = doneMarks;
    if (key==='tx') marks = txMarks;
    out += waveRow(label, arr, marks) + '\n';
  }
  out += '\n图例: █=高 ·=低 ▓/▒=关键沿（移位上升沿、done 拍、UART 帧起始）';
  $('wave').textContent = out;

  // events
  const et = $('events-table').querySelector('tbody'); et.innerHTML = '';
  for (const e of (resp.events || [])){
    const detail = Object.entries(e).filter(([k]) => !['beat','type'].includes(k))
      .map(([k,v]) => k+'=' + (typeof v === 'object' ? JSON.stringify(v) : v)).join('  ');
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>' + e.beat + '</td><td>' + esc(e.type) + '</td><td class="muted bytes">' + esc(detail) + '</td>';
    et.appendChild(tr);
  }
  $('raw-json').textContent = JSON.stringify(resp, null, 2);
}

async function submit(){
  const btn = $('submit'); btn.disabled = true; btn.textContent = '仿真中…';
  $('engine-note').textContent = '';
  try {
    let body;
    try { body = JSON.parse($('payload').value); }
    catch(e){ throw new Error('请求 JSON 解析失败: ' + e.message); }
    const t = parseInt($('threshold').value, 10);
    if (!Number.isInteger(t) || t < 1 || t > 254){
      throw new Error('阈值必须是 1～254 的整数（255 保留为无效像素标记）');
    }
    body.threshold = t;
    body.engine = $('engine').value;
    const t0 = performance.now();
    const r = await fetch('/defect-uart', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
    const resp = await r.json();
    const ms = Math.round(performance.now() - t0);
    $('result-card').style.display = 'block';
    if (!r.ok){
      $('verdict').className = 'verdict fail';
      $('verdict').textContent = '请求被拒绝 (HTTP ' + r.status + '): ' + (resp.error && resp.error.message || JSON.stringify(resp));
      $('raw-json').textContent = JSON.stringify(resp, null, 2);
      return;
    }
    render(resp);
    $('engine-note').textContent = '引擎: ' + resp.engine + ' · 耗时 ' + ms + ' ms';
    $('result-card').scrollIntoView({behavior:'smooth', block:'start'});
  } catch(e){
    $('result-card').style.display = 'block';
    $('verdict').className = 'verdict fail';
    $('verdict').textContent = '请求失败: ' + e.message;
  } finally {
    btn.disabled = false; btn.textContent = '提交 POST /defect-uart';
  }
}
$('submit').addEventListener('click', submit);
loadScenarios();
loadScenario('defect_basic');
</script>
</body>
</html>
"""
