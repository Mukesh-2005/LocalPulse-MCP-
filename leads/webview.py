"""A single self-contained HTML page to search the leads in a browser. No server, no internet, no AI, no libraries.

Open the file by double-clicking it. Phone numbers are left out unless it was built with them, and a page built with
phone numbers is personal data: keep it private (the data/ folder is already excluded from git).
"""
import html
import json

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Neelankarai leads</title>
<style>
 :root{color-scheme:light dark;--line:#8884;--mut:#777}
 body{font:15px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:0;padding:16px 20px;max-width:1300px}
 h1{font-size:20px;margin:0 0 4px} .note{color:var(--mut);font-size:13px;margin:0 0 12px}
 .bar{display:flex;gap:10px;flex-wrap:wrap;margin:10px 0}
 input,select{font:inherit;padding:7px 9px;border:1px solid var(--line);border-radius:6px;background:transparent;color:inherit}
 #q{flex:1 1 260px} #count{margin:6px 0;color:var(--mut)}
 table{border-collapse:collapse;width:100%} th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
 th{position:sticky;top:0;background:Canvas;font-size:12px;text-transform:uppercase;color:var(--mut)}
 td.n{white-space:nowrap} .why{color:var(--mut);font-size:12.5px} .badge{padding:1px 7px;border-radius:9px;border:1px solid var(--line);font-size:12.5px;white-space:nowrap}
 a{color:inherit}
</style></head><body>
<h1>Neelankarai leads</h1>
<p class="note">__NOTE__</p>
<div class="bar">
 <input id="q" placeholder="Search name, address or type (e.g. dental, biryani, salon)" autofocus>
 <select id="w"><option value="">Any website status</option><option>broken website</option>
  <option>no website found (unverified)</option><option>possible website (needs a look)</option></select>
 <input id="m" type="number" min="0" max="100" placeholder="Min score" style="width:110px">
</div>
<div id="count"></div>
<table><thead><tr><th>#</th><th>Score</th><th>Business</th><th>Type</th><th>Address</th><th>Website</th>__PHONEHEAD__<th>Why this score</th></tr></thead>
<tbody id="rows"></tbody></table>
<script id="d" type="application/json">__DATA__</script>
<script>
const data = JSON.parse(document.getElementById('d').textContent);
const $ = id => document.getElementById(id), SHOW = 200, PHONES = __PHONES__;
function cell(tr, text, cls){ const td = document.createElement('td'); if (cls) td.className = cls; td.textContent = text; tr.appendChild(td); return td; }
function render(){
  const words = $('q').value.toLowerCase().split(/\\s+/).filter(Boolean), w = $('w').value, min = parseFloat($('m').value) || 0;
  const tb = $('rows'); tb.textContent = ''; let n = 0;
  for (const l of data){
    const hay = (l.name + ' ' + (l.address || '') + ' ' + (l.category || '')).toLowerCase();
    if (!words.every(t => hay.includes(t))) continue;
    if (w && l.website !== w) continue;
    if (l.score < min) continue;
    if (++n > SHOW) continue;
    const tr = document.createElement('tr');
    cell(tr, l.rank, 'n'); cell(tr, Math.round(l.score), 'n');
    const b = cell(tr, ''); const a = document.createElement('a'); a.href = l.map; a.target = '_blank'; a.rel = 'noopener'; a.textContent = l.name; b.appendChild(a);
    cell(tr, l.category || ''); cell(tr, l.address || '');
    const ws = cell(tr, ''); const bd = document.createElement('span'); bd.className = 'badge'; bd.textContent = l.website; ws.appendChild(bd);
    if (PHONES) cell(tr, (l.phones || []).join(', '), 'n');
    cell(tr, l.why.slice(0, 4).join('; '), 'why');
    tb.appendChild(tr);
  }
  $('count').textContent = n + ' leads match' + (n > SHOW ? ' (showing the best ' + SHOW + ')' : '');
}
for (const id of ['q', 'w', 'm']) $(id).addEventListener('input', render);
render();
</script></body></html>
"""


def build_html(leads, generated, with_phones=False):
    """`leads` = queries.public_view dicts, best first."""
    payload = json.dumps(leads, ensure_ascii=False).replace("<", "\\u003c")   # no "<" at all: data can never open or close a tag
    note = ("'No website found' means our checker found none; it is not proof. Scores are starting estimates. "
            f"Built {html.escape(generated)}. "
            + ("Contains business phone numbers: keep private." if with_phones else "Phone numbers are not included."))
    return (PAGE.replace("__NOTE__", note).replace("__DATA__", payload)
            .replace("__PHONEHEAD__", "<th>Phone</th>" if with_phones else "")
            .replace("__PHONES__", "true" if with_phones else "false"))
