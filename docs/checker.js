// Parlay checker: build a parlay from tonight's players and see what could sink it before placing it.
// Reads the slate already on the page plus docs/data/checker.json (Kalshi asks, written by scripts/nightly.py).
(function () {
  var NAMES = { PTS: 'points', REB: 'rebounds', AST: 'assists', '3PM': 'threes' };
  // Share of players finishing under 80% of projected minutes, Nov 12 to Dec 29, 2026 (4,575 player-games).
  var MIN_LOW = 24, MIN_MID = 28, SHORT = { low: 0.27, mid: 0.16, ok: 0.09 };
  var FEE = 0.07, COMBO_EXTRA = 1.05, MAX_ABOVE = 2;

  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function pct(v) { return Math.round(v * 100) + '%'; }
  function cents(v) { return (v * 100 < 10 ? (v * 100).toFixed(1) : Math.round(v * 100)) + '¢'; }
  function withFee(p) { return p + FEE * p * (1 - p); }

  function index(D) {
    var by = {};
    (D.games || []).forEach(function (g) { g.teams.forEach(function (t) { t.players.forEach(function (p) { by[p.id] = { p: p, gid: g.game_id, tag: g.tag, locked: g.locked }; }); }); });
    return by;
  }
  function minutesRisk(m) { return m < MIN_LOW ? 'low' : (m < MIN_MID ? 'mid' : 'ok'); }
  function checkLeg(leg, by, prices) {
    var e = by[leg.id]; if (!e) return null;
    var s = e.p.stats[leg.stat]; if (!s) return null;
    var a = prices && prices[leg.id] && prices[leg.id][leg.stat] ? prices[leg.id][leg.stat][leg.line] : null;
    var bf = s.loss_floor != null ? s.loss_floor : s.blowout_floor;
    return { id: leg.id, stat: leg.stat, line: leg.line, name: e.p.name, team: e.p.team, opp: e.p.opp, gid: e.gid, tag: e.tag, locked: !!e.locked, gtd: !!e.p.gtd, back: e.p.back || null, b2b: e.p.b2b || null, limit: e.p.limit || '',
      min: e.p.min, expected: s.expected, floor: s.floor, blowFloor: bf, above: leg.line > s.floor, overExpected: leg.line > s.expected,
      risk: minutesRisk(e.p.min), ask: a == null ? null : a };
  }
  // sat at least 2 second nights of back-to-backs, and at least half of his chances
  function mayRest(l) { return !!(l.b2b && l.b2b[0] >= 2 && l.b2b[0] * 2 >= l.b2b[1]); }
  function likelyRest(l) { return mayRest(l) && l.b2b[0] === l.b2b[1]; }
  function shaky(l) { return l.risk !== 'ok' || l.gtd || !!l.back || mayRest(l) || !!l.limit; }
  // quoted: the price Kalshi shows for the whole parlay, 0 to 1, or null
  function checkParlay(legs, quoted) {
    var above = legs.filter(function (l) { return l.above; }), priced = legs.length > 0 && legs.every(function (l) { return l.ask != null; });
    var product = priced ? legs.reduce(function (m, l) { return m * l.ask; }, 1) : null;
    var est = product == null ? null : Math.min(0.99, legs.length > 1 ? product * COMBO_EXTRA : product);
    var price = quoted != null ? quoted : est;
    var cost = price == null ? null : withFee(price);
    // riskiest leg: the lowest price when all are priced, otherwise the line furthest up its projection
    var worst = legs.slice().sort(function (x, y) { return priced ? x.ask - y.ask : (y.line / Math.max(0.1, y.expected)) - (x.line / Math.max(0.1, x.expected)); })[0] || null;
    return { n: legs.length, above: above.length, tooMany: above.length > MAX_ABOVE, minutes: legs.filter(shaky),
      product: product, price: price, isEstimate: quoted == null, cost: cost, payout: cost ? 1 / cost : null,
      extra: cost != null && product ? cost / product - 1 : null, worst: legs.length > 1 ? worst : null };
  }

  function section() {
    return '<section id="checker"><div class="eyebrow">Parlay checker</div>' +
      '<p class="lead" style="margin-bottom:12px">Add your legs before you place a parlay. It flags lines above the floor, players whose minutes are less certain, and what the parlay costs on top of its legs.</p>' +
      '<div class="controls"><input id="ck-name" list="ck-list" type="search" placeholder="Player" aria-label="Player" autocomplete="off"><datalist id="ck-list"></datalist>' +
      '<select id="ck-stat" aria-label="Stat"><option value="PTS">Points</option><option value="REB">Rebounds</option><option value="AST">Assists</option><option value="3PM">Threes</option></select>' +
      '<select id="ck-line" aria-label="Line"><option value="">Line</option></select><button type="button" class="tgl" id="ck-add">Add leg</button></div>' +
      '<p class="ck-msg" id="ck-msg" role="status"></p><div id="ck-out"></div></section>';
  }

  function init(D, C, LU) {
    var $ = function (i) { return document.getElementById(i); }; if (!$('ck-name')) return;
    var by = index(D), fresh = C && C.date === D.date, prices = fresh ? C.prices : null, key = 'nba-checker-' + D.date, legs = [], quoted = null, label = {};
    try { legs = JSON.parse(localStorage.getItem(key) || '[]').filter(function (l) { return checkLeg(l, by, prices); }); } catch (e) { legs = []; }
    Object.keys(by).map(function (id) { return { id: id, t: by[id].p.name + ' (' + by[id].p.team + ')' }; }).sort(function (a, b) { return a.t < b.t ? -1 : 1; })
      .forEach(function (x) { label[x.t.toLowerCase()] = x.id; var o = document.createElement('option'); o.value = x.t; $('ck-list').appendChild(o); });
    function find(v) {
      v = v.trim().toLowerCase(); if (!v) return null; if (label[v]) return label[v];
      var m = Object.keys(label).filter(function (k) { return k.indexOf(v) >= 0; }); return m.length === 1 ? label[m[0]] : null;
    }
    function save() { try { localStorage.setItem(key, JSON.stringify(legs)); } catch (e) {} }
    function lines() {
      var id = find($('ck-name').value), st = $('ck-stat').value, sel = $('ck-line'), keep = sel.value, out = [];
      if (id) {
        var a = prices && prices[id] && prices[id][st];
        if (a) out = Object.keys(a).map(Number).sort(function (x, y) { return x - y; });
        else for (var i = 1, top = Math.ceil(by[id].p.stats[st].expected * 1.6) + 1; i <= top; i++) out.push(i);
      }
      sel.innerHTML = '<option value="">Line</option>' + out.map(function (n) { return '<option value="' + n + '">' + n + '+' + (a ? ' · ' + cents(a[n]) : '') + '</option>'; }).join('');
      if (out.indexOf(+keep) >= 0) sel.value = keep;
    }
    function legRow(l, i) {
      var f = [];
      if (l.gtd) f.push('<span class="ck bad">Questionable tonight</span>');
      if (l.back) f.push('<span class="ck bad">Game ' + l.back.game + ' back after missing ' + l.back.missed + '</span>');
      if (mayRest(l)) f.push('<span class="ck ' + (likelyRest(l) ? 'bad">Likely to rest' : 'warn">Might rest') + ': sat ' + l.b2b[0] + ' of ' + l.b2b[1] + ' second nights</span>');
      if (l.limit) f.push('<span class="ck bad">Minutes limit reported</span>');
      if (l.overExpected) f.push('<span class="ck bad">Above his projection of ' + l.expected + '</span>');
      else if (l.above) f.push('<span class="ck warn">Above his floor of ' + l.floor + '</span>');
      else f.push('<span class="ck good">At or below his floor of ' + l.floor + '</span>');
      if (l.risk !== 'ok') f.push('<span class="ck ' + (l.risk === 'low' ? 'bad' : 'warn') + '">Shaky minutes</span>');
      if (l.tag === 'High') f.push('<span class="ck warn">High blowout risk</span>');
      if (l.locked) f.push('<span class="ck warn">Game started</span>');
      return '<div class="tg ck-leg"><div class="g">' + esc(l.name) + ' <span class="date">' + esc(l.team) + ' vs ' + esc(l.opp) + '</span> ' + l.line + '+ ' + NAMES[l.stat] +
        '<button type="button" class="ck-x" data-i="' + i + '" aria-label="Remove ' + esc(l.name) + '">Remove</button></div>' +
        '<div class="m">' + l.min + ' min projected · projection ' + l.expected + ' · floor ' + l.floor + ' · blowout floor ' + l.blowFloor + ' · Kalshi ' + (l.ask == null ? 'no price' : cents(l.ask)) + '</div><div class="ck-flags">' + f.join('') + '</div></div>';
    }
    function row(k, title, text) { return '<div class="ck-row"><span class="ck ' + k + '">' + title + '</span><span>' + text + '</span></div>'; }
    function summary(ls) {
      var r = checkParlay(ls, quoted), o = [];
      o.push(row(r.tooMany ? 'bad' : (r.above ? 'warn' : 'good'), r.above + ' above floor', r.tooMany ? 'More than ' + MAX_ABOVE + ' legs need better than a safe night. Lower a line or drop a leg.' : (r.above ? 'Within the limit of ' + MAX_ABOVE + '.' : 'Every line is one he reached in 80% of simulated games.')));
      if (r.minutes.length) o.push(row('warn', 'Minutes', r.minutes.map(function (l) { return esc(l.name) + ' (' + l.min + (l.gtd ? ', questionable' : '') + (l.back ? ', back from injury' : '') + (likelyRest(l) ? ', likely to rest' : mayRest(l) ? ', might rest' : '') + (l.limit ? ', limit reported' : '') + ')'; }).join(', ') + '. How often players fall well short: ' + pct(SHORT.low) + ' when projected under 24 minutes, ' + pct(SHORT.mid) + ' at 24 to 28, ' + pct(SHORT.ok) + ' at 28 or more.'));
      else o.push(row('good', 'Minutes', 'Everyone is projected for 28 or more. About ' + pct(SHORT.ok) + ' of those still fall well short, mostly from injuries, fouls or blowouts.'));
      var open = {}; ls.forEach(function (l) { if (!l.locked && !(LU && LU.teams && LU.teams[l.team] && String(LU.teams[l.team].status).toLowerCase() === 'confirmed')) open[l.team] = 1; });
      if (Object.keys(open).length) o.push(row('warn', 'Lineups', 'Not confirmed yet: ' + Object.keys(open).map(esc).join(', ') + '. Most teams confirm about 30 minutes before tip. 6.5% of players listed around midday did not play, against 1.4% by the last run before tip.'));
      else o.push(row('good', 'Lineups', 'Every team in this parlay has confirmed its starters.'));
      if (r.worst) o.push(row(r.worst.above ? 'warn' : 'none', 'Riskiest leg', esc(r.worst.name) + ' ' + r.worst.line + '+ ' + NAMES[r.worst.stat] + (r.worst.ask != null ? ' at ' + cents(r.worst.ask) : '') + '.'));
      if (r.product != null) o.push(row(r.extra > 0.1 ? 'bad' : 'warn', 'Extra cost', 'The legs multiply to ' + cents(r.product) + '. You would pay ' + (r.isEstimate ? 'about ' : '') + cents(r.cost) + ' with the fee, which is ' + pct(Math.abs(r.extra)) + (r.extra >= 0 ? ' more' : ' less') + ', for a ' + r.payout.toFixed(2) + 'x payout.' + (r.isEstimate && r.n > 1 ? ' Enter Kalshi\'s price for an exact number.' : '')));
      else o.push(row('none', 'Extra cost', 'Not every leg has a Kalshi price yet, so this cannot be worked out.'));
      return o.join('');
    }
    function draw() {
      var ls = legs.map(function (l) { return checkLeg(l, by, prices); }).filter(Boolean);
      if (!ls.length) { $('ck-out').innerHTML = ''; return; }
      $('ck-out').innerHTML = '<div class="card"><h3>Your parlay <span class="dim">(' + ls.length + (ls.length === 1 ? ' leg' : ' legs') + ')</span></h3><div class="body">' + ls.map(legRow).join('') + '</div>' +
        '<div class="body ck-sum"><label class="ck-q">Kalshi\'s price for the parlay, in cents <input id="ck-quote" type="number" inputmode="decimal" min="1" max="99" step="0.1" value="' + (quoted == null ? '' : +(quoted * 100).toFixed(2)) + '"></label><div id="ck-sum">' + summary(ls) + '</div>' +
        '<p class="dim">' + (fresh ? 'Leg prices from ' + esc(C.updated_et) + '. ' : '') + 'This checks for weak spots. It does not say a parlay is worth betting.</p><button type="button" class="tgl" id="ck-clear">Clear all</button></div></div>';
      $('ck-quote').addEventListener('input', function () { var v = parseFloat(this.value); quoted = v > 0 && v < 100 ? v / 100 : null; $('ck-sum').innerHTML = summary(ls); });
      $('ck-clear').addEventListener('click', function () { legs = []; quoted = null; save(); draw(); });
    }
    $('ck-name').addEventListener('input', lines); $('ck-stat').addEventListener('change', lines);
    $('ck-add').addEventListener('click', function () {
      var id = find($('ck-name').value), line = +$('ck-line').value, st = $('ck-stat').value;
      if (!id) { $('ck-msg').textContent = 'Pick a player from tonight\'s list.'; return; }
      if (!line) { $('ck-msg').textContent = 'Pick a line.'; return; }
      var had = legs.some(function (l) { return l.id === id && l.stat === st; });
      legs = legs.filter(function (l) { return !(l.id === id && l.stat === st); }).concat([{ id: id, stat: st, line: line }]); quoted = null;
      $('ck-msg').textContent = had ? 'Replaced his earlier ' + NAMES[st] + ' line.' : ''; $('ck-name').value = ''; lines(); save(); draw();
    });
    $('ck-out').addEventListener('click', function (e) { var i = e.target.getAttribute && e.target.getAttribute('data-i'); if (i == null) return; legs.splice(+i, 1); quoted = null; save(); draw(); });
    lines(); draw();
  }
  var api = { section: section, init: init, index: index, checkLeg: checkLeg, checkParlay: checkParlay, mayRest: mayRest, likelyRest: likelyRest, shaky: shaky, withFee: withFee };
  if (typeof module !== 'undefined' && module.exports) module.exports = api; else window.NBAChecker = api;
})();
